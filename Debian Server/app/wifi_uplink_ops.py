"""Helpers for the admin WiFi uplink switcher.

The hub has one WiFi radio: joining a base WiFi network disables the Lumina
Hub hotspot, while returning to hotspot mode restarts it. Both operations
drop the connection serving the dashboard, so setup_uplink.sh is scheduled
from a detached transient systemd unit after the HTTP response. The script
restores the hotspot automatically if the new WiFi fails.
"""
import asyncio
import logging
import os
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from fastapi import HTTPException

from hub_network import (
    HOTSPOT_IP,
    parse_hotspot_active,
    parse_lan_addresses,
    parse_wifi_address,
)

SERVER_ROOT = Path(__file__).resolve().parents[1]
SETUP_UPLINK_SCRIPT = SERVER_ROOT / "setup_uplink.sh"
UPLINK_MODE_FILE = SERVER_ROOT / "data" / "uplink_mode"
SWITCH_UNIT = "lumina-wifi-switch"
HOTSPOT_SSID = "Lumina Hub"
_ACTIVE_STATES = ("active", "activating", "reloading")
_START_GUARD = threading.Lock()


class SwitchInProgress(RuntimeError):
    """Raised when a WiFi switch unit is already pending or running."""


def split_nmcli_terse(line: str) -> list[str]:
    """Split one nmcli --terse line on unescaped colons and unescape values."""
    fields: list[str] = []
    current: list[str] = []
    escaped = False
    for char in line.rstrip("\r\n"):
        if escaped:
            current.append(char)
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == ":":
            fields.append("".join(current))
            current = []
        else:
            current.append(char)
    if escaped:
        current.append("\\")
    fields.append("".join(current))
    return fields


def parse_wifi_networks(output: str, connected_ssid: str = "") -> list[dict]:
    """Parse `nmcli -t -f SSID,SIGNAL,SECURITY device wifi list` output.

    Keeps one entry per SSID at its strongest signal and sorts by signal.
    """
    strongest: dict[str, dict] = {}
    for line in output.splitlines():
        fields = split_nmcli_terse(line)
        if len(fields) < 3:
            continue
        ssid = fields[0].strip()
        if not ssid:
            continue
        try:
            signal = int(fields[1])
        except ValueError:
            signal = 0
        security = fields[2].strip()
        if security in ("--", ""):
            security = ""
        candidate = {
            "ssid": ssid,
            "signal": max(0, min(100, signal)),
            "security": security,
            "open": not security,
            "connected": ssid == connected_ssid,
        }
        existing = strongest.get(ssid)
        if existing is None or candidate["signal"] > existing["signal"]:
            strongest[ssid] = candidate
    return sorted(strongest.values(), key=lambda item: (-item["signal"], item["ssid"].lower()))


def _read_uplink_mode() -> str:
    """Read the saved uplink mode file; missing or unknown means hotspot."""
    try:
        value = UPLINK_MODE_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return "hotspot"
    return "wifi" if value == "wifi" else "hotspot"


async def _run_command(arguments: list[str], *, timeout: int = 10) -> tuple[int, str]:
    """Run a command without blocking the event loop; return (code, stdout)."""
    try:
        proc = await asyncio.create_subprocess_exec(
            *arguments,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError:
        return 127, ""
    try:
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        return 124, ""
    return proc.returncode or 0, stdout.decode("utf-8", errors="replace")


async def _active_wifi_profile() -> str:
    """Return the active non-hotspot WiFi connection profile name, or empty."""
    code, output = await _run_command(
        ["nmcli", "-t", "-f", "NAME,TYPE", "connection", "show", "--active"], timeout=5
    )
    if code != 0:
        return ""
    for line in output.splitlines():
        fields = split_nmcli_terse(line)
        if len(fields) >= 2 and fields[1] == "802-11-wireless" and fields[0] != "LuminaHub":
            return fields[0]
    return ""


async def _connected_wifi_ssid() -> str:
    """Return the SSID of the active WiFi client connection, or empty."""
    profile = await _active_wifi_profile()
    if not profile:
        return ""
    code, output = await _run_command(
        ["nmcli", "-g", "802-11-wireless.ssid", "connection", "show", profile], timeout=5
    )
    lines = output.splitlines()
    if code != 0 or not lines:
        return ""
    return ":".join(split_nmcli_terse(lines[0])).strip()


def _systemd_switch_active() -> bool:
    """Whether the detached WiFi switch timer or service is pending/running."""
    if not shutil.which("systemctl"):
        return False
    for unit in (f"{SWITCH_UNIT}.timer", f"{SWITCH_UNIT}.service"):
        try:
            result = subprocess.run(
                ["systemctl", "is-active", unit],
                capture_output=True, text=True, timeout=3,
            )
        except (OSError, subprocess.SubprocessError):
            return False
        if result.stdout.strip() in _ACTIVE_STATES:
            return True
    return False


def _write_password_file(password: str) -> Path:
    """Write the WiFi password to a private temp file and prune stale ones."""
    data_dir = SERVER_ROOT / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    now = time.time()
    for stale in data_dir.glob(".wifi_pass_*"):
        try:
            if now - stale.stat().st_mtime > 3600:
                stale.unlink()
        except OSError:
            pass
    handle, path = tempfile.mkstemp(prefix=".wifi_pass_", dir=str(data_dir))
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            stream.write(password)
        os.chmod(path, 0o600)
    except Exception:
        Path(path).unlink(missing_ok=True)
        raise
    return Path(path)


def _launch_switch(mode: str, ssid: str, password: str) -> None:
    """Schedule setup_uplink.sh outside the hub service cgroup."""
    password_path = ""
    if mode == "wifi":
        password_path = str(_write_password_file(password))
    script_arguments = (
        ["--hotspot"] if mode == "hotspot" else ["--wifi", ssid]
    )
    try:
        if shutil.which("systemd-run") and shutil.which("systemctl"):
            for action in ("stop", "reset-failed"):
                subprocess.run(
                    ["systemctl", action, f"{SWITCH_UNIT}.timer", f"{SWITCH_UNIT}.service"],
                    capture_output=True, timeout=5, check=False,
                )
            command = [
                "systemd-run", f"--unit={SWITCH_UNIT}", "--collect", "--on-active=2",
            ]
            if password_path:
                command.append(f"--setenv=LUMINA_WIFI_PASSWORD_FILE={password_path}")
            command += ["/bin/bash", str(SETUP_UPLINK_SCRIPT), *script_arguments]
            result = subprocess.run(command, capture_output=True, text=True, timeout=10)
            if result.returncode == 0:
                return
            logging.warning(
                "systemd-run failed (%s); starting setup_uplink.sh directly",
                (result.stderr or result.stdout).strip(),
            )
        env = os.environ.copy()
        if password_path:
            env["LUMINA_WIFI_PASSWORD_FILE"] = password_path
        subprocess.Popen(
            ["/bin/bash", str(SETUP_UPLINK_SCRIPT), *script_arguments],
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )
    except Exception:
        if password_path:
            Path(password_path).unlink(missing_ok=True)
        raise


def _start_switch(mode: str, ssid: str, password: str) -> None:
    """Reject overlapping switches inside one process, then launch detached."""
    with _START_GUARD:
        if _systemd_switch_active():
            raise SwitchInProgress()
        _launch_switch(mode, ssid, password)


def _clean_ssid(value: object) -> str:
    """Validate a WiFi network name at the request boundary."""
    if not isinstance(value, str):
        raise HTTPException(status_code=400, detail="WiFi network name is required.")
    ssid = value.strip()
    if not ssid:
        raise HTTPException(status_code=400, detail="WiFi network name is required.")
    if any(ord(char) < 32 or ord(char) == 127 for char in ssid):
        raise HTTPException(status_code=400, detail="WiFi network name contains invalid characters.")
    if len(ssid.encode("utf-8")) > 32:
        raise HTTPException(status_code=400, detail="WiFi network name is too long.")
    return ssid


def _clean_password(value: object) -> str:
    """Validate a WiFi password without altering spaces; empty means open."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise HTTPException(status_code=400, detail="WiFi password must be text.")
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise HTTPException(status_code=400, detail="WiFi password contains invalid characters.")
    if len(value) > 64:
        raise HTTPException(status_code=400, detail="WiFi password is too long.")
    return value


async def _read_network_snapshot() -> dict:
    """Collect uplink mode, active SSID, reachable IP, and switch state."""
    mode = await asyncio.to_thread(_read_uplink_mode)
    ip_code, ip_out = await _run_command(["ip", "-4", "-o", "addr", "show"], timeout=5)
    hotspot_active = ip_code == 0 and parse_hotspot_active(ip_out)
    ssid = ""
    if mode == "wifi" and not hotspot_active:
        ssid = await _connected_wifi_ssid()
    address = ""
    if ip_code == 0:
        address = parse_wifi_address(ip_out) or (HOTSPOT_IP if hotspot_active else "")
        if not address:
            lan_addresses = parse_lan_addresses(ip_out)
            address = lan_addresses[0] if lan_addresses else ""
    return {
        "mode": mode,
        "ssid": ssid,
        "address": address,
        "hotspot_active": hotspot_active,
        "hotspot_ssid": HOTSPOT_SSID,
        "switching": await asyncio.to_thread(_systemd_switch_active),
    }

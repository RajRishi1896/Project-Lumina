#!/usr/bin/env python3
"""Keep router-LAN URLs, TLS SANs, console banner, and LAN DNS in sync.

Run at boot (lumina-hub ExecStartPre), by the setup scripts, and by the
NetworkManager dispatcher whenever an uplink address changes. Files are
rewritten only when their contents change, and the hub restarts only when
the TLS leaf gained a new address, so cheap eMMC hub laptops are not worn
by idle network events.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

HUB_ROOT = Path(__file__).resolve().parent
ISSUE_PATH = Path("/etc/issue")
LAN_DNS_PATH = Path("/etc/dnsmasq.d/lumina-lan.conf")
HOTSPOT_IP = "10.42.0.1"
HOTSPOT_SSID = "Lumina Hub"
HOTSPOT_PASSWORD = "lumina2026"
HUB_PORT = 8000


def _run(arguments: list[str], *, timeout: int = 5) -> str:
    """Run a helper command, returning empty output on any failure."""
    try:
        result = subprocess.run(
            arguments, capture_output=True, text=True, timeout=timeout, check=True
        )
        return result.stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def _run_quiet(arguments: list[str]) -> None:
    """Run a best-effort lifecycle command without raising."""
    try:
        subprocess.run(arguments, capture_output=True, timeout=30, check=False)
    except (OSError, subprocess.SubprocessError):
        pass


def parse_interface_addresses(ip_output: str) -> dict[str, list[str]]:
    """Group global IPv4 addresses by interface from ``ip -4 -o addr`` output."""
    interfaces: dict[str, list[str]] = {}
    for line in ip_output.splitlines():
        parts = line.split()
        if len(parts) < 4 or parts[2] != "inet":
            continue
        interface = parts[1].split("@", 1)[0]
        address = parts[3].split("/", 1)[0]
        interfaces.setdefault(interface, []).append(address)
    return interfaces


def parse_lan_addresses(ip_output: str) -> list[str]:
    """Return non-hotspot, non-loopback IPv4 addresses from ``ip -4 -o addr``."""
    addresses: list[str] = []
    for interface_addresses in parse_interface_addresses(ip_output).values():
        for address in interface_addresses:
            if (
                address == HOTSPOT_IP
                or address.startswith("127.")
                or address.startswith("169.254.")
                or address in addresses
            ):
                continue
            addresses.append(address)
    return sorted(addresses)


def parse_hotspot_active(ip_output: str) -> bool:
    """Whether the hotspot gateway address is currently assigned."""
    return any(
        HOTSPOT_IP in addresses
        for addresses in parse_interface_addresses(ip_output).values()
    )


def parse_default_route(route_output: str) -> tuple[str, str]:
    """Return ``(gateway, device)`` for the preferred IPv4 default route."""
    fallback_device = ""
    for line in route_output.splitlines():
        parts = line.split()
        if not parts or parts[0] != "default":
            continue
        device = (
            parts[parts.index("dev") + 1]
            if "dev" in parts and len(parts) > parts.index("dev") + 1
            else ""
        )
        gateway = (
            parts[parts.index("via") + 1]
            if "via" in parts and len(parts) > parts.index("via") + 1
            else ""
        )
        if device and gateway:
            return gateway, device
        if device and not fallback_device:
            fallback_device = device
    return "", fallback_device


def wired_interface(ip_output: str, default_device: str = "") -> str:
    """Choose a wired interface that currently holds a global IPv4 address."""
    interfaces = parse_interface_addresses(ip_output)
    sysfs = Path("/sys/class/net")
    try:
        if (
            default_device in interfaces
            and (sysfs / default_device / "type").read_text().strip() == "1"
        ):
            return default_device
        for name in sorted(interfaces):
            if name == "lo":
                continue
            if (sysfs / name / "type").read_text().strip() == "1":
                return name
    except OSError:
        pass
    return ""


def hub_urls(addresses: list[str], *, hotspot_active: bool = True) -> list[str]:
    """Return router-LAN URLs first, then the hotspot URL when it is active."""
    urls = [f"https://{address}:{HUB_PORT}" for address in addresses]
    if hotspot_active:
        urls.append(f"https://{HOTSPOT_IP}:{HUB_PORT}")
    return urls


class WifiQrError(RuntimeError):
    """Raised when the connected WiFi network or its QR payload is missing."""


def _qr_escape(value: str) -> str:
    """Escape ZXing WiFi QR meta characters."""
    return "".join(f"\\{character}" if character in '\\;,:,"' else character for character in value)


def wifi_qr_payload(ssid: str, password: str = "", key_mgmt: str = "wpa-psk") -> str:
    """Build the WiFi QR payload for a network, or raise when credentials are absent."""
    ssid = (ssid or "").strip()
    if not ssid:
        raise WifiQrError("WiFi network name is empty")
    kind = (key_mgmt or "").strip().lower()
    if kind in ("", "none", "open"):
        return f"WIFI:T:nopass;S:{_qr_escape(ssid)};;"
    auth = "WEP" if "wep" in kind else ("SAE" if "sae" in kind else "WPA")
    if not password:
        raise WifiQrError(f"WiFi password is not available for {ssid}")
    return f"WIFI:T:{auth};S:{_qr_escape(ssid)};P:{_qr_escape(password)};;"


def _active_wifi_profile() -> tuple[str, str, str]:
    """Read the active WiFi connection's SSID, password, and key management."""
    devices = _run(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE", "device", "status"])
    wifi_device = ""
    for line in devices.splitlines():
        parts = line.split(":")
        if len(parts) >= 3 and parts[1] == "wifi" and parts[2] == "connected":
            wifi_device = parts[0]
            break
    if not wifi_device:
        raise WifiQrError("no active WiFi connection found")
    connection_out = _run(
        ["nmcli", "-t", "-f", "GENERAL.CONNECTION", "device", "show", wifi_device]
    )
    profile = ""
    for line in connection_out.splitlines():
        if line.startswith("GENERAL.CONNECTION:"):
            profile = line.split(":", 1)[1].strip().replace("\\:", ":")
            break
    if not profile or profile == "--":
        raise WifiQrError(f"no saved WiFi profile for {wifi_device}")
    ssid = _run(
        ["nmcli", "-g", "802-11-wireless.ssid", "connection", "show", profile]
    ).strip()
    if not ssid:
        raise WifiQrError(f"WiFi name not found for profile {profile}")
    key_mgmt = _run(
        ["nmcli", "-g", "802-11-wireless-security.key-mgmt", "connection", "show", profile]
    ).strip()
    password = ""
    if key_mgmt and key_mgmt != "none":
        password = _run(
            ["nmcli", "-s", "-g", "802-11-wireless-security.psk", "connection", "show", profile]
        ).strip()
    return ssid, password, key_mgmt


def parse_wifi_address(ip_output: str) -> str:
    """Return the connected WiFi interface's IPv4 address, or empty."""
    interfaces = {
        name for name in parse_interface_addresses(ip_output)
        if name.startswith(("wl", "wlan"))
    }
    try:
        for path in Path("/sys/class/net").iterdir():
            if (path / "wireless").exists() or (path / "phy80211").exists():
                interfaces.add(path.name)
    except OSError:
        pass
    addresses = parse_interface_addresses(ip_output)
    for name in sorted(interfaces):
        for address in addresses.get(name, []):
            if (
                address != HOTSPOT_IP
                and not address.startswith("127.")
                and not address.startswith("169.254.")
            ):
                return address
    return ""


def _qr_block(payload: str) -> str:
    """Render a WiFi QR payload in terminal block characters."""
    try:
        import qrcode
    except ImportError as error:
        raise WifiQrError("QR library (qrcode) is not installed") from error
    qr = qrcode.QRCode(box_size=1, border=1)
    qr.add_data(payload)
    qr.make(fit=True)
    return "\n".join(
        "    " + "".join("\u2588\u2588" if cell else "  " for cell in row)
        for row in qr.get_matrix()
    )


def _banner_content(ip_output: str) -> dict[str, object]:
    """Collect addresses, WiFi credentials, and the QR block for the banner."""
    addresses = parse_lan_addresses(ip_output)
    hotspot_active = parse_hotspot_active(ip_output)
    wifi_address = parse_wifi_address(ip_output)
    key_mgmt = ""
    if hotspot_active:
        wifi_ssid, wifi_password, key_mgmt = HOTSPOT_SSID, HOTSPOT_PASSWORD, "wpa-psk"
    else:
        try:
            wifi_ssid, wifi_password, key_mgmt = _active_wifi_profile()
        except WifiQrError as error:
            wifi_ssid, wifi_password, qr_error = "", "", str(error)
            return {
                "addresses": addresses,
                "hotspot_active": hotspot_active,
                "wifi_address": wifi_address,
                "wifi_ssid": wifi_ssid,
                "wifi_password": wifi_password,
                "qr_block": "",
                "qr_error": qr_error,
            }
    try:
        qr_block = _qr_block(wifi_qr_payload(wifi_ssid, wifi_password, key_mgmt))
        qr_error = ""
    except WifiQrError as error:
        qr_block, qr_error = "", str(error)
    return {
        "addresses": addresses,
        "hotspot_active": hotspot_active,
        "wifi_address": wifi_address,
        "wifi_ssid": wifi_ssid,
        "wifi_password": wifi_password,
        "qr_block": qr_block,
        "qr_error": qr_error,
    }


def render_issue(  # noqa: PLR0913
    addresses: list[str],
    qr_block: str = "",
    *,
    hotspot_active: bool = True,
    wifi_ssid: str = "",
    wifi_password: str = "",
    qr_error: str = "",
    wifi_address: str = "",
) -> str:
    """Build the boot console banner with the server WiFi IP and WiFi QR code."""
    lines = [
        "",
        "============================================================",
        "   LUMINA HUB",
        "============================================================",
        "",
    ]
    server_address = wifi_address or (addresses[0] if addresses else "")
    if server_address:
        lines.append(f"   Server (WiFi):        https://{server_address}:{HUB_PORT}")
    elif not hotspot_active:
        lines.append("   Server: waiting for a network address...")
    if hotspot_active:
        lines.append(f"   Server (hotspot):     https://{HOTSPOT_IP}:{HUB_PORT}")
    lines.append("")
    if hotspot_active:
        lines.extend(
            (
                f"   Hotspot:  {HOTSPOT_SSID}",
                f"   Password: {HOTSPOT_PASSWORD}",
                "",
                "   Scan QR to connect to WiFi:",
                "",
            )
        )
        if qr_block:
            lines.extend((qr_block, ""))
        if qr_error:
            lines.extend((f"   QR error: {qr_error}", ""))
        lines.extend(
            (
                "   Then open in browser:",
                f"   https://{HOTSPOT_IP}:{HUB_PORT}",
                "",
            )
        )
    else:
        if wifi_ssid:
            lines.append(f"   WiFi:     {wifi_ssid}")
            if wifi_password:
                lines.append(f"   Password: {wifi_password}")
            lines.append("")
        if qr_error:
            lines.extend((f"   QR error: {qr_error}", ""))
        elif qr_block:
            lines.extend(("   Scan QR to connect to WiFi:", "", qr_block, ""))
        if server_address:
            lines.extend(
                (
                    "   Then open in browser:",
                    f"   https://{server_address}:{HUB_PORT}",
                    "",
                )
            )
    if addresses:
        lines.extend(
            (
                "   Devices on the same WiFi/router: open the WiFi/router address above.",
                "",
            )
        )
    lines.extend(
        (
            "============================================================",
            "",
        )
    )
    return "\n".join(lines)


def render_lan_dns(interface: str, gateway: str = "") -> str:
    """Build /etc/dnsmasq.d/lumina-lan.conf for the wired LAN side."""
    lines = ["# Managed by Lumina Hub (hub_network.py); do not edit."]
    if interface:
        lines.extend(
            (
                f"server={gateway}" if gateway else "no-resolv",
                "",
                "bind-interfaces",
                f"interface={interface}",
                f"no-dhcp-interface={interface}",
                "port=53",
                "domain-needed",
                "bogus-priv",
                "",
            )
        )
    else:
        lines.extend(
            (
                "# No wired LAN address yet; stay on loopback until one appears.",
                "listen-address=127.0.0.1",
                "bind-interfaces",
                "no-resolv",
                "port=53",
                "",
            )
        )
    return "\n".join(lines)


def _write_if_changed(path: Path, content: str, *, mode: int | None = None) -> bool:
    """Atomically replace a file only when its contents change."""
    try:
        if path.read_text(encoding="utf-8") == content:
            return False
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.lumina.tmp")
    temporary.write_text(content, encoding="utf-8")
    if mode is not None:
        os.chmod(temporary, mode)
    os.replace(temporary, path)
    return True


def lan_dns_target(ip_output: str, route_output: str) -> tuple[str, str]:
    """Return the wired interface and gateway, or empty when WiFi is the uplink."""
    gateway, default_device = parse_default_route(route_output)
    interface = wired_interface(ip_output, default_device)
    if not gateway or not interface or interface != default_device:
        return "", ""
    return interface, gateway


def disable_wifi_powersave() -> None:
    """Keep the Wi-Fi radio awake so the hub does not drop off the network."""
    binary = shutil.which("iw")
    if not binary:
        for candidate in ("/sbin/iw", "/usr/sbin/iw"):
            if os.path.exists(candidate):
                binary = candidate
                break
    if not binary:
        return
    try:
        interfaces = [
            path.name
            for path in Path("/sys/class/net").iterdir()
            if (path / "wireless").exists() or (path / "phy80211").exists()
        ]
    except OSError:
        return
    for interface in interfaces:
        _run_quiet([binary, "dev", interface, "set", "power_save", "off"])


def refresh_lan_dns(ip_output: str | None = None) -> bool:
    """Update the wired LAN DNS forwarder when the route/interface changes."""
    if ip_output is None:
        ip_output = _run(["ip", "-4", "-o", "addr", "show"])
    interface, gateway = lan_dns_target(
        ip_output, _run(["ip", "-4", "route", "show", "default"])
    )
    changed = _write_if_changed(
        LAN_DNS_PATH, render_lan_dns(interface, gateway), mode=0o644
    )
    if changed:
        _run_quiet(["systemctl", "try-restart", "dnsmasq.service"])
    return changed


def refresh_certificate() -> bool:
    """Renew the leaf certificate (preserving the CA) when SANs are stale."""
    certificate = HUB_ROOT / "data" / "tls" / "hub.crt"
    try:
        before = certificate.read_bytes()
    except OSError:
        return False
    python = HUB_ROOT / "venv" / "bin" / "python"
    interpreter = str(python) if python.is_file() else sys.executable
    script = HUB_ROOT / "scripts" / "make_hub_cert.py"
    if not script.is_file():
        return False
    _run([interpreter, str(script)], timeout=120)
    try:
        after = certificate.read_bytes()
    except OSError:
        return False
    return after != before


@contextmanager
def _refresh_lock() -> Iterator[None]:
    """Serialize refreshes between boot, setup, and NetworkManager events."""
    try:
        import fcntl
    except ImportError:
        yield
        return
    try:
        handle = open("/run/lumina-network.lock", "w")
    except OSError:
        yield
        return
    try:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield
    finally:
        handle.close()


def _reload_console() -> None:
    """Ask running agetty instances to redraw the updated boot banner."""
    _run_quiet(["/sbin/agetty", "--reload"])


def _redraw_console() -> None:
    """Restart tty1 getty so the full banner replaces the screen cleanly."""
    _run_quiet(["systemctl", "try-restart", "--no-block", "getty@tty1.service"])


def refresh(
    *, update_dns: bool = True, restart: bool = True, redraw: bool = False
) -> dict[str, object]:
    """Refresh all hub network-facing artifacts; return what changed."""
    with _refresh_lock():
        ip_output = _run(["ip", "-4", "-o", "addr", "show"])
        banner = _banner_content(ip_output)
        addresses = list(banner["addresses"])
        hotspot_active = bool(banner["hotspot_active"])
        issue_changed = _write_if_changed(
            ISSUE_PATH,
            render_issue(
                addresses,
                str(banner["qr_block"]),
                hotspot_active=hotspot_active,
                wifi_ssid=str(banner["wifi_ssid"]),
                wifi_password=str(banner["wifi_password"]),
                qr_error=str(banner["qr_error"]),
                wifi_address=str(banner["wifi_address"]),
            ),
            mode=0o644,
        )
        dns_changed = refresh_lan_dns(ip_output) if update_dns else False
        disable_wifi_powersave()
        # Before the uplink has an address (early boot), keep the previous
        # leaf instead of stripping its LAN SANs and renewing it twice.
        cert_changed = (
            refresh_certificate() if addresses or hotspot_active else False
        )
    if redraw:
        _redraw_console()
    elif issue_changed:
        _reload_console()
    if cert_changed and restart:
        # Outside the lock: ExecStartPre also takes it, so a blocking restart
        # here deadlocks until systemctl's timeout.
        _run_quiet(["systemctl", "try-restart", "--no-block", "lumina-hub.service"])
    return {
        "addresses": addresses,
        "hotspot_active": hotspot_active,
        "qr_error": str(banner["qr_error"]),
        "issue_changed": issue_changed,
        "dns_changed": dns_changed,
        "cert_changed": cert_changed,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--print", action="store_true", help="print the console banner only")
    parser.add_argument("--urls", action="store_true", help="print hub URLs, one per line")
    parser.add_argument("--no-restart", action="store_true", help="do not restart lumina-hub")
    parser.add_argument("--quiet", action="store_true", help="print only errors")
    parser.add_argument("--redraw", action="store_true", help="force the console banner to redraw")
    args = parser.parse_args()

    if args.print or args.urls:
        ip_output = _run(["ip", "-4", "-o", "addr", "show"])
        addresses = parse_lan_addresses(ip_output)
        hotspot_active = parse_hotspot_active(ip_output)
        if args.print:
            banner = _banner_content(ip_output)
            if banner["qr_error"]:
                print(f"[ERROR] Could not build WiFi QR code: {banner['qr_error']}", file=sys.stderr)  # noqa: T201
            sys.stdout.write(
                render_issue(
                    addresses,
                    str(banner["qr_block"]),
                    hotspot_active=hotspot_active,
                    wifi_ssid=str(banner["wifi_ssid"]),
                    wifi_password=str(banner["wifi_password"]),
                    qr_error=str(banner["qr_error"]),
                    wifi_address=str(banner["wifi_address"]),
                )
            )
        else:
            print("\n".join(hub_urls(addresses, hotspot_active=hotspot_active)))  # noqa: T201
        return 0

    result = refresh(restart=not args.no_restart, redraw=args.redraw)
    if result["qr_error"]:
        print(f"[ERROR] Could not build WiFi QR code: {result['qr_error']}", file=sys.stderr)  # noqa: T201
    if not args.quiet:
        urls = hub_urls(
            result["addresses"], hotspot_active=bool(result["hotspot_active"])
        )
        print(f"[INFO] Hub network refreshed ({' '.join(urls) or 'no address yet'})")  # noqa: T201
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

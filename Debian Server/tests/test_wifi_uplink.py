"""WiFi uplink switcher tests: parsing, validation, detached launch, and audit."""
import json
from pathlib import Path
import subprocess
import tempfile

import pytest
from fastapi import HTTPException

import app.audit as audit_module
import app.wifi_uplink_ops as ops


@pytest.fixture
def tmp_dir():
    """Disposable temp directory; pytest's tmp_dir hits a stale Windows ACL here."""
    with tempfile.TemporaryDirectory(prefix="lumina-wifi-") as name:
        yield Path(name)


def test_parse_wifi_networks_deduplicates_and_unescapes():
    """Keep the strongest signal per SSID, unescape colons, and flag open/connected."""
    output = "\n".join([
        "RISHI:40:WPA2",
        "RISHI:82:WPA2",
        "Lab\\:WiFi:55:WPA2 WPA3",
        ":70:WPA2",
        "Guest:30:",
        "Open:20:--",
    ])
    networks = ops.parse_wifi_networks(output, "RISHI")
    assert networks == [
        {"ssid": "RISHI", "signal": 82, "security": "WPA2", "open": False, "connected": True},
        {"ssid": "Lab:WiFi", "signal": 55, "security": "WPA2 WPA3", "open": False, "connected": False},
        {"ssid": "Guest", "signal": 30, "security": "", "open": True, "connected": False},
        {"ssid": "Open", "signal": 20, "security": "", "open": True, "connected": False},
    ]


def test_clean_ssid_and_password_validation():
    """Reject missing, control-character, overlong, or non-text values at the boundary."""
    assert ops._clean_ssid(" School WiFi ") == "School WiFi"
    for bad in (None, "", "   ", 123, "bad\nname", "x" * 33):
        with pytest.raises(HTTPException) as exc:
            ops._clean_ssid(bad)
        assert exc.value.status_code == 400

    assert ops._clean_password(None) == ""
    assert ops._clean_password(" pass word ") == " pass word "
    assert ops._clean_password("x" * 64) == "x" * 64
    for bad in (123, "bad\x00pass", "a\nb", "x" * 65):
        with pytest.raises(HTTPException) as exc:
            ops._clean_password(bad)
        assert exc.value.status_code == 400


def test_launch_switch_schedules_systemd_with_password_file(monkeypatch, tmp_dir):
    """Pass the password via a private file path, never as a command-line argument."""
    password_file = tmp_dir / ".wifi_pass_test"
    password_file.write_text("secret pass", encoding="utf-8")
    monkeypatch.setattr(ops, "_write_password_file", lambda password: password_file)
    monkeypatch.setattr(ops.shutil, "which", lambda name: name)
    commands = []

    def fake_run(command, **kwargs):
        commands.append(command)
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(ops.subprocess, "run", fake_run)
    monkeypatch.setattr(ops.subprocess, "Popen", lambda *a, **k: pytest.fail("Popen should not run"))

    ops._launch_switch("wifi", "School WiFi", "secret pass")

    systemd_calls = [cmd for cmd in commands if cmd and cmd[0] == "systemd-run"]
    assert len(systemd_calls) == 1
    command = systemd_calls[0]
    assert "--unit=lumina-wifi-switch" in command
    assert "--on-active=2" in command
    assert f"--setenv=LUMINA_WIFI_PASSWORD_FILE={password_file}" in command
    assert command[-4:] == ["/bin/bash", str(ops.SETUP_UPLINK_SCRIPT), "--wifi", "School WiFi"]
    assert "secret pass" not in " ".join(command)


def test_launch_switch_falls_back_to_detached_process(monkeypatch, tmp_dir):
    """When systemd-run fails, start setup_uplink.sh detached and clean up on error."""
    password_file = tmp_dir / ".wifi_pass_test"
    password_file.write_text("pass", encoding="utf-8")
    monkeypatch.setattr(ops, "_write_password_file", lambda password: password_file)
    monkeypatch.setattr(ops.shutil, "which", lambda name: name)

    def fake_run(command, **kwargs):
        return subprocess.CompletedProcess(command, 1, "", "no systemd")

    monkeypatch.setattr(ops.subprocess, "run", fake_run)
    popen_calls = []

    def fake_popen(command, **kwargs):
        popen_calls.append((command, kwargs))
        return object()

    monkeypatch.setattr(ops.subprocess, "Popen", fake_popen)
    ops._launch_switch("hotspot", "", "")
    assert len(popen_calls) == 1
    command, kwargs = popen_calls[0]
    assert command == ["/bin/bash", str(ops.SETUP_UPLINK_SCRIPT), "--hotspot"]
    assert kwargs["start_new_session"] is True
    assert "LUMINA_WIFI_PASSWORD_FILE" not in kwargs["env"]

    password_file.write_text("pass", encoding="utf-8")

    def failing_popen(command, **kwargs):
        raise OSError("spawn failed")

    monkeypatch.setattr(ops.subprocess, "Popen", failing_popen)
    with pytest.raises(OSError):
        ops._launch_switch("wifi", "School WiFi", "pass")
    assert not password_file.exists()


async def test_read_network_snapshot_reports_wifi_mode(monkeypatch, tmp_dir):
    """Report the active SSID and WiFi IP when in base-WiFi mode."""
    mode_file = tmp_dir / "uplink_mode"
    mode_file.write_text("wifi\n", encoding="utf-8")
    monkeypatch.setattr(ops, "UPLINK_MODE_FILE", mode_file)

    async def fake_run(arguments, *, timeout=10):
        if arguments[0] == "ip":
            return 0, "2: wlan0    inet 192.168.0.47/24 brd 192.168.0.255 scope global wlan0\n"
        if "--active" in arguments:
            return 0, "LuminaBase:802-11-wireless\n"
        return 0, "RISHI\n"

    monkeypatch.setattr(ops, "_run_command", fake_run)
    monkeypatch.setattr(ops, "_systemd_switch_active", lambda: False)
    snapshot = await ops._read_network_snapshot()
    assert snapshot == {
        "mode": "wifi",
        "ssid": "RISHI",
        "address": "192.168.0.47",
        "hotspot_active": False,
        "hotspot_ssid": "Lumina Hub",
        "switching": False,
    }


async def test_wifi_uplink_routes_require_admin_and_scan(admin_client, client, monkeypatch):
    """Reject anonymous access and return parsed scan results for admins."""
    assert (await client.get("/system/wifi-status")).status_code in (401, 403)
    assert (await client.get("/system/wifi-networks")).status_code in (401, 403)
    assert (await client.post("/system/wifi-switch", json={"mode": "hotspot"})).status_code in (401, 403)

    async def fake_snapshot():
        return {"mode": "hotspot", "ssid": "", "address": "10.42.0.1",
                "hotspot_active": True, "hotspot_ssid": "Lumina Hub", "switching": False}

    monkeypatch.setattr(ops, "_read_network_snapshot", fake_snapshot)
    status_resp = await admin_client.get("/system/wifi-status")
    assert status_resp.status_code == 200
    assert status_resp.json()["hotspot_active"] is True

    async def fake_run(arguments, *, timeout=10):
        if "list" in arguments:
            return 0, "RISHI:82:WPA2\nGuest:41:\n"
        if "--active" in arguments:
            return 0, "LuminaBase:802-11-wireless\n"
        return 0, "RISHI\n"

    monkeypatch.setattr(ops, "_run_command", fake_run)
    scan = await admin_client.get("/system/wifi-networks")
    assert scan.status_code == 200
    networks = scan.json()["networks"]
    assert [net["ssid"] for net in networks] == ["RISHI", "Guest"]
    assert networks[0]["connected"] is True
    assert networks[1]["open"] is True


async def test_wifi_switch_schedules_and_audits_without_password(admin_client, monkeypatch):
    """Valid switches are scheduled detached and audited with no password in the log."""
    captured = []
    monkeypatch.setattr(ops, "_start_switch", lambda mode, ssid, password: captured.append((mode, ssid, password)))

    resp = await admin_client.post(
        "/system/wifi-switch",
        json={"mode": "wifi", "ssid": "School WiFi", "password": "s3cret-pass"},
    )
    assert resp.status_code == 200
    assert resp.json()["mode"] == "wifi"
    assert captured == [("wifi", "School WiFi", "s3cret-pass")]

    hotspot = await admin_client.post("/system/wifi-switch", json={"mode": "hotspot"})
    assert hotspot.status_code == 200
    assert captured[-1] == ("hotspot", "", "")

    log_text = Path(audit_module.AUDIT_LOG_PATH).read_text(encoding="utf-8")
    events = [json.loads(line) for line in log_text.splitlines() if line.strip()]
    uplink_events = [event for event in events if event.get("action") == "wifi_uplink_change"]
    assert any(event.get("changes", {}).get("ssid") == "School WiFi" for event in uplink_events)
    assert "s3cret-pass" not in log_text


async def test_wifi_switch_validation_conflicts_and_failures(admin_client, monkeypatch):
    """Reject bad input and map in-progress or launch failures to 409/500."""
    assert (await admin_client.post("/system/wifi-switch", json={"mode": "ethernet"})).status_code == 400
    assert (await admin_client.post("/system/wifi-switch", json={"mode": "wifi", "ssid": ""})).status_code == 400
    assert (await admin_client.post(
        "/system/wifi-switch", json={"mode": "wifi", "ssid": "X", "password": 123}
    )).status_code == 400

    def conflict(mode, ssid, password):
        raise ops.SwitchInProgress()

    monkeypatch.setattr(ops, "_start_switch", conflict)
    assert (await admin_client.post("/system/wifi-switch", json={"mode": "hotspot"})).status_code == 409

    def fail(mode, ssid, password):
        raise OSError("boom")

    monkeypatch.setattr(ops, "_start_switch", fail)
    assert (await admin_client.post("/system/wifi-switch", json={"mode": "hotspot"})).status_code == 500

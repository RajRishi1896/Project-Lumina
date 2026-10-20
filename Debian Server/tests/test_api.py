"""Tests for Lumina Hub API endpoints and audit trail."""
import json
import os
import pytest


@pytest.mark.asyncio
async def test_static_serve(admin_client):
    """GET /static/css/lumina.css returns a CSS file."""
    resp = await admin_client.get("/static/css/lumina.css")
    assert resp.status_code == 200
    assert "text/css" in resp.headers.get("content-type", "")


def _read_audit_log():
    """Read all JSON lines from the test audit log."""
    from tests.conftest import _admin_log
    if not os.path.exists(_admin_log):
        return []
    events = []
    with open(_admin_log, "r") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                events.append(json.loads(line))
            except Exception:
                pass
    return events


def _clear_audit_log():
    """Truncate the test audit log."""
    from tests.conftest import _admin_log
    if os.path.exists(_admin_log):
        with open(_admin_log, "w") as f:
            f.truncate(0)


@pytest.mark.asyncio
async def test_audit_trail_and_log_viewer(admin_client, client):
    """Login, account creation, password reset, and settings updates emit structured audit events."""
    _clear_audit_log()

    ok_login = await admin_client.post("/token", data={"username": "admin", "password": "lumina2026"})
    assert ok_login.status_code == 200
    bad_login = await client.post("/token", data={"username": "admin", "password": "wrong"})
    assert bad_login.status_code == 401

    created = await admin_client.post(
        "/api/admin/create-teacher",
        json={"username": "audit_test_teacher", "password": "Lumina2026", "name": "Audit Test"},
    )
    assert created.status_code == 200, created.text

    reset = await admin_client.post(
        "/teacher/reset-password/audit_test_teacher",
        json={"new_password": "FreshPass456"},
    )
    assert reset.status_code == 200

    settings = await admin_client.post("/api/admin/settings", json={"policy": "7d"})
    assert settings.status_code == 200

    events = _read_audit_log()
    login_evt = next(e for e in reversed(events) if e.get("action") == "login")
    assert login_evt["user"] == "admin" and login_evt.get("success", True) is not False
    assert "id" in login_evt and "ts" in login_evt

    fail_evt = next(e for e in reversed(events) if e.get("action") == "login_failed")
    assert fail_evt.get("success") is False

    create_evt = next(
        e for e in reversed(events)
        if e.get("action") == "create_account" and e.get("target") == "audit_test_teacher"
    )
    assert create_evt["user"] == "admin" and create_evt.get("resource_type") == "account"

    reset_evt = next(
        e for e in reversed(events)
        if e.get("action") == "reset_password" and e.get("target") == "audit_test_teacher"
    )
    assert reset_evt["user"] == "admin"

    settings_evt = next(e for e in reversed(events) if e.get("action") == "change_settings")
    assert settings_evt.get("ctx", {}).get("policy") == "7d"

    await admin_client.post("/api/admin/settings", json={"policy": "30d"})
    viewer = await admin_client.get("/admin/log?limit=5")
    assert viewer.status_code == 200
    body = viewer.json()
    assert isinstance(body.get("log"), list) and len(body["log"]) >= 1
    assert all(isinstance(entry, dict) and "id" in entry and "ts" in entry for entry in body["log"])

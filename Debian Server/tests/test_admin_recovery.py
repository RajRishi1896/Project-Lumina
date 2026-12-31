"""Emergency administrator password recovery workflow tests."""

import json
from pathlib import Path

import pytest

from app import audit as audit_module
from app.admin_password_reset import reset_admin_password
from app.async_db import db_fetch_one, db_run
from app.dependencies import verify_password


@pytest.mark.asyncio
async def test_emergency_reset_accepts_static_lumina2026_default():
    """The documented static admin password remains usable through reset."""
    calls = []
    await reset_admin_password("lumina2026", restart_service=lambda: calls.append(1))
    row = await db_fetch_one(
        "SELECT hashed_password FROM users WHERE username = 'admin'"
    )
    assert verify_password("lumina2026", row["hashed_password"])
    assert calls == [1]


@pytest.mark.asyncio
async def test_emergency_reset_restores_disabled_admin_and_revokes_tokens(client):
    """A chosen password restores login and clears every old credential chain."""
    session_token = "emergency-session-token"
    refresh_token = "emergency-refresh-token"
    persistent_key = "emergency-persistent-key"

    def seed_disabled_admin(conn):
        conn.execute(
            "UPDATE users SET hashed_password = 'DISABLED' WHERE username = 'admin'"
        )
        conn.execute(
            "INSERT INTO sessions (token, username, role, used, expiry) "
            "VALUES (?, 'admin', 'admin', 0, datetime('now', '+1 day'))",
            (session_token,),
        )
        conn.execute(
            "INSERT INTO refresh_tokens (token, username, role, used, expires_at) "
            "VALUES (?, 'admin', 'admin', 0, datetime('now', '+7 days'))",
            (refresh_token,),
        )
        conn.execute(
            "INSERT INTO persistent_keys (token, username, role, used, expires_at) "
            "VALUES (?, 'admin', 'admin', 0, datetime('now', '+365 days'))",
            (persistent_key,),
        )
        conn.commit()

    await db_run(seed_disabled_admin)
    restart_calls = 0

    def restart_service():
        nonlocal restart_calls
        restart_calls += 1

    with pytest.raises(ValueError, match="at least 8 characters"):
        await reset_admin_password("weak", restart_service=restart_service)

    unchanged_admin = await db_fetch_one(
        "SELECT hashed_password FROM users WHERE username = 'admin'"
    )
    assert unchanged_admin["hashed_password"] == "DISABLED"
    assert await db_fetch_one(
        "SELECT token FROM sessions WHERE token = ?", (session_token,)
    ) is not None
    assert await db_fetch_one(
        "SELECT token FROM refresh_tokens WHERE token = ?", (refresh_token,)
    ) is not None
    assert await db_fetch_one(
        "SELECT token FROM persistent_keys WHERE token = ?", (persistent_key,)
    ) is not None
    assert restart_calls == 0
    assert Path(audit_module.AUDIT_LOG_PATH).read_text(encoding="utf-8") == ""

    chosen_password = "EmergencyChosen789"
    await reset_admin_password(chosen_password, restart_service=restart_service)

    reset_admin = await db_fetch_one(
        "SELECT role, hashed_password FROM users WHERE username = 'admin'"
    )
    assert reset_admin["role"] == "admin"
    assert verify_password(chosen_password, reset_admin["hashed_password"])
    for table in ("sessions", "refresh_tokens", "persistent_keys"):
        assert await db_fetch_one(
            f"SELECT token FROM {table} WHERE username = 'admin'"
        ) is None
    assert restart_calls == 1

    audit_text = Path(audit_module.AUDIT_LOG_PATH).read_text(encoding="utf-8")
    events = [json.loads(line) for line in audit_text.splitlines()]
    reset_events = [event for event in events if event["action"] == "reset_password"]
    assert len(reset_events) == 1
    assert reset_events[0]["target"] == "admin"
    assert reset_events[0]["ctx"] == {
        "source": "emergency_cli",
        "account_was_disabled": True,
    }
    for secret in (chosen_password, session_token, refresh_token, persistent_key):
        assert secret not in audit_text

    response = await client.post(
        "/token", data={"username": "admin", "password": chosen_password}
    )
    assert response.status_code == 200, response.text
    assert response.json()["role"] == "admin"

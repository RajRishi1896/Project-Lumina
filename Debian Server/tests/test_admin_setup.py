"""First-run onboarding: admin password change and dashboard setup checklist."""
import os
from pathlib import Path

import pytest

import app.database as database_module
from app.database import BOOTSTRAP_PASSWORD_FILE


@pytest.fixture(autouse=True)
def _clear_bootstrap_file(setup_db):
    """Remove the setup password file after each test so its state cannot leak."""
    yield
    Path(BOOTSTRAP_PASSWORD_FILE).unlink(missing_ok=True)


def test_first_admin_password_generates_random_strong_secret(monkeypatch):
    """A fresh hub without overrides generates a random strong password once."""
    from app.dependencies import validate_password_strength

    path = Path("data") / "bootstrap-generation-test.txt"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    monkeypatch.setattr(database_module, "BOOTSTRAP_PASSWORD_FILE", str(path))
    monkeypatch.delenv("LUMINA_ADMIN_PASSWORD", raising=False)
    try:
        first = database_module._first_admin_password()
        assert first != "lumina2026"
        assert validate_password_strength(first)[0]
        assert path.read_text(encoding="utf-8").strip() == first
        assert database_module._first_admin_password() == first
    finally:
        path.unlink(missing_ok=True)


@pytest.mark.asyncio
async def test_admin_changes_bootstrap_password_from_web(admin_client, client):
    """The built-in admin can replace the setup password from the dashboard."""
    path = Path(BOOTSTRAP_PASSWORD_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("setup-secret\n", encoding="utf-8")

    changed = await admin_client.post(
        "/teacher/change-password",
        json={"old_password": "lumina2026", "new_password": "BrandNew123"},
    )
    assert changed.status_code == 200, changed.text
    assert not os.path.exists(BOOTSTRAP_PASSWORD_FILE)

    old_login = await client.post(
        "/token", data={"username": "admin", "password": "lumina2026"}
    )
    assert old_login.status_code == 401
    new_login = await client.post(
        "/token", data={"username": "admin", "password": "BrandNew123"}
    )
    assert new_login.status_code == 200

    # A pending admin reset blocks normal APIs but still permits profile
    # inspection and the forced password-change endpoint.
    from app.async_db import db_exec
    from app.session_store import _session_cache

    await db_exec("UPDATE users SET reset_required = 1 WHERE username = 'admin'")
    _session_cache.clear()
    blocked = await client.get("/api/admin/admins")
    assert blocked.status_code == 403
    me = await client.get("/teacher/me")
    assert me.status_code == 200 and me.json()["reset_required"] == 1
    forced = await client.post(
        "/teacher/force-change-password", json={"new_password": "ForcedNew456"},
    )
    assert forced.status_code == 200, forced.text
    final_login = await client.post(
        "/token", data={"username": "admin", "password": "ForcedNew456"},
    )
    assert final_login.status_code == 200
    assert final_login.json()["reset_required"] == 0

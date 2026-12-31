"""First-run onboarding: admin password change and dashboard setup checklist."""
import os
from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from app.api import app
import app.database as database_module
from app.database import BOOTSTRAP_PASSWORD_FILE


@pytest.fixture(autouse=True)
def _clear_bootstrap_file(setup_db):
    """Remove the setup password file after each test so its state cannot leak."""
    yield
    Path(BOOTSTRAP_PASSWORD_FILE).unlink(missing_ok=True)


def test_first_admin_password_defaults_to_static_lumina2026(tmp_path, monkeypatch):
    """A fresh hub without overrides uses the documented static default."""
    path = tmp_path / "admin_bootstrap_password.txt"
    monkeypatch.setattr(database_module, "BOOTSTRAP_PASSWORD_FILE", str(path))
    monkeypatch.delenv("LUMINA_ADMIN_PASSWORD", raising=False)
    assert database_module._first_admin_password() == "lumina2026"
    assert path.read_text(encoding="utf-8").strip() == "lumina2026"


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


@pytest.mark.asyncio
async def test_wrong_current_password_keeps_bootstrap_file(admin_client):
    """A failed change must not delete the password the operator still needs."""
    path = Path(BOOTSTRAP_PASSWORD_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("setup-secret\n", encoding="utf-8")

    changed = await admin_client.post(
        "/teacher/change-password",
        json={"old_password": "wrong-password", "new_password": "BrandNew123"},
    )
    assert changed.status_code == 400
    assert os.path.exists(BOOTSTRAP_PASSWORD_FILE)


@pytest.mark.asyncio
async def test_setup_state_counts_and_is_admin_only(admin_client):
    """Checklist state drives the dashboard card and refuses teacher sessions."""
    path = Path(BOOTSTRAP_PASSWORD_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("setup-secret\n", encoding="utf-8")

    state = await admin_client.get("/admin/setup-state")
    assert state.status_code == 200
    body = state.json()
    assert body["password_is_setup"] is True
    assert body["teachers"] == 0
    assert body["resources"] == 0
    assert body["students"] == 0

    created = await admin_client.post(
        "/api/admin/create-teacher",
        json={"username": "setup_teacher", "password": "Teacher123", "name": "Setup Teacher"},
    )
    assert created.status_code == 200, created.text
    state = await admin_client.get("/admin/setup-state")
    assert state.json()["teachers"] == 1

    os.remove(BOOTSTRAP_PASSWORD_FILE)
    assert (await admin_client.get("/admin/setup-state")).json()["password_is_setup"] is False

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as teacher_client:
        login = await teacher_client.post(
            "/token", data={"username": "setup_teacher", "password": "Teacher123"}
        )
        assert login.status_code == 200, login.text
        denied = await teacher_client.get("/admin/setup-state")
        assert denied.status_code == 403

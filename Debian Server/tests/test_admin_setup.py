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

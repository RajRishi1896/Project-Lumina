"""Security regression tests for audit findings.

Covers: teacher-only course operations (suggest-similar auth and shared
course management), admin-only scholar deletion and subject deletion,
and session invalidation on student password reset.
"""
import base64
import os
import uuid


from app.async_db import db_exec
from app.dependencies import hash_password, verify_password


def _auth(token):
    """Build the Authorization header for a token."""
    return {"Authorization": f"Bearer {token}"}


async def _make_student(name):
    """Create a student account and session; return (id, token)."""
    sid = f"LUMINA_TEST-{uuid.uuid4().hex[:12]}"
    token = f"LUMINA_HUB-{uuid.uuid4().hex}"
    await db_exec(
        "INSERT INTO scholars (id, username, name, hashed_password, reset_required, grade) VALUES (?, ?, ?, ?, 0, 'General')",
        (sid, name, name, hash_password("TestPass123")))
    await db_exec(
        "INSERT INTO sessions (token, username, role, used, expiry) VALUES (?, ?, 'student', 0, datetime('now', '+1 day'))",
        (token, sid))
    return sid, token


async def _make_teacher(name):
    """Create a teacher account and session; return (name, token)."""
    token = f"LUMINA_HUB-{uuid.uuid4().hex}"
    await db_exec(
        "INSERT INTO users (username, hashed_password, name, role) VALUES (?, ?, ?, 'teacher')",
        (name, hash_password("TestPass123"), name))
    await db_exec(
        "INSERT INTO sessions (token, username, role, used, expiry) VALUES (?, ?, 'teacher', 0, datetime('now', '+1 day'))",
        (token, name))
    return name, token


async def _make_admin(name):
    """Create an admin account and session for an authorization workflow."""
    token = f"LUMINA_HUB-{uuid.uuid4().hex}"
    await db_exec(
        "INSERT INTO users (username, hashed_password, name, role) VALUES (?, ?, ?, 'admin')",
        (name, hash_password("TestPass123"), name))
    await db_exec(
        "INSERT INTO sessions (token, username, role, used, expiry) VALUES (?, ?, 'admin', 0, datetime('now', '+1 day'))",
        (token, name))
    return token


async def test_suggest_similar_requires_teacher(client, admin_client):
    """suggest-similar is unusable unauthenticated or as a student."""
    resp = await client.get("/api/teacher/courses/suggest-similar?q=math")
    assert resp.status_code == 401

    _, student_token = await _make_student("stud_suggest")
    resp = await client.get("/api/teacher/courses/suggest-similar?q=math",
                            headers=_auth(student_token))
    assert resp.status_code == 403

    resp = await admin_client.get("/api/teacher/courses/suggest-similar?q=math")
    assert resp.status_code == 200




async def test_scholar_delete_requires_admin(client, admin_client, monkeypatch):
    """Only admins may hard-delete a student account."""
    from app.database import PROFILE_ICONS_DIR

    sid, student_token = await _make_student("stud_delete")
    icon_path = os.path.join(PROFILE_ICONS_DIR, f"{sid}_icon.png")
    icon_bytes = b"\x89PNG\r\n\x1a\nstudent icon"
    uploaded = await client.post(
        "/student/profile/icon",
        headers=_auth(student_token),
        json={"image_data": base64.b64encode(icon_bytes).decode(), "image_ext": "png"},
    )
    assert uploaded.status_code == 200, uploaded.text
    before_delete = await admin_client.get(f"/student/profile/icon/{sid}")
    assert before_delete.status_code == 200
    assert before_delete.content == icon_bytes
    replacement = b"\xff\xd8\xffreplacement icon"
    updated = await client.post(
        "/student/profile/icon", headers=_auth(student_token),
        json={"image_data": base64.b64encode(replacement).decode(), "image_ext": "jpg"},
    )
    assert updated.status_code == 200, updated.text
    assert (await admin_client.get(f"/student/profile/icon/{sid}")).content == replacement
    _, teacher_token = await _make_teacher("delete_teacher")

    resp = await client.delete(f"/teacher/scholars/{sid}", headers=_auth(teacher_token))
    assert resp.status_code == 403

    remaining_icon = os.path.join(PROFILE_ICONS_DIR, f"{sid}_icon.jpg")
    remove = os.remove

    def fail_icon_cleanup(path):
        if path == remaining_icon:
            raise PermissionError("Profile image is temporarily locked")
        return remove(path)

    monkeypatch.setattr(os, "remove", fail_icon_cleanup)
    resp = await admin_client.delete(f"/teacher/scholars/{sid}")
    assert resp.status_code == 200
    rows = await _fetch_rows("SELECT id FROM scholars WHERE id = ?", (sid,))
    assert rows == []
    assert not os.path.exists(icon_path)
    assert os.path.exists(remaining_icon)
    assert (await admin_client.get(f"/student/profile/icon/{sid}")).status_code == 404










async def test_reset_password_uses_typed_value_and_kills_old_sessions(client):
    """A typed reset password is the one that gets stored, and is never returned."""
    sid, student_token = await _make_student("stud_reset")
    _, teacher_token = await _make_teacher("reset_teacher")

    resp = await client.post(f"/teacher/scholars/reset-password/{sid}", headers=_auth(teacher_token))
    assert resp.status_code == 422
    rows = await _fetch_rows("SELECT hashed_password, reset_required FROM scholars WHERE id = ?", (sid,))
    assert verify_password("TestPass123", rows[0][0])
    assert rows[0][1] == 0
    assert (await client.get("/whoami", headers=_auth(student_token))).status_code == 200

    resp = await client.post(f"/teacher/scholars/reset-password/{sid}",
                             headers=_auth(teacher_token), json={"new_password": ""})
    assert resp.status_code == 422
    rows = await _fetch_rows("SELECT hashed_password, reset_required FROM scholars WHERE id = ?", (sid,))
    assert verify_password("TestPass123", rows[0][0])
    assert rows[0][1] == 0
    assert (await client.get("/whoami", headers=_auth(student_token))).status_code == 200

    resp = await client.post(f"/teacher/scholars/reset-password/{sid}",
                             headers=_auth(teacher_token),
                             json={"new_password": "FreshPass456"})
    assert resp.status_code == 200, resp.text
    # Nothing about the new password comes back over the wire.
    assert resp.json() == {"status": "success"}

    rows = await _fetch_rows("SELECT hashed_password, reset_required FROM scholars WHERE id = ?", (sid,))
    assert len(rows) == 1
    assert verify_password("FreshPass456", rows[0][0])
    assert rows[0][1] == 1

    rows = await _fetch_rows("SELECT token FROM sessions WHERE username = ?", (sid,))
    assert rows == []

    # Student's old token no longer authenticates
    resp = await client.get("/whoami", headers=_auth(student_token))
    assert resp.status_code == 401

    resp = await client.post("/student/token", json={"username": "stud_reset", "password": "FreshPass456"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["reset_required"] is True
    pending_token = resp.json()["token"]
    blocked = await client.get("/student/profile", headers=_auth(pending_token))
    assert blocked.status_code == 403
    assert "Password change required" in blocked.json()["detail"]
    changed = await client.post(
        "/student/change-password",
        json={"new_password": "FreshPass789"},
        headers=_auth(pending_token),
    )
    assert changed.status_code == 200, changed.text
    final_login = await client.post(
        "/student/token", json={"username": "stud_reset", "password": "FreshPass789"},
    )
    assert final_login.status_code == 200, final_login.text
    assert final_login.json()["reset_required"] is False






async def test_expired_zulu_session_and_one_time_tokens_are_rejected(client):
    """SQLite expiry checks reject ISO timestamps ending in Z for every token."""
    _, session_token = await _make_student("stud_expired_z")
    expired = "2000-01-01T23:59:59Z"
    refresh_token = f"refresh-{uuid.uuid4().hex}"
    persistent_key = f"persistent-{uuid.uuid4().hex}"

    await db_exec("UPDATE sessions SET expiry = ? WHERE token = ?", (expired, session_token))
    await db_exec(
        "INSERT INTO refresh_tokens (token, username, role, used, expires_at) "
        "VALUES (?, ?, 'student', 0, ?)",
        (refresh_token, "stud_expired_z", expired),
    )
    await db_exec(
        "INSERT INTO persistent_keys (token, username, role, used, expires_at) "
        "VALUES (?, ?, 'student', 0, ?)",
        (persistent_key, "stud_expired_z", expired),
    )

    assert (await client.get("/whoami", headers=_auth(session_token))).status_code == 401
    assert (await client.post(
        "/student/refresh-token", json={"refresh_token": refresh_token},
    )).status_code == 401
    assert (await client.post(
        "/student/renew-session", json={"persistent_key": persistent_key},
    )).status_code == 401

    # New logins cap all three token tables at five rows; older keys stop working.
    from app.dependencies import generate_session_token

    tokens_issued = [
        await generate_session_token("stud_token_cap", "student")
        for _ in range(7)
    ]
    for table in ("sessions", "refresh_tokens", "persistent_keys"):
        rows = await _fetch_rows(
            f"SELECT token FROM {table} WHERE username = ?", ("stud_token_cap",),
        )
        assert len(rows) == 5, table
    assert (await client.post(
        "/student/renew-session",
        json={"persistent_key": tokens_issued[0]["persistent_key"]},
    )).status_code == 401
    assert (await client.post(
        "/student/renew-session",
        json={"persistent_key": tokens_issued[-1]["persistent_key"]},
    )).status_code == 200












async def _fetch_rows(sql, params=()):
    """Fetch rows outside a request context (SQLite thread wrapper)."""
    from app.async_db import db_fetch
    return await db_fetch(sql, params)

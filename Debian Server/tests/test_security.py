"""Security regression tests for audit findings.

Covers: teacher-only course operations (suggest-similar auth, course
detail ownership), admin-only scholar deletion and subject deletion,
and session invalidation on student password reset.
"""
import base64
import os
import uuid
from urllib.parse import quote

import pytest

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


async def test_course_detail_available_to_any_teacher(client, admin_client):
    """Any authenticated teacher may read any course's detail (shared content)."""
    owner, owner_token = await _make_teacher("course_owner")
    other, other_token = await _make_teacher("course_other")

    resp = await client.post("/api/teacher/courses",
                             headers=_auth(owner_token),
                             json={"title": "Owner's course", "description": "d",
                                   "subject": "Math", "grade": 9, "language": "en"})
    assert resp.status_code == 200, resp.text
    course_id = resp.json()["id"]

    resp = await client.get(f"/api/teacher/courses/{course_id}",
                            headers=_auth(other_token))
    assert resp.status_code == 200, resp.text

    resp = await client.get(f"/api/teacher/courses/{course_id}",
                            headers=_auth(owner_token))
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


async def test_scholar_delete_decrements_enrolled_course_counts(admin_client):
    """Admin deletion removes enrollment rows and corrects persisted counts."""
    sid, _ = await _make_student("stud_delete_enrolled")
    course_ids = [f"course-{uuid.uuid4().hex[:12]}" for _ in range(2)]
    for course_id, count in zip(course_ids, (3, 1)):
        await db_exec(
            "INSERT INTO courses (id, title, enrollment_count) VALUES (?, 'Course', ?)",
            (course_id, count),
        )
        await db_exec(
            "INSERT INTO course_progress (student_id, course_id) VALUES (?, ?)",
            (sid, course_id),
        )

    response = await admin_client.delete(f"/teacher/scholars/{sid}")

    assert response.status_code == 200, response.text
    counts = await _fetch_rows(
        "SELECT id, enrollment_count FROM courses WHERE id IN (?, ?) ORDER BY id",
        tuple(sorted(course_ids)),
    )
    assert {row[0]: row[1] for row in counts} == {
        course_ids[0]: 2,
        course_ids[1]: 0,
    }
    assert await _fetch_rows("SELECT 1 FROM course_progress WHERE student_id = ?", (sid,)) == []


async def test_subject_delete_requires_admin(client, admin_client):
    """Only admins may delete a subject from the shared taxonomy."""
    from app.async_db import db_fetch_one

    subject_name = f"SecurityTestSubject-{uuid.uuid4().hex[:8]}"
    resp = await admin_client.post("/teacher/subjects",
                                   json={"name": subject_name, "symbol": "ST", "class_name": "9"})
    assert resp.status_code == 200, resp.text
    subject_id = resp.json()["id"]
    topic = await admin_client.post("/teacher/resource-topics", json={
        "subject": subject_name, "name": "Security delete topic",
    })
    assert topic.status_code == 200, topic.text
    topic_id = topic.json()["id"]
    deck_id = f"DECK-{uuid.uuid4().hex[:12]}"
    await db_exec(
        "INSERT INTO flashcard_decks (id, title, topic_id, created_by) "
        "VALUES (?, 'Security delete deck', ?, 'admin')",
        (deck_id, topic_id),
    )

    _, teacher_token = await _make_teacher("subject_teacher")
    resp = await client.delete(f"/teacher/subjects/{subject_id}", headers=_auth(teacher_token))
    assert resp.status_code == 403

    resp = await admin_client.delete(f"/teacher/subjects/{subject_id}")
    assert resp.status_code == 200
    deck = await db_fetch_one("SELECT topic_id FROM flashcard_decks WHERE id = ?", (deck_id,))
    assert deck["topic_id"] is None


async def test_deleting_teacher_profile_removes_only_its_synthetic_scholar(
        client, admin_client):
    """Profile deletion removes its paired roster row without touching courses."""
    import os
    from app.async_db import db_fetch_one
    from app.database import PROFILE_ICONS_DIR, UPLOAD_DIR

    username = f"profile-delete-{uuid.uuid4().hex[:8]}"
    created = await admin_client.post("/teacher/profiles", json={
        "username": username, "password": "TeacherPass123",
        "name": "Temporary Teacher",
    })
    assert created.status_code == 200, created.text
    scholar_id = created.json()["scholar_id"]
    icon_path = os.path.join(PROFILE_ICONS_DIR, f"{scholar_id}_icon.png")
    icon_bytes = b"profile icon bytes"
    with open(icon_path, "wb") as icon:
        icon.write(icon_bytes)
    icon_route = f"/student/profile/icon/{scholar_id}"
    before_delete = await admin_client.get(icon_route)
    assert before_delete.status_code == 200, before_delete.text
    assert before_delete.content == icon_bytes

    course_id = f"CRS-{uuid.uuid4().hex[:12]}"
    course_dir = os.path.join(UPLOAD_DIR, "courses", course_id, "assets")
    os.makedirs(course_dir, exist_ok=True)
    course_asset = os.path.join(course_dir, "lesson.bin")
    with open(course_asset, "wb") as asset:
        asset.write(b"course remains")
    await db_exec(
        "INSERT INTO courses (id, title, teacher_username, enrollment_count) "
        "VALUES (?, 'Retained course', ?, 1)",
        (course_id, username),
    )
    await db_exec(
        "INSERT INTO course_progress (student_id, course_id) VALUES (?, ?)",
        (scholar_id, course_id),
    )
    await db_exec(
        "INSERT INTO activity_logs (scholar_id, action) VALUES (?, 'test')",
        (scholar_id,),
    )

    old_login = await client.post("/token", data={
        "username": username, "password": "TeacherPass123",
    })
    assert old_login.status_code == 200, old_login.text
    teacher_token = old_login.json()["access_token"]

    deleted = await admin_client.delete(f"/teacher/profiles/{username}")

    assert deleted.status_code == 200, deleted.text
    assert await db_fetch_one("SELECT id FROM scholars WHERE id = ?", (scholar_id,)) is None
    assert await db_fetch_one("SELECT username FROM users WHERE username = ?", (username,)) is None
    assert not os.path.exists(icon_path)
    assert (await admin_client.get(icon_route)).status_code == 404
    assert await db_fetch_one(
        "SELECT id FROM activity_logs WHERE scholar_id = ?", (scholar_id,),
    ) is None
    roster = await admin_client.get("/teacher/students")
    assert roster.status_code == 200, roster.text
    assert all(student["id"] != scholar_id for student in roster.json()["students"])
    assert await db_fetch_one("SELECT id FROM courses WHERE id = ?", (course_id,)) is not None
    course = await db_fetch_one(
        "SELECT enrollment_count FROM courses WHERE id = ?", (course_id,),
    )
    assert course["enrollment_count"] == 0
    assert os.path.isfile(course_asset)
    assert (await client.get("/teacher/me", headers=_auth(teacher_token))).status_code == 401


async def test_reserved_username_can_be_reset_and_deleted_by_encoded_path(
        client, admin_client):
    """Encoded reserved identity characters survive reset and profile deletion."""
    from app.async_db import db_fetch_one

    username = f"teacher/{uuid.uuid4().hex[:8]}?#"
    created = await admin_client.post("/teacher/profiles", json={
        "username": username, "password": "TeacherPass123",
        "name": "Path Character Teacher",
    })
    assert created.status_code == 200, created.text
    scholar_id = created.json()["scholar_id"]
    username_path = quote(username, safe="")

    reset = await admin_client.post(
        f"/teacher/reset-password/{username_path}",
        json={"new_password": "ResetPass456"},
    )
    assert reset.status_code == 200, reset.text
    assert (await client.post("/token", data={
        "username": username, "password": "TeacherPass123",
    })).status_code == 401
    new_login = await client.post("/token", data={
        "username": username, "password": "ResetPass456",
    })
    assert new_login.status_code == 200, new_login.text

    deleted = await admin_client.delete(f"/teacher/profiles/{username_path}")

    assert deleted.status_code == 200, deleted.text
    assert await db_fetch_one(
        "SELECT username FROM users WHERE username = ?", (username,),
    ) is None
    assert await db_fetch_one(
        "SELECT id FROM scholars WHERE id = ?", (scholar_id,),
    ) is None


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


async def test_password_required_for_default_admin_enable_and_student_creation(client, admin_client):
    """Provisioned accounts use supplied passwords; disabled admin sessions stay revoked."""
    admin_token = await _make_admin("admin_contract")

    resp = await client.post("/teacher/disable-default-admin", headers=_auth(admin_token))
    assert resp.status_code == 200, resp.text
    assert (await admin_client.get("/whoami")).status_code == 401

    resp = await client.post("/teacher/enable-default-admin", headers=_auth(admin_token))
    assert resp.status_code == 422
    resp = await client.post("/teacher/enable-default-admin", headers=_auth(admin_token),
                             json={"new_password": ""})
    assert resp.status_code == 422
    row = await _fetch_rows("SELECT hashed_password FROM users WHERE username = 'admin'")
    assert row[0][0] == "DISABLED"

    resp = await client.post("/teacher/enable-default-admin", headers=_auth(admin_token),
                             json={"new_password": "ChosenPass456"})
    assert resp.status_code == 200, resp.text
    assert (await admin_client.get("/whoami")).status_code == 401
    assert (await client.post("/token", data={"username": "admin", "password": "lumina2026"})).status_code == 401
    resp = await client.post("/token", data={"username": "admin", "password": "ChosenPass456"})
    assert resp.status_code == 200, resp.text

    for payload in ({"username": "student_contract"},
                    {"username": "student_contract", "password": ""}):
        resp = await client.post("/api/admin/create-student", headers=_auth(admin_token), json=payload)
        assert resp.status_code == 422
        assert await _fetch_rows("SELECT id FROM scholars WHERE username = 'student_contract'") == []

    resp = await client.post("/api/admin/create-student", headers=_auth(admin_token), json={
        "username": "student_contract", "name": "Contract Student", "password": "StudentPass456"
    })
    assert resp.status_code == 200, resp.text
    resp = await client.post("/student/token", json={"username": "student_contract", "password": "StudentPass456"})
    assert resp.status_code == 200, resp.text


async def test_student_login_does_not_reveal_whether_an_account_exists(client):
    """An unknown user and a wrong password return the same 401 body."""
    from app.routers import auth as auth_router

    auth_router._login_attempts.clear()
    await _make_student("stud_enumeration")
    wrong = await client.post(
        "/student/token",
        json={"username": "stud_enumeration", "password": "WrongPass123"},
    )
    unknown = await client.post(
        "/student/token",
        json={"username": "nobody_here", "password": "WrongPass123"},
    )
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json()["detail"] == unknown.json()["detail"]
    auth_router._login_attempts.clear()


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


@pytest.mark.parametrize("pruned_session", [False, True])
async def test_logout_with_expired_session_revokes_renewal_tokens(client, pruned_session):
    """Logout revokes renewal credentials even after access-token pruning."""
    sid, session_token = await _make_student("stud_expired_logout")
    refresh_token = f"refresh-{uuid.uuid4().hex}"
    persistent_key = f"persistent-{uuid.uuid4().hex}"
    await db_exec("UPDATE sessions SET expiry = '2000-01-01' WHERE token = ?", (session_token,))
    await db_exec(
        "INSERT INTO refresh_tokens (token, username, role, used, expires_at) "
        "VALUES (?, ?, 'student', 0, datetime('now', '+6 days'))",
        (refresh_token, sid),
    )
    await db_exec(
        "INSERT INTO persistent_keys (token, username, role, used, expires_at) "
        "VALUES (?, ?, 'student', 0, datetime('now', '+300 days'))",
        (persistent_key, sid),
    )

    if pruned_session:
        await db_exec("DELETE FROM sessions WHERE token = ?", (session_token,))
    response = await client.post(
        "/logout", headers=_auth(session_token),
        json={"refresh_token": refresh_token, "persistent_key": persistent_key},
    )

    assert response.status_code == 303
    assert await _fetch_rows("SELECT 1 FROM sessions WHERE username = ?", (sid,)) == []
    assert await _fetch_rows("SELECT 1 FROM refresh_tokens WHERE token = ?", (refresh_token,)) == []
    assert await _fetch_rows("SELECT 1 FROM persistent_keys WHERE token = ?", (persistent_key,)) == []
    assert (await client.post(
        "/student/refresh-token", json={"refresh_token": refresh_token},
    )).status_code == 401
    assert (await client.post(
        "/student/renew-session", json={"persistent_key": persistent_key},
    )).status_code == 401


async def test_logout_does_not_revoke_tokens_from_username_alone(client):
    """A username or expired access token cannot revoke live account credentials."""
    sid, session_token = await _make_student("stud_logout_requires_token")

    response = await client.post("/logout", json={"username": sid})

    assert response.status_code == 303
    assert await _fetch_rows("SELECT 1 FROM sessions WHERE token = ?", (session_token,))
    await db_exec("UPDATE sessions SET expiry = '2000-01-01' WHERE token = ?", (session_token,))
    active = await client.post("/student/token", json={
        "username": "stud_logout_requires_token", "password": "TestPass123",
    })
    assert active.status_code == 200, active.text
    client.cookies.clear()
    assert (await client.post("/logout", headers=_auth(session_token))).status_code == 303
    assert (await client.get("/whoami", headers=_auth(active.json()["token"]))).status_code == 200


async def test_login_upgrades_legacy_bcrypt_cost(client):
    """A weak stored bcrypt hash is upgraded to the current cost after login."""
    import bcrypt
    from app.dependencies import needs_rehash

    sid, _ = await _make_student("stud_rehash")
    await _make_teacher("teacher_rehash")
    weak = bcrypt.hashpw(b"TestPass123", bcrypt.gensalt(rounds=4)).decode()
    await db_exec("UPDATE scholars SET hashed_password = ? WHERE id = ?", (weak, sid))
    await db_exec(
        "UPDATE users SET hashed_password = ? WHERE username = ?",
        (weak, "teacher_rehash"),
    )
    assert needs_rehash(weak)

    student = await client.post("/student/token", json={
        "username": "stud_rehash", "password": "TestPass123",
    })
    teacher = await client.post("/token", data={
        "username": "teacher_rehash", "password": "TestPass123",
    })
    assert student.status_code == 200, student.text
    assert teacher.status_code == 200, teacher.text

    for rows in (
        await _fetch_rows("SELECT hashed_password FROM scholars WHERE id = ?", (sid,)),
        await _fetch_rows("SELECT hashed_password FROM users WHERE username = 'teacher_rehash'"),
    ):
        stored = rows[0][0]
        assert not needs_rehash(stored)
        assert verify_password("TestPass123", stored)


async def test_unknown_and_disabled_logins_still_run_bcrypt(client, monkeypatch):
    """Missing or disabled accounts do not return faster than wrong passwords."""
    from app import dependencies
    from app.routers import auth as auth_router

    auth_router._login_attempts.clear()
    calls = []
    original = dependencies.bcrypt_lib.checkpw

    def counted(password, hashed):
        calls.append(hashed)
        return original(password, hashed)

    monkeypatch.setattr(dependencies.bcrypt_lib, "checkpw", counted)
    unknown_student = await client.post("/student/token", json={
        "username": "nobody_here_bcrypt", "password": "WrongPass123",
    })
    unknown_teacher = await client.post("/token", data={
        "username": "nobody_here_bcrypt", "password": "WrongPass123",
    })
    await db_exec("UPDATE users SET hashed_password = 'DISABLED' WHERE username = 'admin'")
    disabled_admin = await client.post("/token", data={
        "username": "admin", "password": "WrongPass123",
    })
    assert unknown_student.status_code == 401
    assert unknown_teacher.status_code == 401
    assert disabled_admin.status_code == 401
    assert len(calls) >= 3, "login returned before running bcrypt"
    auth_router._login_attempts.clear()


async def test_admin_reset_required_flag_is_not_ignored(client):
    """A forced-reset flag on the built-in admin is reported by login and profile."""
    await db_exec("UPDATE users SET reset_required = 1 WHERE username = 'admin'")
    resp = await client.post("/token", data={"username": "admin", "password": "lumina2026"})
    assert resp.status_code == 200, resp.text
    assert resp.json()["reset_required"] == 1
    me = await client.get("/teacher/me", headers=_auth(resp.json()["access_token"]))
    assert me.status_code == 200
    assert me.json()["reset_required"] == 1


async def _fetch_rows(sql, params=()):
    """Fetch rows outside a request context (SQLite thread wrapper)."""
    from app.async_db import db_fetch
    return await db_fetch(sql, params)

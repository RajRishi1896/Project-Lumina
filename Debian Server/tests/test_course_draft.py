"""Regression: Save Draft must unpublish a published course via PUT."""
import uuid

import pytest


def _auth(token):
    """Build the Authorization header for a token."""
    return {"Authorization": f"Bearer {token}"}


async def _make_student(name):
    """Create a student account and session; return (id, token)."""
    from app.async_db import db_exec
    from app.dependencies import hash_password
    sid = f"LUMINA_TEST-{uuid.uuid4().hex[:12]}"
    token = f"LUMINA_HUB-{uuid.uuid4().hex}"
    await db_exec(
        "INSERT INTO scholars (id, username, name, hashed_password, reset_required, grade) VALUES (?, ?, ?, ?, 0, 'General')",
        (sid, name, name, hash_password("TestPass123")))
    await db_exec(
        "INSERT INTO sessions (token, username, role, used, expiry) VALUES (?, ?, 'student', 0, datetime('now', '+1 day'))",
        (token, sid))
    return sid, token








@pytest.mark.asyncio
async def test_enroll_unenroll_roundtrip(admin_client, client):
    """Enroll then unenroll returns 200, removes the row, decrements count."""
    from app.async_db import db_exec, db_fetch_one
    r = await admin_client.post("/api/teacher/courses", json={
        "title": "Unenroll Course", "subject": "General", "grade": 5, "language": "en"})
    assert r.status_code == 200, r.text
    cid = r.json()["id"]
    await db_exec(
        "INSERT INTO course_resources (id, course_id, resource_type, title, position) VALUES (?, ?, 'textbook', 'Ch 1', 0)",
        ("RES-unenroll-seed", cid))
    r = await admin_client.post(f"/api/teacher/courses/{cid}/publish")
    assert r.is_success

    sid, token = await _make_student("stu_unenroll")
    r = await client.post(f"/api/courses/{cid}/enroll", headers=_auth(token))
    assert r.status_code == 200, r.text
    count = (await db_fetch_one("SELECT enrollment_count FROM courses WHERE id = ?", (cid,)))["enrollment_count"]
    assert count == 1

    r = await client.delete(f"/api/courses/{cid}/enroll", headers=_auth(token))
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "ok" and r.json()["course_id"] == cid

    row = await db_fetch_one("SELECT 1 FROM course_progress WHERE student_id = ? AND course_id = ?", (sid, cid))
    assert row is None, "unenroll must delete the enrollment row"
    count = (await db_fetch_one("SELECT enrollment_count FROM courses WHERE id = ?", (cid,)))["enrollment_count"]
    assert count == 0, "unenroll must decrement the enrollment count"

    # Second unenroll has no row left: 404, and the count stays floored at 0.
    r = await client.delete(f"/api/courses/{cid}/enroll", headers=_auth(token))
    assert r.status_code == 404
    count = (await db_fetch_one("SELECT enrollment_count FROM courses WHERE id = ?", (cid,)))["enrollment_count"]
    assert count == 0

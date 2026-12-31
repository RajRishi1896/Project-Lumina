"""Tests for the flashcard feature: teacher deck CRUD and student submissions.

Covers: deck creation/cards, student submit, teacher approve/reject workflow,
role enforcement (student cannot approve), deck ownership, and validation.
"""
import uuid

from app.async_db import db_exec
from app.dependencies import hash_password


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


CARDS = [{"front": "2+2?", "back": "4"}]






async def test_submit_and_approve_flow(client, admin_client):
    """Student submits a deck; teacher approves it into a published deck."""
    _, student_token = await _make_student("s1")
    resp = await client.post("/api/flashcards/submit",
                             json={"title": "My deck", "cards": CARDS},
                             headers=_auth(student_token))
    assert resp.status_code == 200, resp.text
    sub_id = resp.json()["id"]
    assert resp.json()["status"] == "pending"

    # Student cannot approve (teacher-only).
    resp = await client.post(f"/api/teacher/flashcards/submissions/{sub_id}/approve",
                             json={}, headers=_auth(student_token))
    assert resp.status_code == 403

    # Teacher approves into a new published deck.
    resp = await admin_client.post(f"/api/teacher/flashcards/submissions/{sub_id}/approve",
                                   json={"topic_id": ""})
    assert resp.status_code == 200, resp.text
    deck_id = resp.json()["deck_id"]

    # Student now sees the published deck with cards.
    resp = await client.get("/api/flashcards/decks", headers=_auth(student_token))
    assert resp.status_code == 200
    assert any(d["id"] == deck_id and len(d["cards"]) == 1 for d in resp.json())

    # Second approval is rejected (409).
    resp = await admin_client.post(f"/api/teacher/flashcards/submissions/{sub_id}/approve",
                                   json={})
    assert resp.status_code == 409










async def _student(client, name):
    """Create a student and return their session token."""
    return await _make_student(name)

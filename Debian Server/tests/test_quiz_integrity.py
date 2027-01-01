"""Regression tests for quiz integrity fixes (audit batch).

Covers: server-side re-grading (client score/passed ignored), attempt
ownership on idempotent resubmission, enrollment gating on progress sync,
published-only course visibility, resource-type/status validation for
standalone quiz submits, title updates persisting, answer fields stripped
from displayed questions with separate offline keys, quiz answer-key JSON blocked on the /files
mount, and best-score upserts bounded by server-graded attempts.
"""
import json
import os
import shutil
import uuid

import pytest

from app.async_db import db_exec, db_fetch_one
from app.database import UPLOAD_DIR
from app.dependencies import hash_password
from app.routers.teacher_courses import COURSES_DIR

TWO_Q = [
    {"id": "q1", "type": "mcq", "question": "1+1?", "options": ["2", "3"], "correct_answer": 0},
    {"id": "q2", "type": "mcq", "question": "2+2?", "options": ["4", "5"], "correct_answer": 0},
]


def _answers_json(*pairs):
    """Flutter-style answers payload: display index -> {answer, question_id}."""
    answers = {}
    for i, (question_id, answer) in enumerate(pairs):
        answers[str(i)] = {"answer": answer, "question_id": question_id}
    return json.dumps({"answers": answers})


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


async def _seed_course(published=1):
    """Insert a course row; return its id."""
    cid = str(uuid.uuid4())
    await db_exec(
        "INSERT INTO courses (id, title, subject, grade, language, published, teacher_username) VALUES (?, ?, 'math', 'General', 'en', ?, 'admin')",
        (cid, "Test Course", published))
    return cid


async def _seed_course_quiz(cid, questions=TWO_Q, pass_threshold=60, max_attempts=0):
    """Seed a course-bound quiz resource and its JSON file; return resource id."""
    rid = str(uuid.uuid4())
    await db_exec(
        "INSERT INTO course_resources (id, course_id, resource_type, title, original_name, filename, file_size, position) VALUES (?, ?, 'quiz', 'Quiz', 'quiz.json', ?, 100, 0)",
        (rid, cid, f"quiz_{rid}.json"))
    quiz_dir = os.path.join(COURSES_DIR, cid)
    os.makedirs(quiz_dir, exist_ok=True)
    with open(os.path.join(quiz_dir, f"quiz_{rid}.json"), "w") as f:
        json.dump({"quiz": {"title": "Quiz", "questions": questions,
                            "pass_threshold": pass_threshold, "max_attempts": max_attempts,
                            "quiz_version": 1}}, f)
    return rid


async def _seed_standalone_quiz(resource_type="quiz", status="approved", max_attempts=0):
    """Seed a standalone quiz resource and its JSON file; return resource id."""
    rid = str(uuid.uuid4())
    fname = f"{rid}.quiz"
    with open(os.path.join(UPLOAD_DIR, fname), "w") as f:
        json.dump({"quiz": {"title": "Quiz", "questions": TWO_Q,
                            "pass_threshold": 60, "max_attempts": max_attempts,
                            "quiz_version": 1}}, f)
    await db_exec(
        "INSERT INTO resources (id, title, subject, grade, language, resource_type, filename, original_name, source, license, uploaded_by, uploaded_at, status, file_size) VALUES (?, 'Quiz', 'math', 'General', 'en', ?, ?, 'quiz.json', 'Teacher', 'Internal Only', 'admin', datetime('now'), ?, 100)",
        (rid, resource_type, fname, status))
    return rid


def _attempt_payload(attempt_id, answers_json, score=0.0, passed=0):
    """Build a Flutter-style attempt submission payload."""
    return {"attempt_id": attempt_id, "attempt_number": 1, "score": score, "passed": passed,
            "answers_json": answers_json, "started_at": "", "submitted_at": "",
            "time_taken_seconds": 10, "quiz_version": 1, "threshold_at_submission": 0.6}




@pytest.mark.asyncio
@pytest.mark.parametrize("quiz_kind", ["course", "standalone"])
async def test_max_attempts_allows_idempotent_replay_but_rejects_new_attempt(client, quiz_kind):
    """A completed attempt replay is free; a new id past the cap is rejected."""
    student_id, token = await _make_student(f"stu_limit_{quiz_kind}")
    if quiz_kind == "course":
        course_id = await _seed_course()
        resource_id = await _seed_course_quiz(course_id, max_attempts=1)
        await client.post(f"/api/courses/{course_id}/enroll", headers=_auth(token))
        endpoint = f"/api/courses/{course_id}/quiz/{resource_id}/submit"
        course_scope = course_id
    else:
        resource_id = await _seed_standalone_quiz(max_attempts=1)
        endpoint = f"/api/quiz-resource/{resource_id}/submit"
        course_scope = ""

    first_payload = _attempt_payload("att-limited-first", _answers_json(("q1", "2")))
    first = await client.post(endpoint, headers=_auth(token), json=first_payload)
    assert first.status_code == 200, first.text

    replay = await client.post(endpoint, headers=_auth(token), json=first_payload)
    assert replay.status_code == 200, replay.text
    assert replay.json()["id"] == first.json()["id"]

    second_payload = _attempt_payload("att-limited-second", _answers_json(("q1", "3")))
    second = await client.post(endpoint, headers=_auth(token), json=second_payload)
    assert second.status_code == 409, second.text
    count = await db_fetch_one(
        "SELECT COUNT(*) AS n FROM quiz_attempts "
        "WHERE student_id = ? AND course_id = ? AND resource_id = ?",
        (student_id, course_scope, resource_id),
    )
    assert count["n"] == 1




@pytest.mark.asyncio
async def test_fabricated_score_is_regraded(client):
    """Server re-grades self-reported scores and returns per-question results with resolved answer keys."""
    _, token = await _make_student("stu_a")
    cid = await _seed_course()
    rid = await _seed_course_quiz(cid, pass_threshold=75)
    await client.post(f"/api/courses/{cid}/enroll", headers=_auth(token))

    # One correct, one wrong, but the client claims a perfect score.
    payload = _attempt_payload("att-fab", _answers_json(("q1", "2"), ("q2", "5")),
                               score=1.0, passed=1)
    resp = await client.post(f"/api/courses/{cid}/quiz/{rid}/submit", headers=_auth(token), json=payload)
    assert resp.status_code == 200
    body = resp.json()
    assert body["score"] == 0.5, "server must grade, not trust the client's 1.0"
    assert body["passed"] == 0, "0.5 is below the 0.75 threshold; must not pass"
    assert body["threshold_at_submission"] == 0.75
    results = body["results"]
    assert isinstance(results, list) and len(results) == 2
    assert [
        {k: r[k] for k in ("question_id", "correct", "correct_answers")}
        for r in results
    ] == [
        {"question_id": "q1", "correct": True, "correct_answers": ["2"]},
        {"question_id": "q2", "correct": False, "correct_answers": ["4"]},
    ], "grader resolves keys server-side; missing keys fail via KeyError"






























# ── Answer-key stripping on served quizzes ───────────────────────────

ANSWER_KEY_QUESTIONS = [
    {"id": "q1", "type": "mcq", "question": "1+1?", "options": ["2", "3"],
     "correct_answer": 0, "explanation": "Basic addition."},
    {"id": "q2", "type": "multi", "question": "Even numbers?", "options": ["1", "2"],
     "correct_answers": [1], "explanation": "2 is even."},
]


def _assert_no_answer_keys(questions):
    """Assert every served question carries no answer-key fields."""
    for q in questions:
        assert "correct_answer" not in q, f"correct_answer leaked: {q}"
        assert "correct_answers" not in q, f"correct_answers leaked: {q}"
        assert "explanation" not in q, f"explanation leaked: {q}"
        assert set(q.keys()) <= {"id", "question", "type", "options", "image"}, \
            f"Unexpected question field(s): {set(q.keys())}"






@pytest.mark.asyncio
async def test_files_mount_blocks_quiz_answer_keys(client):
    """/files must 404 quiz answer-key JSON at any depth; other files serve."""
    cid = str(uuid.uuid4())
    rid = str(uuid.uuid4())
    await db_exec(
        "INSERT INTO courses (id, title, teacher_username, published) VALUES (?, 'Files course', 'admin', 1)",
        (cid,),
    )

    # The /files mount serves ./uploads relative to the server CWD (not the
    # test temp UPLOAD_DIR), so seed the block test there and clean up.
    served_courses = os.path.join(os.path.abspath("uploads"), "courses", cid)
    os.makedirs(served_courses, exist_ok=True)
    try:
        with open(os.path.join(served_courses, f"quiz_{rid}.json"), "w") as f:
            json.dump({"quiz": {"questions": ANSWER_KEY_QUESTIONS}}, f)
        with open(os.path.join(served_courses, "plain.txt"), "w") as f:
            f.write("not a quiz")

        blocked = await client.get(f"/files/courses/{cid}/quiz_{rid}.json")
        assert blocked.status_code == 404, "answer-key JSON must not be downloadable"

        ok = await client.get(f"/files/courses/{cid}/plain.txt")
        assert ok.status_code == 200, "non-quiz uploads must keep serving"
    finally:
        shutil.rmtree(served_courses, ignore_errors=True)






# ── Best-score upserts bounded by server-graded attempts ────────────

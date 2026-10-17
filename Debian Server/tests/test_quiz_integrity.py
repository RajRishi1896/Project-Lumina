"""Regression tests for quiz integrity fixes (audit batch).

Covers: server-side re-grading (client score/passed ignored), attempt
ownership on idempotent resubmission, enrollment gating on progress sync,
published-only course visibility, resource-type/status validation for
standalone quiz submits, title updates persisting, answer fields stripped
from displayed questions with separate offline keys, quiz answer-key JSON blocked on the /files
mount, and best-score upserts bounded by server-graded attempts.
"""
import asyncio
import json
import os
import shutil
import uuid
from urllib.parse import quote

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
@pytest.mark.parametrize("operation", ["create", "update"])
@pytest.mark.parametrize("invalid_limit", [True, -1, 51, None, "2"])
async def test_standalone_quiz_attempt_limit_is_validated_at_write(client, admin_client, operation, invalid_limit):
    """Standalone quiz writes reject limits outside the 0..50 integer contract."""
    payload = {
        "title": "Bounded attempts",
        "questions": [{
            "id": "q1", "type": "mcq", "question": "1+1?",
            "options": ["2", "3"], "correct_answer": 0,
        }],
        "max_attempts": invalid_limit,
    }
    if operation == "create":
        response = await admin_client.post("/api/teacher/quiz-resource", json=payload)
    else:
        rid = await _seed_standalone_quiz()
        response = await admin_client.put(f"/api/teacher/quiz-resource/{rid}", json=payload)
    assert response.status_code == 400, response.text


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
@pytest.mark.parametrize("quiz_kind", ["course", "standalone"])
async def test_concurrent_final_quiz_attempts_cannot_exceed_cap(client, quiz_kind):
    """The cap check and insert serialize at the database boundary."""
    student_id, token = await _make_student(f"stu_race_{quiz_kind}")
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

    responses = await asyncio.gather(*(
        client.post(
            endpoint,
            headers=_auth(token),
            json=_attempt_payload(attempt_id, _answers_json(("q1", answer))),
        )
        for attempt_id, answer in (("att-race-a", "2"), ("att-race-b", "3"))
    ))
    assert sorted(response.status_code for response in responses) == [200, 409]
    count = await db_fetch_one(
        "SELECT COUNT(*) AS n FROM quiz_attempts "
        "WHERE student_id = ? AND course_id = ? AND resource_id = ?",
        (student_id, course_scope, resource_id),
    )
    assert count["n"] == 1


@pytest.mark.asyncio
async def test_fabricated_score_is_regraded(client):
    """A client that self-reports score=100 is graded by the server instead."""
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


@pytest.mark.asyncio
async def test_submit_returns_per_question_results(client):
    """The submit response carries per-question grading for the review screen.

    The served quiz strips the answer key (the client cannot grade locally),
    so the key must arrive only AFTER the attempt is stored.
    """
    _, token = await _make_student("stu_results")
    cid = await _seed_course()
    rid = await _seed_course_quiz(cid, pass_threshold=75)
    await client.post(f"/api/courses/{cid}/enroll", headers=_auth(token))

    payload = _attempt_payload("att-results", _answers_json(("q1", "2"), ("q2", "5")))
    resp = await client.post(f"/api/courses/{cid}/quiz/{rid}/submit", headers=_auth(token), json=payload)
    assert resp.status_code == 200
    body = resp.json()
    results = body["results"]
    assert isinstance(results, list) and len(results) == 2
    assert results[0]["question_id"] == "q1"
    assert results[0]["correct"] is True
    assert results[0]["correct_answers"] == ["2"], "key resolves to option text"
    assert results[1]["question_id"] == "q2"
    assert results[1]["correct"] is False
    assert results[1]["correct_answers"] == ["4"]
    # The aggregate must agree with the per-question verdicts.
    assert body["score"] == 0.5


@pytest.mark.asyncio
async def test_standalone_submit_returns_results(client):
    """Standalone quiz submits return the same per-question results shape."""
    _, token = await _make_student("stu_sa_results")
    rid = await _seed_standalone_quiz()

    payload = _attempt_payload("att-sa-results", _answers_json(("q1", "3"), ("q2", "4")))
    resp = await client.post(f"/api/quiz-resource/{rid}/submit", headers=_auth(token), json=payload)
    assert resp.status_code == 200
    results = resp.json()["results"]
    assert len(results) == 2
    assert results[0]["correct"] is False
    assert results[0]["correct_answers"] == ["2"]
    assert results[1]["correct"] is True
    assert results[1]["correct_answers"] == ["4"]
    assert resp.json()["score"] == 0.5


@pytest.mark.asyncio
async def test_standalone_quiz_update_versions_attempt_replays(client, admin_client):
    """Cached-version submissions and replays use their original answer key."""
    _, student_token = await _make_student("stu_quiz_version")
    rid = await _seed_standalone_quiz()
    payload = _attempt_payload(
        "att-quiz-version", _answers_json(("q1", "2"), ("q2", "4")),
    )
    first = await client.post(
        f"/api/quiz-resource/{rid}/submit",
        headers=_auth(student_token),
        json=payload,
    )
    assert first.status_code == 200, first.text
    assert first.json()["score"] == 1.0

    updated = await admin_client.put(
        f"/api/teacher/quiz-resource/{rid}",
        json={
            "title": "Revised quiz",
            "questions": [{
                "id": "q1", "type": "mcq", "question": "Revised?",
                "options": ["2", "3"], "correct_answer": 1,
            }],
        },
    )
    assert updated.status_code == 200, updated.text
    current = await client.get(
        f"/api/quiz-resource/{rid}", headers=_auth(student_token),
    )
    assert current.status_code == 200, current.text
    assert current.json()["quiz"]["quiz_version"] == 2

    replay = await client.post(
        f"/api/quiz-resource/{rid}/submit",
        headers=_auth(student_token),
        json=payload,
    )
    assert replay.status_code == 200, replay.text
    assert replay.json()["score"] == first.json()["score"]
    assert replay.json()["results"] == first.json()["results"]
    assert replay.json()["_answer_key"] == first.json()["_answer_key"]

    # This is a queued offline attempt with a new id: its cached v1 answers
    # must still be graded against v1 after the teacher has saved v2.
    offline_payload = _attempt_payload(
        "att-quiz-version-offline", _answers_json(("q1", "2"), ("q2", "4")),
    )
    offline = await client.post(
        f"/api/quiz-resource/{rid}/submit",
        headers=_auth(student_token),
        json=offline_payload,
    )
    assert offline.status_code == 200, offline.text
    assert offline.json()["quiz_version"] == 1
    assert offline.json()["score"] == 1.0
    assert len(offline.json()["results"]) == 2
    assert offline.json()["results"][0]["correct_answers"] == ["2"]


@pytest.mark.asyncio
async def test_standalone_repair_of_missing_quiz_file_does_not_reuse_version(client, admin_client):
    """An unresolvable old definition must not be replaced under its version."""
    _, student_token = await _make_student("stu_missing_quiz_version")
    rid = await _seed_standalone_quiz()
    os.remove(os.path.join(UPLOAD_DIR, f"{rid}.quiz"))

    updated = await admin_client.put(
        f"/api/teacher/quiz-resource/{rid}",
        json={
            "title": "Recovered quiz",
            "questions": [{
                "id": "q1", "type": "mcq", "question": "Recovered?",
                "options": ["yes", "no"], "correct_answer": 0,
            }],
        },
    )
    assert updated.status_code == 200, updated.text
    current = await client.get(f"/api/quiz-resource/{rid}", headers=_auth(student_token))
    assert current.status_code == 200, current.text
    assert current.json()["quiz"]["quiz_version"] == 2

    stale = await client.post(
        f"/api/quiz-resource/{rid}/submit",
        headers=_auth(student_token),
        json=_attempt_payload("att-missing-quiz-old-version", _answers_json(("q1", "yes"))),
    )
    assert stale.status_code == 409, stale.text

    next_update = await admin_client.put(
        f"/api/teacher/quiz-resource/{rid}",
        json={
            "title": "Version 3",
            "questions": [{
                "id": "q1", "type": "mcq", "question": "Version 3?",
                "options": ["yes", "no"], "correct_answer": 1,
            }],
        },
    )
    assert next_update.status_code == 200, next_update.text
    os.remove(os.path.join(UPLOAD_DIR, f"{rid}.quiz"))
    repaired = await admin_client.put(
        f"/api/teacher/quiz-resource/{rid}",
        json={
            "title": "Version 4",
            "questions": [{
                "id": "q1", "type": "mcq", "question": "Version 4?",
                "options": ["yes", "no"], "correct_answer": 0,
            }],
        },
    )
    assert repaired.status_code == 200, repaired.text
    current = await client.get(f"/api/quiz-resource/{rid}", headers=_auth(student_token))
    assert current.status_code == 200, current.text
    assert current.json()["quiz"]["quiz_version"] == 4

    stale_after_repair = await client.post(
        f"/api/quiz-resource/{rid}/submit",
        headers=_auth(student_token),
        json={**_attempt_payload(
            "att-missing-quiz-current-version", _answers_json(("q1", "yes")),
        ), "quiz_version": 3},
    )
    assert stale_after_repair.status_code == 409, stale_after_repair.text


@pytest.mark.asyncio
async def test_offline_course_quiz_attempt_uses_cached_version_after_edit(client, admin_client):
    """A queued course attempt is scored against its cached quiz revision."""
    _, student_token = await _make_student("stu_course_quiz_version")
    cid = await _seed_course()
    rid = await _seed_course_quiz(cid)
    await client.post(f"/api/courses/{cid}/enroll", headers=_auth(student_token))

    updated = await admin_client.put(
        f"/api/teacher/courses/{cid}/quiz/{rid}",
        json={"quiz": {
            "title": "Revised course quiz",
            "questions": [{
                "id": "q1", "type": "mcq", "question": "Revised?",
                "options": ["2", "3"], "correct_answer": 1,
            }],
            "pass_threshold": 60,
            "max_attempts": 0,
        }},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["quiz_version"] == 2

    offline_payload = _attempt_payload(
        "att-course-quiz-version-offline", _answers_json(("q1", "2")),
    )
    response = await client.post(
        f"/api/courses/{cid}/quiz/{rid}/submit",
        headers=_auth(student_token),
        json=offline_payload,
    )
    assert response.status_code == 200, response.text
    assert response.json()["quiz_version"] == 1
    assert response.json()["score"] == 0.5
    assert response.json()["results"][0]["correct_answers"] == ["2"]


@pytest.mark.asyncio
async def test_concurrent_offline_attempt_replay_keeps_versioned_review(client, admin_client):
    """A racing duplicate cannot attach current-version results to a cached row."""
    _, student_token = await _make_student("stu_course_quiz_version_race")
    cid = await _seed_course()
    rid = await _seed_course_quiz(cid)
    await client.post(f"/api/courses/{cid}/enroll", headers=_auth(student_token))
    updated = await admin_client.put(
        f"/api/teacher/courses/{cid}/quiz/{rid}",
        json={"quiz": {
            "title": "Current quiz",
            "questions": [{
                "id": "q1", "type": "mcq", "question": "Current?",
                "options": ["2", "3"], "correct_answer": 1,
            }],
            "pass_threshold": 60,
            "max_attempts": 0,
        }},
    )
    assert updated.status_code == 200, updated.text

    endpoint = f"/api/courses/{cid}/quiz/{rid}/submit"
    responses = await asyncio.gather(*(
        client.post(
            endpoint,
            headers=_auth(student_token),
            json=_attempt_payload(
                "att-course-quiz-version-race", _answers_json(("q1", answer)),
            ),
        )
        for answer in ("2", "3")
    ))
    assert all(response.status_code == 200 for response in responses)
    details = [response.json() for response in responses if response.json().get("results") is not None]
    assert details
    assert all(row["quiz_version"] == 1 for row in details)
    assert all(row["results"][0]["correct_answers"] == ["2"] for row in details)


@pytest.mark.asyncio
@pytest.mark.parametrize("quiz_kind", ["course", "standalone"])
async def test_quiz_submit_without_version_uses_current_definition(client, admin_client, quiz_kind):
    """Legacy clients without quiz_version submit against the current definition."""
    _, student_token = await _make_student(f"stu_omitted_version_{quiz_kind}")
    if quiz_kind == "course":
        cid = await _seed_course()
        rid = await _seed_course_quiz(cid)
        await client.post(f"/api/courses/{cid}/enroll", headers=_auth(student_token))
        edit_endpoint = f"/api/teacher/courses/{cid}/quiz/{rid}"
        submit_endpoint = f"/api/courses/{cid}/quiz/{rid}/submit"
        edit_payload = {"quiz": {
            "title": "Current version",
            "questions": [{
                "id": "q1", "type": "mcq", "question": "Current?",
                "options": ["yes", "no"], "correct_answer": 0,
            }],
            "pass_threshold": 60,
            "max_attempts": 0,
        }}
    else:
        rid = await _seed_standalone_quiz()
        edit_endpoint = f"/api/teacher/quiz-resource/{rid}"
        submit_endpoint = f"/api/quiz-resource/{rid}/submit"
        edit_payload = {
            "title": "Current version",
            "questions": [{
                "id": "q1", "type": "mcq", "question": "Current?",
                "options": ["yes", "no"], "correct_answer": 0,
            }],
        }

    updated = await admin_client.put(edit_endpoint, json=edit_payload)
    assert updated.status_code == 200, updated.text
    payload = _attempt_payload(
        f"att-omitted-version-{quiz_kind}", _answers_json(("q1", "yes")),
    )
    payload.pop("quiz_version")
    response = await client.post(
        submit_endpoint, headers=_auth(student_token), json=payload,
    )
    assert response.status_code == 200, response.text
    assert response.json()["quiz_version"] == 2
    assert response.json()["score"] == 1.0


@pytest.mark.asyncio
@pytest.mark.parametrize("quiz_kind", ["course", "standalone"])
async def test_unknown_quiz_version_is_rejected_without_storing_attempt(client, admin_client, quiz_kind):
    """A future version cannot be silently graded against the current quiz."""
    student_id, student_token = await _make_student(f"stu_unknown_version_{quiz_kind}")
    if quiz_kind == "course":
        cid = await _seed_course()
        rid = await _seed_course_quiz(cid)
        await client.post(f"/api/courses/{cid}/enroll", headers=_auth(student_token))
        endpoint = f"/api/courses/{cid}/quiz/{rid}/submit"
        course_id = cid
    else:
        rid = await _seed_standalone_quiz()
        endpoint = f"/api/quiz-resource/{rid}/submit"
        course_id = ""

    edit_endpoint = (
        f"/api/teacher/courses/{course_id}/quiz/{rid}"
        if quiz_kind == "course" else f"/api/teacher/quiz-resource/{rid}"
    )
    edit_payload = {"quiz": {
        "title": "Version 2",
        "questions": [{
            "id": "q1", "type": "mcq", "question": "Updated?",
            "options": ["2", "3"], "correct_answer": 1,
        }],
        "pass_threshold": 60,
        "max_attempts": 0,
    }} if quiz_kind == "course" else {
        "title": "Version 2",
        "questions": [{
            "id": "q1", "type": "mcq", "question": "Updated?",
            "options": ["2", "3"], "correct_answer": 1,
        }],
    }
    updated = await admin_client.put(edit_endpoint, json=edit_payload)
    assert updated.status_code == 200, updated.text

    payload = _attempt_payload("att-unknown-quiz-version", _answers_json(("q1", "2")))
    payload["quiz_version"] = 99
    response = await client.post(endpoint, headers=_auth(student_token), json=payload)
    assert response.status_code == 409, response.text
    count = await db_fetch_one(
        "SELECT COUNT(*) AS n FROM quiz_attempts "
        "WHERE student_id = ? AND course_id = ? AND resource_id = ?",
        (student_id, course_id, rid),
    )
    assert count["n"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid_limit", [True, -1, 51, None, "2"])
async def test_course_quiz_edit_rejects_invalid_attempt_limit_without_saving(
        client, admin_client, invalid_limit):
    """Invalid course limits cannot persist and break later submissions."""
    cid = await _seed_course()
    rid = await _seed_course_quiz(cid)
    quiz_path = os.path.join(COURSES_DIR, cid, f"quiz_{rid}.json")
    response = await admin_client.put(
        f"/api/teacher/courses/{cid}/quiz/{rid}",
        json={"quiz": {
            "questions": [{
                "id": "q1", "type": "mcq", "question": "Updated?",
                "options": ["yes", "no"], "correct_answer": 0,
            }],
            "max_attempts": invalid_limit,
        }},
    )
    assert response.status_code == 400, response.text
    with open(quiz_path, encoding="utf-8") as f:
        saved_quiz = json.load(f)["quiz"]
    assert saved_quiz["max_attempts"] == 0
    assert saved_quiz["quiz_version"] == 1


@pytest.mark.asyncio
async def test_standalone_quiz_update_uses_legacy_stored_filename(client, admin_client):
    """Editing a preserved .json quiz updates the file that GET actually serves."""
    rid = await _seed_standalone_quiz()
    old_path = os.path.join(UPLOAD_DIR, f"{rid}.quiz")
    legacy_name = f"legacy-{rid}.json"
    legacy_path = os.path.join(UPLOAD_DIR, legacy_name)
    os.replace(old_path, legacy_path)
    await db_exec("UPDATE resources SET filename = ? WHERE id = ?", (legacy_name, rid))

    updated = await admin_client.put(
        f"/api/teacher/quiz-resource/{rid}",
        json={
            "title": "Legacy quiz edited",
            "questions": [{
                "id": "q1", "type": "mcq", "question": "Updated?",
                "options": ["yes", "no"], "correct_answer": 1,
            }],
        },
    )
    assert updated.status_code == 200, updated.text

    _, token = await _make_student("stu_legacy_quiz_edit")
    served = await client.get(f"/api/quiz-resource/{rid}", headers=_auth(token))
    assert served.status_code == 200, served.text
    assert served.json()["quiz"]["title"] == "Legacy quiz edited"
    assert served.json()["quiz"]["quiz_version"] == 2


@pytest.mark.asyncio
async def test_soft_delete_keeps_quiz_history_until_recycle_purge(client, admin_client):
    """Recycled quizzes retain queued-attempt history until their hard purge."""
    _, token = await _make_student("recycled_quiz_student")
    rid = await _seed_standalone_quiz()
    updated = await admin_client.put(
        f"/api/teacher/quiz-resource/{rid}",
        json={
            "title": "Versioned quiz",
            "questions": [{
                "id": "q1", "type": "mcq", "question": "Updated?",
                "options": ["yes", "no"], "correct_answer": 0,
            }],
        },
    )
    assert updated.status_code == 200, updated.text
    history = await db_fetch_one(
        "SELECT COUNT(*) AS n FROM quiz_versions WHERE course_id = '' AND resource_id = ?",
        (rid,),
    )
    assert history["n"] == 1

    quiz_url = f"/api/quiz-resource/{rid}"
    assert (await client.get(quiz_url, headers=_auth(token))).status_code == 200
    deleted = await admin_client.delete(f"/teacher/resources/{rid}")
    assert deleted.status_code == 200, deleted.text
    assert (await client.get(quiz_url, headers=_auth(token))).status_code == 404
    retained = await db_fetch_one(
        "SELECT COUNT(*) AS n FROM quiz_versions WHERE course_id = '' AND resource_id = ?",
        (rid,),
    )
    assert retained["n"] == 1

    await db_exec(
        "UPDATE resources SET deleted_at = datetime('now', '-31 days') WHERE id = ?",
        (rid,),
    )
    from app.maintenance import purge_recycled_resources
    await purge_recycled_resources()
    purged = await db_fetch_one(
        "SELECT COUNT(*) AS n FROM quiz_versions WHERE course_id = '' AND resource_id = ?",
        (rid,),
    )
    assert purged["n"] == 0


@pytest.mark.asyncio
async def test_attempt_idempotency_scoped_to_owner(client):
    """Resubmitting another student's attempt_id must not return their data."""
    _, token1 = await _make_student("stu_b1")
    _, token2 = await _make_student("stu_b2")
    cid = await _seed_course()
    rid = await _seed_course_quiz(cid)
    for tok in (token1, token2):
        await client.post(f"/api/courses/{cid}/enroll", headers=_auth(tok))

    payload = _attempt_payload("att-owner", _answers_json(("q1", "2"), ("q2", "4")))
    ok = await client.post(f"/api/courses/{cid}/quiz/{rid}/submit", headers=_auth(token1), json=payload)
    assert ok.status_code == 200

    stolen = await client.post(f"/api/courses/{cid}/quiz/{rid}/submit", headers=_auth(token2), json=payload)
    assert stolen.status_code in (403, 404)
    assert "score" not in stolen.text, "attempt data must not leak"


@pytest.mark.asyncio
async def test_standalone_attempt_idempotency_scoped_to_owner(client):
    """Same ownership rule for standalone quiz submits."""
    _, token1 = await _make_student("stu_b3")
    _, token2 = await _make_student("stu_b4")
    rid = await _seed_standalone_quiz()

    payload = _attempt_payload("att-sa", _answers_json(("q1", "2"), ("q2", "4")))
    ok = await client.post(f"/api/quiz-resource/{rid}/submit", headers=_auth(token1), json=payload)
    assert ok.status_code == 200

    stolen = await client.post(f"/api/quiz-resource/{rid}/submit", headers=_auth(token2), json=payload)
    assert stolen.status_code in (403, 404)
    assert "score" not in stolen.text


@pytest.mark.asyncio
async def test_sync_progress_unpublished_course_404(client):
    """Progress sync on an unpublished course is rejected and creates no row."""
    sid, token = await _make_student("stu_c1")
    cid = await _seed_course(published=0)

    resp = await client.put(f"/api/courses/{cid}/progress", headers=_auth(token),
                            json={"current_position": 1, "completed_count": 1})
    assert resp.status_code == 404
    row = await db_fetch_one("SELECT 1 FROM course_progress WHERE student_id = ? AND course_id = ?", (sid, cid))
    assert row is None, "no enrollment row may be created by progress sync"


@pytest.mark.asyncio
async def test_sync_progress_unenrolled_course_404(client):
    """Progress sync never auto-enrolls a student into a published course."""
    sid, token = await _make_student("stu_c2")
    cid = await _seed_course(published=1)

    resp = await client.put(f"/api/courses/{cid}/progress", headers=_auth(token),
                            json={"current_position": 1, "completed_count": 1})
    assert resp.status_code == 404
    row = await db_fetch_one("SELECT 1 FROM course_progress WHERE student_id = ? AND course_id = ?", (sid, cid))
    assert row is None


@pytest.mark.asyncio
async def test_course_detail_unpublished_404(client, admin_client):
    """Unpublishing hides course detail and quizzes from enrolled students."""
    _, token = await _make_student("stu_d")
    cid = await _seed_course()
    rid = await _seed_course_quiz(cid)
    assert (await client.post(
        f"/api/courses/{cid}/enroll", headers=_auth(token),
    )).status_code == 200
    quiz_url = f"/api/courses/{cid}/quiz/{rid}"
    assert (await client.get(quiz_url, headers=_auth(token))).status_code == 200
    assert (await admin_client.post(
        f"/api/teacher/courses/{cid}/publish",
    )).json()["published"] == 0

    resp = await client.get(f"/api/courses/{cid}", headers=_auth(token))
    assert resp.status_code == 404
    assert (await client.get(quiz_url, headers=_auth(token))).status_code == 404


@pytest.mark.asyncio
async def test_standalone_submit_requires_approved_quiz(client):
    """Standalone submit accepts only approved quiz resources, and re-grades."""
    _, token = await _make_student("stu_e")
    rid = await _seed_standalone_quiz()

    # All-correct answers but the client claims a score of 0; server grades 1.0.
    payload = _attempt_payload("att-e1", _answers_json(("q1", "2"), ("q2", "4")), score=0.0, passed=0)
    resp = await client.post(f"/api/quiz-resource/{rid}/submit", headers=_auth(token), json=payload)
    assert resp.status_code == 200
    body = resp.json()
    assert body["score"] == 1.0
    assert body["passed"] == 1

    bad_type = await _seed_standalone_quiz(resource_type="textbook")
    resp = await client.post(f"/api/quiz-resource/{bad_type}/submit", headers=_auth(token),
                             json=_attempt_payload("att-e2", _answers_json(("q1", "2"), ("q2", "4"))))
    assert resp.status_code == 404

    pending = await _seed_standalone_quiz(status="pending")
    resp = await client.post(f"/api/quiz-resource/{pending}/submit", headers=_auth(token),
                             json=_attempt_payload("att-e3", _answers_json(("q1", "2"), ("q2", "4"))))
    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_title_update_persists(admin_client):
    """PUT with a new title must actually persist it (tautology bug)."""
    resp = await admin_client.post("/api/teacher/quiz-resource", json={
        "title": "Old Title",
        "questions": [{"id": "q1", "type": "mcq", "question": "Q?", "options": ["A", "B"], "correct_answer": 0}],
    })
    assert resp.status_code == 200
    rid = resp.json()["id"]

    up = await admin_client.put(f"/api/teacher/quiz-resource/{rid}", json={
        "title": "New Title",
        "questions": [{"id": "q1", "type": "mcq", "question": "Q?", "options": ["A", "B"], "correct_answer": 0}],
    })
    assert up.status_code == 200

    row = await db_fetch_one("SELECT title FROM resources WHERE id = ?", (rid,))
    assert row["title"] == "New Title"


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
async def test_course_quiz_served_without_answer_keys(client):
    """GET course quiz separates displayed questions from offline keys."""
    _, token = await _make_student("stu_f1")
    cid = await _seed_course()
    rid = await _seed_course_quiz(cid, questions=ANSWER_KEY_QUESTIONS)
    await client.post(f"/api/courses/{cid}/enroll", headers=_auth(token))

    resp = await client.get(f"/api/courses/{cid}/quiz/{rid}", headers=_auth(token))
    assert resp.status_code == 200
    quiz = resp.json()["quiz"]
    _assert_no_answer_keys(quiz["questions"])

    # Display fields survive the strip.
    assert quiz["questions"][0]["question"] == "1+1?"
    assert quiz["questions"][0]["options"] == ["2", "3"]
    assert quiz["questions"][0]["id"] == "q1"

    # The on-disk file still has the key: submitting is graded server-side.
    payload = _attempt_payload("att-strip1", _answers_json(("q1", "2"), ("q2", "1")))
    sub = await client.post(f"/api/courses/{cid}/quiz/{rid}/submit",
                            headers=_auth(token), json=payload)
    assert sub.status_code == 200
    assert sub.json()["score"] == 0.5


@pytest.mark.asyncio
async def test_standalone_quiz_served_without_answer_keys(client):
    """Offline API serves filtered quizzes while both raw file paths stay closed."""
    rid = await _seed_standalone_quiz()
    _, token = await _make_student("stu_f2")

    assert (await client.get(f"/files/{rid}.quiz")).status_code == 404
    assert (await client.get(f"/api/stream/{rid}.quiz")).status_code == 404

    resp = await client.get(f"/api/quiz-resource/{rid}", headers=_auth(token))
    assert resp.status_code == 200
    _assert_no_answer_keys(resp.json()["quiz"]["questions"])


@pytest.mark.asyncio
async def test_files_mount_blocks_quiz_answer_keys(client):
    """/files must 404 quiz answer-key JSON at any depth; other files serve."""
    cid = str(uuid.uuid4())
    rid = str(uuid.uuid4())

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


@pytest.mark.asyncio
async def test_uploaded_course_quiz_definition_is_private_on_raw_file_routes(
        client, admin_client):
    """Quiz uploads stay private even when stored below a course resources directory."""
    course_id = await _seed_course()
    uploaded = await admin_client.post(
        f"/api/teacher/courses/{course_id}/upload-resource",
        params={"resource_type": "quiz"},
        files={
            "file": (
                "answer-key.txt",
                b'{"quiz":{"questions":[{"correct_answer":0}]}}',
                "text/plain",
            ),
        },
    )
    assert uploaded.status_code == 200, uploaded.text
    filename = uploaded.json()["filename"]
    raw_path = f"courses/{course_id}/resources/{filename}"

    for route in (f"/files/{raw_path}", f"/api/stream/{raw_path}"):
        response = await client.get(route)
        assert response.status_code == 404, f"{route}: {response.status_code}"


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["standalone", "course"])
@pytest.mark.parametrize("extension", ["json", "txt"])
async def test_legacy_quiz_filenames_are_private_without_blocking_public_files(
        client, scope, extension):
    """Stored quiz type protects raw definitions independently of extension."""
    if scope == "standalone":
        rid = await _seed_standalone_quiz()
        directory = UPLOAD_DIR
        old_name = f"{rid}.quiz"
        update_sql = "UPDATE resources SET filename = ? WHERE id = ?"
    else:
        cid = await _seed_course()
        rid = await _seed_course_quiz(cid)
        directory = os.path.join(COURSES_DIR, cid)
        old_name = f"quiz_{rid}.json"
        update_sql = "UPDATE course_resources SET filename = ? WHERE id = ?"

    filename = f"legacy quiz {rid}.{extension}"
    os.replace(os.path.join(directory, old_name), os.path.join(directory, filename))
    await db_exec(update_sql, (filename, rid))
    _, student_token = await _make_student("stu_raw_quiz_access")

    if scope == "standalone":
        served = await client.get(f"/api/quiz-resource/{rid}", headers=_auth(student_token))
        assert served.status_code == 200, served.text
        _assert_no_answer_keys(served.json()["quiz"]["questions"])
        # Deleted/recycled rows still classify files left on disk as quiz data.
        await db_exec("UPDATE resources SET status = 'deleted' WHERE id = ?", (rid,))
    else:
        raw_path = f"courses/{cid}/{quote(filename, safe='')}"

    if scope == "standalone":
        raw_path = quote(filename, safe="")
    raw_responses = []
    for headers in ({}, _auth(student_token)):
        for route in (f"/files/{raw_path}", f"/api/stream/{raw_path}"):
            response = await client.get(route, headers=headers)
            raw_responses.append((route, response.status_code))
    assert all(status == 404 for _, status in raw_responses), raw_responses

    for public_name, content in (("public-media.txt", b"public"),
                                 ("public-config.json", b"{}")):
        with open(os.path.join(UPLOAD_DIR, public_name), "wb") as f:
            f.write(content)
        for route in (f"/files/{public_name}", f"/api/stream/{public_name}"):
            response = await client.get(route)
            assert response.status_code == 200, f"{route}: {response.status_code}"
            assert response.content == content


# ── Best-score upserts bounded by server-graded attempts ────────────

@pytest.mark.asyncio
async def test_course_best_score_bounded_by_graded_attempt(client):
    """Best score requires an owned attempt and never exceeds its grade."""
    sid, token = await _make_student("stu_g1")
    _, token2 = await _make_student("stu_g2")
    cid = await _seed_course()
    rid = await _seed_course_quiz(cid)
    await client.post(f"/api/courses/{cid}/enroll", headers=_auth(token))

    # Server grades this attempt at 0.5 (one of two correct).
    payload = _attempt_payload("att-bs1", _answers_json(("q1", "2"), ("q2", "5")))
    sub = await client.post(f"/api/courses/{cid}/quiz/{rid}/submit",
                            headers=_auth(token), json=payload)
    assert sub.json()["score"] == 0.5

    base = f"/student/quiz-best-score/{cid}/{rid}"

    # Unknown attempt -> 404, no row written.
    missing = await client.post(base, headers=_auth(token),
                                json={"score": 1.0, "attempt_id": "att-ghost"})
    assert missing.status_code == 404

    # Another student's attempt -> 403.
    stolen = await client.post(base, headers=_auth(token2),
                               json={"score": 1.0, "attempt_id": "att-bs1"})
    assert stolen.status_code == 403

    # Same student, different quiz's attempt -> 403.
    cid2 = await _seed_course()
    rid2 = await _seed_course_quiz(cid2)
    await client.post(f"/api/courses/{cid2}/enroll", headers=_auth(token))
    p2 = _attempt_payload("att-bs2", _answers_json(("q1", "2"), ("q2", "4")))
    await client.post(f"/api/courses/{cid2}/quiz/{rid2}/submit",
                      headers=_auth(token), json=p2)
    mismatch = await client.post(base, headers=_auth(token),
                                 json={"score": 1.0, "attempt_id": "att-bs2"})
    assert mismatch.status_code == 403

    # Out-of-range score -> 422 (Pydantic bounds).
    bogus = await client.post(base, headers=_auth(token),
                              json={"score": 1.5, "attempt_id": "att-bs1"})
    assert bogus.status_code == 422

    # A score above the graded 0.5 is clamped to 0.5.
    ok = await client.post(base, headers=_auth(token),
                           json={"score": 1.0, "attempt_id": "att-bs1"})
    assert ok.status_code == 200
    row = await db_fetch_one(
        "SELECT best_score FROM quiz_best_scores WHERE scholar_id = ? AND course_id = ? AND resource_id = ?",
        (sid, cid, rid))
    assert row["best_score"] == 0.5, "recorded best score must not exceed the graded attempt"


@pytest.mark.asyncio
async def test_standalone_best_score_bounded_by_graded_attempt(client):
    """Standalone variant: 422 on bad payloads, ownership and clamping enforced."""
    sid, token = await _make_student("stu_h1")
    rid = await _seed_standalone_quiz()

    payload = _attempt_payload("att-sbs", _answers_json(("q1", "2"), ("q2", "5")))
    sub = await client.post(f"/api/quiz-resource/{rid}/submit",
                            headers=_auth(token), json=payload)
    assert sub.json()["score"] == 0.5

    base = f"/api/quiz-resource/{rid}/best-score"

    # Non-numeric score must 422, not 500.
    bad_type = await client.post(base, headers=_auth(token),
                                 json={"score": "high", "attempt_id": "att-sbs"})
    assert bad_type.status_code == 422

    missing = await client.post(base, headers=_auth(token),
                                json={"score": 0.4, "attempt_id": "att-ghost"})
    assert missing.status_code == 404

    ok = await client.post(base, headers=_auth(token),
                           json={"score": 1.0, "attempt_id": "att-sbs"})
    assert ok.status_code == 200
    row = await db_fetch_one(
        "SELECT best_score FROM quiz_best_scores WHERE scholar_id = ? AND course_id = '' AND resource_id = ?",
        (sid, rid))
    assert row["best_score"] == 0.5, "recorded best score must not exceed the graded attempt"

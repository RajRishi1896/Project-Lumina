"""Focused workflows across real loopback HTTP, SQLite, and uploaded files."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import hashlib
import ssl
import sqlite3
import subprocess
import sys

import httpx

from tests.live_hub import ADMIN_PASSWORD, ADMIN_USERNAME, LiveHub, start_hub


def _register(hub: LiveHub, username: str) -> dict:
    with httpx.Client(base_url=hub.url, timeout=10, trust_env=False) as client:
        response = client.post(
            "/register",
            json={"username": username, "password": "TestPass123", "grade": "9"},
        )
    assert response.is_success, f"{response.status_code}: {response.text}"
    return response.json()


def _admin_token(hub: LiveHub) -> str:
    with httpx.Client(base_url=hub.url, timeout=10, trust_env=False) as client:
        response = client.post(
            "/token",
            data={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD},
        )
    assert response.is_success, f"{response.status_code}: {response.text}"
    return response.json()["access_token"]


def _successful(response: httpx.Response) -> dict:
    assert response.is_success, f"{response.status_code}: {response.text}"
    return response.json()


def test_tls_launcher_login_and_plaintext_probe_flow() -> None:
    with start_hub(tls=True) as hub:
        assert hub.ca_path is not None
        assert hub.probe_url is not None
        with httpx.Client(
            base_url=hub.url,
            verify=ssl.create_default_context(cafile=str(hub.ca_path)),
            timeout=10,
            trust_env=False,
        ) as secure:
            login = secure.post(
                "/token",
                data={"username": ADMIN_USERNAME, "password": ADMIN_PASSWORD},
            )
            assert login.status_code == 200, login.text
            cookie = login.headers.get("set-cookie", "").lower()
            assert "lumina_session=" in cookie
            assert "; secure" in cookie
            whoami = secure.get("/whoami")
            assert whoami.status_code == 200
            assert whoami.json()["role"] == "admin"

        with httpx.Client(
            base_url=hub.probe_url,
            timeout=10,
            trust_env=False,
            follow_redirects=False,
        ) as plain:
            for path, status, body in (
                ("/generate_204", 204, b""),
                ("/connecttest.txt", 200, b"Microsoft Connect Test"),
                ("/ncsi.txt", 200, b"Microsoft NCSI"),
                (
                    "/hotspot-detect.html",
                    200,
                    b"<HTML><HEAD><TITLE>Success</TITLE></HEAD><BODY>Success</BODY></HTML>",
                ),
            ):
                response = plain.get(path)
                assert response.status_code == status, path
                assert response.content == body, path

            ca = plain.get("/tls/hub-ca.crt")
            assert ca.status_code == 200
            downloaded_ca = ssl.create_default_context(cadata=ca.text)
            with httpx.Client(
                base_url=hub.url,
                verify=downloaded_ca,
                timeout=10,
                trust_env=False,
            ) as pinned:
                assert pinned.get("/ping").status_code == 200

            redirect = plain.get("/whoami?source=plain-http-probe&next=%2Fapi")
            assert redirect.status_code == 302
            assert redirect.headers["location"] == (
                hub.url + "/whoami?source=plain-http-probe&next=%2Fapi"
            )

        ca_before = hashlib.sha256(hub.ca_path.read_bytes()).digest()
        renewal = subprocess.run(
            [sys.executable, "-c", """
import importlib.util
import pathlib
import sys
spec = importlib.util.spec_from_file_location('hub_cert', 'scripts/make_hub_cert.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
module._local_addresses = lambda: ['192.0.2.10']
sys.argv = ['make_hub_cert.py']
module.main()
certificate = pathlib.Path('data/tls/hub.crt').read_bytes()
module.main()
assert pathlib.Path('data/tls/hub.crt').read_bytes() == certificate
print(module._run(module._openssl(), 'x509', '-in', 'data/tls/hub.crt', '-noout', '-ext', 'subjectAltName'))
"""],
            cwd=hub.root, capture_output=True, text=True, timeout=60,
        )
        assert renewal.returncode == 0, renewal.stderr
        assert "IP Address:192.0.2.10" in renewal.stdout
        assert hashlib.sha256(hub.ca_path.read_bytes()).digest() == ca_before


def _make_quiz_course(
    hub: LiveHub, admin_token: str, *, publish: bool = True
) -> tuple[str, str]:
    auth = {"Authorization": f"Bearer {admin_token}"}
    with httpx.Client(base_url=hub.url, timeout=10, trust_env=False) as teacher:
        course = _successful(teacher.post("/api/teacher/courses", headers=auth, json={
            "title": "HTTP quiz course", "subject": "General", "grade": 9,
        }))
        quiz = _successful(teacher.post(
            f"/api/teacher/courses/{course['id']}/quiz",
            headers=auth,
            json={
                "title": "HTTP quiz",
                "pass_threshold": 75,
                "questions": [
                    {"id": "q1", "type": "mcq", "question": "2+2?",
                     "options": ["4", "5"], "correct_answer": 0},
                    {"id": "q2", "type": "mcq", "question": "3+3?",
                     "options": ["6", "7"], "correct_answer": 0},
                ],
            },
        ))
        if publish:
            _successful(teacher.post(
                f"/api/teacher/courses/{course['id']}/publish", headers=auth,
            ))
    return course["id"], quiz["id"]


def _enroll(hub: LiveHub, course_id: str, token: str) -> None:
    with httpx.Client(base_url=hub.url, timeout=10, trust_env=False) as client:
        _successful(client.post(
            f"/api/courses/{course_id}/enroll",
            headers={"Authorization": f"Bearer {token}"},
        ))


def _attempt_payload(attempt_id: str, answer1: str, answer2: str) -> dict:
    return {
        "attempt_id": attempt_id,
        "attempt_number": 1,
        "score": 1,
        "passed": 1,
        "answers_json": json.dumps({"answers": {
            "0": {"question_id": "q1", "answer": answer1},
            "1": {"question_id": "q2", "answer": answer2},
        }}),
    }


def test_course_delivery_progress_and_server_graded_score(live_hub: LiveHub) -> None:
    student = _register(live_hub, "http-course-student")
    admin = _admin_token(live_hub)
    course_id, quiz_id = _make_quiz_course(live_hub, admin, publish=False)
    content = b"course resource over real HTTP"
    admin_auth = {"Authorization": f"Bearer {admin}"}
    student_auth = {"Authorization": f"Bearer {student['token']}"}

    with httpx.Client(base_url=live_hub.url, timeout=10, trust_env=False) as teacher:
        uploaded = _successful(teacher.post(
            f"/api/teacher/courses/{course_id}/upload-resource",
            headers=admin_auth,
            params={"resource_type": "textbook", "title": "Lesson"},
            files={"file": ("lesson.txt", content, "text/plain")},
        ))
        _successful(teacher.post(
            f"/api/teacher/courses/{course_id}/publish",
            headers=admin_auth,
        ))

    with httpx.Client(base_url=live_hub.url, timeout=10, trust_env=False) as client:
        _successful(client.post(f"/api/courses/{course_id}/enroll", headers=student_auth))
        file_path = f"/files/courses/{course_id}/resources/{uploaded['filename']}"
        complete = client.get(file_path)
        assert complete.status_code == 200
        assert complete.content == content
        partial = client.get(file_path, headers={"Range": "bytes=0-6"})
        assert partial.status_code == 206
        assert partial.content == content[:7]

        served = _successful(client.get(
            f"/api/courses/{course_id}/quiz/{quiz_id}", headers=student_auth,
        ))["quiz"]
        assert "correct_answer" not in served["questions"][0]
        assert served["_answer_key"]["q1"]["correct_answer"] == 0

        progress = _successful(client.put(
            f"/api/courses/{course_id}/progress",
            headers=student_auth,
            json={"current_position": 1, "completed_count": 1},
        ))
        assert progress["completed_count"] == 1
        assert progress["total_resources"] == 2

        graded = _successful(client.post(
            f"/api/courses/{course_id}/quiz/{quiz_id}/submit",
            headers=student_auth,
            json=_attempt_payload("http-grade-attempt", "4", "7"),
        ))
        assert graded["score"] == 0.5
        assert graded["passed"] == 0
        _successful(client.post(
            f"/student/quiz-best-score/{course_id}/{quiz_id}",
            headers=student_auth,
            json={"attempt_id": "http-grade-attempt", "score": 1},
        ))
        best = _successful(client.get(
            f"/student/quiz-best-score/{course_id}/{quiz_id}", headers=student_auth,
        ))
        assert best["best_score"] == 0.5

    with closing(sqlite3.connect(live_hub.database)) as database:
        assert database.execute(
            "SELECT completed_count, total_resources FROM course_progress WHERE course_id = ?",
            (course_id,),
        ).fetchone() == (1, 2)


def test_concurrent_quiz_replay_and_flashcard_review(live_hub: LiveHub) -> None:
    owner = _register(live_hub, "http-replay-owner")
    other = _register(live_hub, "http-replay-other")
    admin = _admin_token(live_hub)
    course_id, quiz_id = _make_quiz_course(live_hub, admin)
    _enroll(live_hub, course_id, owner["token"])
    _enroll(live_hub, course_id, other["token"])

    def submit_attempt(
        token: str, attempt_id: str, answer: str
    ) -> httpx.Response:
        with httpx.Client(base_url=live_hub.url, timeout=10, trust_env=False) as client:
            return client.post(
                f"/api/courses/{course_id}/quiz/{quiz_id}/submit",
                headers={"Authorization": f"Bearer {token}"},
                json=_attempt_payload(attempt_id, answer, "6"),
            )

    with ThreadPoolExecutor(max_workers=2) as workers:
        attempt_responses = list(workers.map(
            lambda answer: submit_attempt(owner["token"], "same-http-attempt", answer),
            ("4", "5"),
        ))
    assert [response.status_code for response in attempt_responses] == [200, 200]
    attempts = [response.json() for response in attempt_responses]
    assert attempts[0]["answers_json"] == attempts[1]["answers_json"]
    assert attempts[0]["score"] == attempts[1]["score"]
    saved_answers = json.loads(attempts[0]["answers_json"])["answers"]
    correct_count = sum(
        saved_answers[index]["answer"] == correct
        for index, correct in (("0", "4"), ("1", "6"))
    )
    assert attempts[0]["score"] == correct_count / 2
    expected_correctness = [
        saved_answers["0"]["answer"] == "4",
        saved_answers["1"]["answer"] == "6",
    ]
    detailed_attempts = [attempt for attempt in attempts if attempt.get("results") is not None]
    assert detailed_attempts, "the request that inserted the attempt must include grading details"
    for attempt in detailed_attempts:
        assert [result["correct"] for result in attempt["results"]] == expected_correctness
    with closing(sqlite3.connect(live_hub.database)) as database:
        persisted_owner_attempt = database.execute(
            "SELECT student_id, answers_json, score FROM quiz_attempts WHERE id = ?",
            ("same-http-attempt",),
        ).fetchone()
    assert persisted_owner_attempt == (
        owner["id"], attempts[0]["answers_json"], attempts[0]["score"],
    )

    cross_owner_requests = (
        (owner["token"], "5"),
        (other["token"], "4"),
    )
    with ThreadPoolExecutor(max_workers=2) as workers:
        cross_owner_responses = list(workers.map(
            lambda request: submit_attempt(
                request[0], "cross-owner-http-attempt", request[1],
            ),
            cross_owner_requests,
        ))
    assert sorted(response.status_code for response in cross_owner_responses) == [200, 404]
    winning_index = next(
        index for index, response in enumerate(cross_owner_responses)
        if response.status_code == 200
    )
    loser = cross_owner_responses[1 - winning_index]
    assert "score" not in loser.json()
    with closing(sqlite3.connect(live_hub.database)) as database:
        persisted = database.execute(
            "SELECT student_id FROM quiz_attempts WHERE id = ?",
            ("cross-owner-http-attempt",),
        ).fetchone()
    winning_student = owner if winning_index == 0 else other
    assert persisted == (winning_student["id"],)

    payload = {
        "client_submission_id": "stable-http-submission",
        "deck_id": "local-deck",
        "title": "HTTP deck",
        "cards": [{"front": "2+2?", "back": "4"}],
    }

    def submit_flashcards(token: str) -> httpx.Response:
        with httpx.Client(base_url=live_hub.url, timeout=10, trust_env=False) as client:
            return client.post(
                "/api/flashcards/submit",
                headers={"Authorization": f"Bearer {token}"},
                json=payload,
            )

    with ThreadPoolExecutor(max_workers=2) as workers:
        submission_responses = list(workers.map(
            submit_flashcards, (owner["token"], owner["token"]),
        ))
    assert [response.status_code for response in submission_responses] == [200, 200]
    submission_id = submission_responses[0].json()["id"]
    assert submission_responses[1].json()["id"] == submission_id
    assert submit_flashcards(other["token"]).status_code == 409

    def approve() -> httpx.Response:
        with httpx.Client(base_url=live_hub.url, timeout=10, trust_env=False) as teacher:
            return teacher.post(
                f"/api/teacher/flashcards/submissions/{submission_id}/approve",
                headers={"Authorization": f"Bearer {admin}"},
                json={},
            )

    with ThreadPoolExecutor(max_workers=2) as workers:
        review_responses = list(workers.map(lambda _: approve(), range(2)))
    assert sorted(response.status_code for response in review_responses) == [200, 409]
    approved = next(response.json() for response in review_responses if response.status_code == 200)
    assert submit_flashcards(owner["token"]).json() == {
        "id": submission_id,
        "status": "approved",
        "deck_id": "local-deck",
    }

    with httpx.Client(base_url=live_hub.url, timeout=10, trust_env=False) as client:
        headers = {"Authorization": f"Bearer {owner['token']}"}
        polled = _successful(client.get("/api/flashcards/my-submissions", headers=headers))
        assert polled[0]["client_submission_id"] == payload["client_submission_id"]
        decks = _successful(client.get("/api/flashcards/decks", headers=headers))
        assert any(item["id"] == approved["deck_id"] and len(item["cards"]) == 1 for item in decks)

    with closing(sqlite3.connect(live_hub.database)) as database:
        assert database.execute(
            "SELECT COUNT(*) FROM flashcard_submissions WHERE client_submission_id = ?",
            (payload["client_submission_id"],),
        ).fetchone() == (1,)


def test_refresh_replay_and_logout_invalidate_session(live_hub: LiveHub) -> None:
    student = _register(live_hub, "http-auth-student")

    with httpx.Client(base_url=live_hub.url, timeout=10, trust_env=False) as client:
        refreshed = _successful(client.post(
            "/student/refresh-token", json={"refresh_token": student["refresh_token"]},
        ))
        assert client.post(
            "/student/refresh-token", json={"refresh_token": student["refresh_token"]},
        ).status_code == 401

        auth = {"Authorization": f"Bearer {refreshed['token']}"}
        logout = client.post("/logout", headers=auth)
        assert logout.status_code == 303
        assert "lumina_session=" in logout.headers["set-cookie"]
        assert client.get("/whoami", headers=auth).status_code == 401
        assert client.post(
            "/student/refresh-token", json={"refresh_token": refreshed["refresh_token"]},
        ).status_code == 401

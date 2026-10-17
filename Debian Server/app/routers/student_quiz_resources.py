"""Standalone quiz definitions, submissions, and scores for students."""
import os
import json
import asyncio
from fastapi import APIRouter, Depends, HTTPException
from app.dependencies import verify_student, verify_user
from app.async_db import db_exec, db_fetch_one
from app.database import UPLOAD_DIR
from app.models import QuizBestScoreUpdate
from app.quiz_grading import grade_quiz_detailed, load_quiz_file
from app.quiz_attempts import record_quiz_attempt
from app.quiz_versions import (
    QuizVersionUnavailable,
    quiz_definition_version,
    resolve_quiz_definition,
)
from app.quiz_payloads import strip_answer_keys

router = APIRouter()


@router.get("/api/quiz-resource/{resource_id}",
            summary="Get standalone quiz JSON", tags=["Quizzes"],
            description="Returns approved quiz questions and a separate _answer_key for offline grading. Recycled quizzes return 404. Legacy flat-format quizzes are wrapped; the server independently grades synchronized submissions.",
            response_model=dict,
            responses={200: {"description": "Quiz JSON"}, 404: {"description": "Quiz resource not found"}})
async def get_quiz_resource(resource_id: str, user: str = Depends(verify_user)):
    """Get the quiz definition JSON for a standalone resource.

    Gated with ``verify_user`` (not teacher-only): the Flutter student app
    fetches standalone quizzes through this exact route
    (``quiz_player_page.dart``). A separate ``_answer_key`` enables offline
    grading; the server independently grades synchronized submissions.
    Uses the resource's stored filename (``.quiz`` for new quizzes,
    ``.json`` for legacy quizzes).  Legacy flat format (no ``"quiz"``
    wrapper) is automatically wrapped for consistent client parsing.
    """
    resource = await db_fetch_one(
        "SELECT filename FROM resources WHERE id = ? AND resource_type = 'quiz' AND status = 'approved'",
        (resource_id,),
    )
    if not resource:
        raise HTTPException(status_code=404, detail="Quiz resource not found.")

    quiz_path = os.path.join(UPLOAD_DIR, resource["filename"])

    def _read():
        """Read the quiz JSON file in a worker thread, returning None when missing."""
        if not os.path.exists(quiz_path):
            return None
        with open(quiz_path, "r", encoding="utf-8") as f:
            return json.load(f)

    quiz_data = await asyncio.to_thread(_read)
    if quiz_data is None:
        raise HTTPException(status_code=404, detail="Quiz file not found.")

    # Normalize legacy flat format (no "quiz" wrapper) to match new format
    if "quiz" not in quiz_data:
        quiz_data = {"quiz": quiz_data}

    quiz_inner = quiz_data.get("quiz", quiz_data)
    if "quiz_version" not in quiz_inner:
        quiz_inner["quiz_version"] = 1

    # Normalize questions: web frontend sends {text} instead of {question}, no {id}
    for i, q in enumerate(quiz_inner.get("questions", [])):
        if "id" not in q or not q["id"]:
            q["id"] = f"q-{i}"
        if "question" not in q and "text" in q:
            q["question"] = q.pop("text")
        if "image" not in q and "image_data" in q:
            q["image"] = q.pop("image_data")

    # The _answer_key is sent with the quiz for offline grading. The Flutter
    # UI never displays answers before the student submits.
    quiz_inner["_answer_key"] = {
        q.get("id", f"q-{i}"): {
            k: v for k, v in q.items()
            if k in ("correct_answer", "correct_answers")
        }
        for i, q in enumerate(quiz_inner.get("questions", []))
    }
    quiz_inner["questions"] = strip_answer_keys(quiz_inner.get("questions", []))

    return quiz_data


def _standalone_attempt_response(row, quiz=None):
    """Return stored attempt data and compatible grading details on replay."""
    response = dict(row)
    if quiz is None:
        return response

    quiz_inner = quiz.get("quiz", quiz)
    # A changed quiz definition can no longer explain the stored score. Keep
    # the persisted attempt contract without attaching contradictory details.
    stored_version = row["quiz_version"] or 1
    current_version = quiz_inner.get("quiz_version", 1)
    if stored_version != current_version:
        return response

    _, _, _, stored_results = grade_quiz_detailed(quiz, row["answers_json"] or "")
    response["results"] = stored_results
    response["_answer_key"] = {
        q.get("id", f"q-{i}"): {
            k: v for k, v in q.items()
            if k in ("correct_answer", "correct_answers")
        }
        for i, q in enumerate(quiz_inner.get("questions", []))
    }
    return response


@router.post("/api/quiz-resource/{resource_id}/submit",
             summary="Submit a standalone quiz attempt", tags=["Quizzes"],
             description="Submits a quiz attempt, re-graded against the submitted quiz version; the client's score is never trusted.",
             response_model=dict,
             responses={200: {"description": "Graded attempt"}, 404: {"description": "Quiz resource not found"},
                        409: {"description": "Attempt limit reached or quiz version unavailable"}})
async def submit_quiz_attempt(resource_id: str, data: dict, student_id: str = Depends(verify_student)):
    """Submit a quiz attempt for a standalone resource.
    Stores in quiz_attempts table.
    """
    attempt_id = data.get("attempt_id", "")
    existing = await db_fetch_one("SELECT * FROM quiz_attempts WHERE id = ?", (attempt_id,))
    if existing:
        if (existing["student_id"] != student_id
                or existing["resource_id"] != resource_id
                or existing["course_id"] != ""):
            # 404 avoids leaking another student's attempt or a course-bound
            # attempt through the standalone endpoint.
            raise HTTPException(status_code=404, detail="Attempt not found.")  # i18n: user-facing error message

        # Idempotency survives resource deletion. Add grading details only
        # when the original quiz file is still available and same-version.
        resource = await db_fetch_one("SELECT filename FROM resources WHERE id = ?", (resource_id,))
        if not resource:
            return dict(existing)
        quiz_path = os.path.join(UPLOAD_DIR, resource["filename"] or "")
        current_quiz = await asyncio.to_thread(load_quiz_file, quiz_path)
        if current_quiz is None:
            return dict(existing)
        try:
            quiz = await resolve_quiz_definition(
                "", resource_id, current_quiz, existing["quiz_version"] or 1,
            )
        except QuizVersionUnavailable:
            return dict(existing)
        return _standalone_attempt_response(existing, quiz)

    resource = await db_fetch_one("SELECT id, title, filename, resource_type, status FROM resources WHERE id = ?", (resource_id,))
    if not resource or resource["resource_type"] != "quiz" or resource["status"] != "approved":
        raise HTTPException(status_code=404, detail="Resource not found.")  # i18n: user-facing error message

    # Re-grade server-side: the client's score/passed are never trusted
    quiz_path = os.path.join(UPLOAD_DIR, resource["filename"] or "")
    quiz = await asyncio.to_thread(load_quiz_file, quiz_path)
    if quiz is None:
        raise HTTPException(status_code=404, detail="Quiz not found.")  # i18n: user-facing error message
    try:
        submitted_version = data.get("quiz_version") if "quiz_version" in data else None
        grading_quiz = await resolve_quiz_definition(
            "", resource_id, quiz, submitted_version,
        )
    except QuizVersionUnavailable:
        raise HTTPException(status_code=409, detail="Quiz version unavailable; refresh the quiz.")
    score, passed, threshold, _ = grade_quiz_detailed(grading_quiz, data.get("answers_json", ""))

    try:
        status, row = await record_quiz_attempt(
            attempt_id=attempt_id,
            student_id=student_id,
            course_id="",
            resource_id=resource_id,
            attempt_number=data.get("attempt_number", 1),
            score=score,
            passed=passed,
            answers_json=data.get("answers_json", ""),
            started_at=data.get("started_at", ""),
            submitted_at=data.get("submitted_at", ""),
            time_taken_seconds=data.get("time_taken_seconds", 0),
            quiz_version=quiz_definition_version(grading_quiz),
            threshold=threshold,
            max_attempts=quiz.get("max_attempts", 0),
        )
    except ValueError:
        raise HTTPException(status_code=500, detail="Quiz attempt limit is invalid.")
    if status == "limit":
        raise HTTPException(status_code=409, detail="Maximum quiz attempts reached.")
    if status == "not_found":
        raise HTTPException(status_code=404, detail="Attempt not found.")
    if (row is None or row["student_id"] != student_id
            or row["resource_id"] != resource_id or row["course_id"] != ""):
        # 404 avoids leaking whether another student owns the attempt id and
        # prevents replaying an id against a different quiz resource.
        raise HTTPException(status_code=404, detail="Attempt not found.")  # i18n: user-facing error message
    return _standalone_attempt_response(row, grading_quiz)


@router.get("/api/quiz-resource/{resource_id}/best-score",
            summary="Get best score for a standalone quiz", tags=["Quizzes"],
            description="Returns the student's best score, best attempt id, and attempt count for a standalone quiz.",
            response_model=dict,
            responses={200: {"description": "Best score data"}})
async def get_quiz_resource_best_score(resource_id: str, student_id: str = Depends(verify_student)):
    """Get the student's best score and attempt count for a standalone quiz."""
    best = await db_fetch_one(
        "SELECT best_score, best_attempt_id FROM quiz_best_scores WHERE scholar_id = ? AND course_id = '' AND resource_id = ?",
        (student_id, resource_id))
    count_row = await db_fetch_one(
        "SELECT COUNT(*) FROM quiz_attempts WHERE student_id = ? AND course_id = '' AND resource_id = ?",
        (student_id, resource_id))
    return {
        "best_score": best["best_score"] if best else 0.0,
        "best_attempt_id": best["best_attempt_id"] if best else "",
        "attempts_count": count_row[0] if count_row else 0,
    }


@router.post("/api/quiz-resource/{resource_id}/best-score",
             summary="Update best score for a standalone quiz", tags=["Quizzes"],
             description="Updates the student's best score, but only if the new score is higher. "
                         "The referenced attempt must exist, belong to this student, and match this "
                         "quiz; the accepted score never exceeds the server-graded attempt score.",
             response_model=dict,
             responses={200: {"description": "Best score updated"},
                        403: {"description": "Attempt belongs to another student or quiz"},
                        404: {"description": "Attempt not found"},
                        422: {"description": "Invalid payload (score must be a number in 0.0-1.0)"}})
async def update_quiz_resource_best_score(resource_id: str, data: QuizBestScoreUpdate, student_id: str = Depends(verify_student)):
    """Update the student's best score if the new score is higher.

    The client-reported score is never trusted outright: it is clamped to
    the server-graded score of the referenced attempt, which must exist,
    belong to this student, and match this standalone quiz (course_id '').

    Raises:
        HTTPException 404: If no attempt with this attempt_id exists.
        HTTPException 403: If the attempt belongs to another student or a
            different course/quiz than this endpoint is scoring.
    """
    attempt = await db_fetch_one(
        "SELECT student_id, course_id, resource_id, score FROM quiz_attempts WHERE id = ?",
        (data.attempt_id,))
    if attempt is None:
        raise HTTPException(status_code=404, detail="Attempt not found.")  # i18n: user-facing error message
    if (attempt["student_id"] != student_id or attempt["course_id"] != ""
            or attempt["resource_id"] != resource_id):
        raise HTTPException(status_code=403, detail="Attempt does not belong to this student.")  # i18n: user-facing error message

    new_score = min(data.score, attempt["score"] if attempt["score"] is not None else 0.0)
    await db_exec(
        """INSERT INTO quiz_best_scores (scholar_id, course_id, resource_id, best_score, best_attempt_id, updated_at)
           VALUES (?, '', ?, ?, ?, datetime('now'))
           ON CONFLICT(scholar_id, course_id, resource_id) DO UPDATE SET
             best_score = excluded.best_score,
             best_attempt_id = excluded.best_attempt_id,
             updated_at = datetime('now')
           WHERE excluded.best_score > COALESCE(quiz_best_scores.best_score, 0.0)""",
        (student_id, resource_id, new_score, data.attempt_id))
    return {"status": "ok"}

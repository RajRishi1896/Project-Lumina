"""Student course quiz delivery and submission routes."""
import asyncio
import json
import os

from fastapi import APIRouter, Depends, HTTPException

from app.async_db import db_fetch_one
from app.dependencies import verify_student
from app.models import QuizAttemptResponse, QuizAttemptSubmit
from app.quiz_attempts import record_quiz_attempt
from app.quiz_grading import grade_quiz_detailed, load_quiz_file
from app.quiz_payloads import strip_answer_keys
from app.quiz_versions import (
    QuizVersionUnavailable,
    quiz_definition_version,
    resolve_quiz_definition,
)
from app.routers.teacher_courses import COURSES_DIR

router = APIRouter()


@router.get("/api/courses/{course_id}/quiz/{resource_id}", response_model=dict,
            summary="Get quiz JSON",
            description="Returns quiz questions and a separate _answer_key for offline grading. Requires enrollment in a published course; synchronized submissions are independently graded by the server.",
            tags=["Courses"],
            responses={401: {"description": "Unauthorized"}, 403: {"description": "Not enrolled"}, 404: {"description": "Course unpublished or quiz not found"}})
async def get_quiz(course_id: str, resource_id: str, student_id: str = Depends(verify_student)):
    """Return a course quiz with display questions and offline answer keys."""
    enrolled = await db_fetch_one(
        "SELECT 1 FROM course_progress WHERE student_id = ? AND course_id = ?",
        (student_id, course_id),
    )
    if not enrolled:
        raise HTTPException(status_code=403, detail="Enrollment required to access quizzes.")  # i18n: user-facing error message

    course = await db_fetch_one(
        "SELECT id FROM courses WHERE id = ? AND published = 1", (course_id,),
    )
    if not course:
        raise HTTPException(status_code=404, detail="Course not found or not published.")

    quiz_path = os.path.join(COURSES_DIR, course_id, f"quiz_{resource_id}.json")

    def _read_quiz():
        """Read the quiz JSON file in a worker thread, or return None."""
        if not os.path.exists(quiz_path):
            return None
        with open(quiz_path, "r", encoding="utf-8") as f:
            return json.load(f)

    quiz_data = await asyncio.to_thread(_read_quiz)
    if quiz_data is None:
        raise HTTPException(status_code=404, detail="Quiz not found.")  # i18n: user-facing error message

    quiz_inner = quiz_data.get("quiz", quiz_data)
    if "quiz_version" not in quiz_inner:
        quiz_inner["quiz_version"] = 1

    for i, question in enumerate(quiz_inner.get("questions", [])):
        if "id" not in question or not question["id"]:
            question["id"] = f"q-{i}"
        if "question" not in question and "text" in question:
            question["question"] = question.pop("text")
        if "image" not in question and "image_data" in question:
            question["image"] = question.pop("image_data")

    # Offline grading needs a downloadable key, separate from displayed text.
    quiz_inner["_answer_key"] = {
        question.get("id", f"q-{i}"): {
            key: value for key, value in question.items()
            if key in ("correct_answer", "correct_answers")
        }
        for i, question in enumerate(quiz_inner.get("questions", []))
    }
    quiz_inner["questions"] = strip_answer_keys(quiz_inner.get("questions", []))
    return quiz_data


@router.post("/api/courses/{course_id}/quiz/{resource_id}/submit", response_model=QuizAttemptResponse,
             summary="Submit a quiz attempt",
             description="Submits a server-graded attempt for the reported quiz version. Replaying an existing attempt_id returns its record without using another attempt; attempt and version limits are enforced.",
             tags=["Courses"],
             responses={403: {"description": "Not enrolled"}, 404: {"description": "Course or quiz not found"},
                        409: {"description": "Attempt limit reached or quiz version unavailable"}})
async def submit_quiz_attempt(course_id: str, resource_id: str, data: QuizAttemptSubmit, student_id: str = Depends(verify_student)):
    """Submit an attempt, grading it against the reported quiz version."""
    existing = await db_fetch_one("SELECT * FROM quiz_attempts WHERE id = ?", (data.attempt_id,))
    if existing:
        if (existing["student_id"] != student_id
                or existing["course_id"] != course_id
                or existing["resource_id"] != resource_id):
            raise HTTPException(status_code=404, detail="Attempt not found.")  # i18n: user-facing error message
        return dict(existing)

    enrolled = await db_fetch_one(
        "SELECT 1 FROM course_progress WHERE student_id = ? AND course_id = ?",
        (student_id, course_id),
    )
    if not enrolled:
        raise HTTPException(status_code=403, detail="Enrollment required to submit quizzes.")  # i18n: user-facing error message

    course = await db_fetch_one(
        "SELECT id FROM courses WHERE id = ? AND published = 1", (course_id,),
    )
    if not course:
        raise HTTPException(status_code=404, detail="Course not found or not published.")  # i18n: user-facing error message

    quiz_path = os.path.join(COURSES_DIR, course_id, f"quiz_{resource_id}.json")
    quiz = await asyncio.to_thread(load_quiz_file, quiz_path)
    if quiz is None:
        raise HTTPException(status_code=404, detail="Quiz not found.")  # i18n: user-facing error message
    quiz_inner = quiz.get("quiz", quiz)
    if not isinstance(quiz_inner, dict):
        raise HTTPException(status_code=500, detail="Quiz attempt limit is invalid.")

    submitted_version = (
        data.quiz_version if "quiz_version" in data.model_fields_set else None
    )
    try:
        grading_quiz = await resolve_quiz_definition(
            course_id, resource_id, quiz_inner, submitted_version,
        )
    except QuizVersionUnavailable:
        raise HTTPException(status_code=409, detail="Quiz version unavailable; refresh the quiz.")

    score, passed, threshold, results = grade_quiz_detailed(
        grading_quiz, data.answers_json,
    )
    try:
        status, row = await record_quiz_attempt(
            attempt_id=data.attempt_id,
            student_id=student_id,
            course_id=course_id,
            resource_id=resource_id,
            attempt_number=data.attempt_number,
            score=score,
            passed=passed,
            answers_json=data.answers_json,
            started_at=data.started_at,
            submitted_at=data.submitted_at,
            time_taken_seconds=data.time_taken_seconds,
            quiz_version=quiz_definition_version(grading_quiz),
            threshold=threshold,
            max_attempts=quiz_inner.get("max_attempts", 0),
        )
    except ValueError:
        raise HTTPException(status_code=500, detail="Quiz attempt limit is invalid.")
    if status == "limit":
        raise HTTPException(status_code=409, detail="Maximum quiz attempts reached.")
    if status == "not_found":
        raise HTTPException(status_code=404, detail="Attempt not found.")
    if (row is None or row["student_id"] != student_id
            or row["course_id"] != course_id or row["resource_id"] != resource_id):
        raise HTTPException(status_code=404, detail="Attempt not found.")
    response = dict(row)
    if status == "existing" or (
            (row["quiz_version"] or 1) != quiz_definition_version(grading_quiz)):
        return response

    response["results"] = results
    response["_answer_key"] = {
        question.get("id", f"q-{i}"): {
            key: value for key, value in question.items()
            if key in ("correct_answer", "correct_answers")
        }
        for i, question in enumerate(grading_quiz.get("questions", []))
    }
    return response

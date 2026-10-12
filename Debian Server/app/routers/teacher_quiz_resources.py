"""Teacher authoring for standalone quiz resources."""
import os
import uuid
import json
import asyncio
from fastapi import APIRouter, Depends, HTTPException
from app.dependencies import verify_teacher, can_manage_resource
from app.async_db import db_exec, db_fetch_one
from app.database import UPLOAD_DIR
from app.quiz_grading import find_missing_answer_keys, describe_missing_answer_keys
from app.quiz_versions import save_quiz_edit
from app.routers.student_quiz_resources import router as student_router

router = APIRouter()


def _max_attempts(data):
    """Validate the standalone attempt limit at the trusted API boundary."""
    value = data.get("max_attempts", 0)
    if (not isinstance(value, int) or isinstance(value, bool)
            or not 0 <= value <= 50):
        raise HTTPException(status_code=400, detail="Maximum attempts must be an integer from 0 to 50.")
    return value


@router.post("/api/teacher/quiz-resource",
             summary="Create a standalone quiz resource", tags=["Teacher"],
             description="Creates a standalone quiz resource not bound to a course, saving quiz JSON to uploads and registering a resources row.",
             response_model=dict,
             responses={201: {"description": "Quiz resource created"}, 400: {"description": "Invalid data"}})
async def create_quiz_resource(data: dict, teacher_user: str = Depends(verify_teacher)):
    """Create a standalone quiz resource (not bound to a course).
    Validates quiz structure, saves JSON to uploads/{id}.quiz,
    creates a resources row with resource_type='quiz'.
    """
    questions = data.get("questions")
    if not isinstance(questions, list) or len(questions) == 0:
        raise HTTPException(status_code=400, detail="Quiz must have at least one question.")
    for i, q in enumerate(questions):
        if not all(k in q for k in ("id", "type", "question")):
            raise HTTPException(status_code=400, detail=f"Question at index {i} is missing one of: id, type, question.")

    # Ungradeable quizzes can never load in the app (it fails loudly on a
    # missing answer key): reject them at creation, naming the offenders.
    missing = find_missing_answer_keys(questions)
    if missing:
        raise HTTPException(status_code=400, detail=describe_missing_answer_keys(questions, missing))
    max_attempts = _max_attempts(data)

    resource_id = str(uuid.uuid4())
    title = data.get("title", "Quiz")
    filename = f"{resource_id}.quiz"

    quiz = {
        "title": title,
        "questions": questions,
        "time_limit_minutes": data.get("time_limit_minutes", 0),
        "pass_threshold": data.get("pass_threshold", 60),
        "max_attempts": max_attempts,
        "shuffle_mode": data.get("shuffle_mode", "none"),
        "quiz_version": 1,
    }

    def _save():
        """Write the quiz JSON to disk in a worker thread and return its size."""
        path = os.path.join(UPLOAD_DIR, filename)
        with open(path, "w") as f:
            json.dump({"quiz": quiz}, f, indent=2)
        return os.path.getsize(path)

    file_size = await asyncio.to_thread(_save)
    subject = data.get("subject", "General")
    grade = data.get("grade", "General")
    language = data.get("language", "en")

    topic_id = data.get("topic_id", "")
    await db_exec(
        """INSERT INTO resources (id, title, subject, grade, language, resource_type, filename, original_name, source, license, uploaded_by, uploaded_at, status, file_size, topic_id)
           VALUES (?, ?, ?, ?, ?, 'quiz', ?, ?, 'Teacher-Created', 'Internal Only', ?, datetime('now'), 'approved', ?, ?)""",
        (resource_id, title, subject, grade, language, filename, title + ".json", teacher_user, file_size, topic_id)
    )

    row = await db_fetch_one("SELECT * FROM resources WHERE id = ?", (resource_id,))
    from app.routers.resources import invalidate_catalog_cache
    invalidate_catalog_cache()
    return dict(row)


@router.put("/api/teacher/quiz-resource/{resource_id}",
            summary="Update a standalone quiz resource", tags=["Teacher"],
            description="Updates questions and metadata for an existing standalone quiz resource and increments its persisted quiz version.",
            response_model=dict,
            responses={200: {"description": "Quiz updated"}, 400: {"description": "Invalid data"}, 403: {"description": "Not the owner"}, 404: {"description": "Quiz resource not found"}})
async def update_quiz_resource(resource_id: str, data: dict, teacher_user: str = Depends(verify_teacher)):
    """Update quiz questions and metadata for an existing standalone quiz resource."""
    resource = await db_fetch_one("SELECT id, title, filename, uploaded_by FROM resources WHERE id = ? AND resource_type = 'quiz'", (resource_id,))
    if not resource:
        raise HTTPException(status_code=404, detail="Quiz resource not found.")
    if not await can_manage_resource(teacher_user, resource["uploaded_by"]):
        raise HTTPException(status_code=403, detail="You can only edit your own quizzes.")  # i18n: user-facing error message

    questions = data.get("questions")
    if not isinstance(questions, list) or len(questions) == 0:
        raise HTTPException(status_code=400, detail="Quiz must have at least one question.")
    for i, q in enumerate(questions):
        if not all(k in q for k in ("id", "type", "question")):
            raise HTTPException(status_code=400, detail=f"Question at index {i} is missing one of: id, type, question.")

    missing = find_missing_answer_keys(questions)
    if missing:
        raise HTTPException(status_code=400, detail=describe_missing_answer_keys(questions, missing))
    max_attempts = _max_attempts(data)

    title = data.get("title", "Quiz")
    quiz = {
        "title": title,
        "questions": questions,
        "time_limit_minutes": data.get("time_limit_minutes", 0),
        "pass_threshold": data.get("pass_threshold", 60),
        "max_attempts": max_attempts,
        "shuffle_mode": data.get("shuffle_mode", "none"),
    }

    path = os.path.join(UPLOAD_DIR, resource["filename"])
    _, file_size = await save_quiz_edit("", resource_id, path, quiz)
    await db_exec("UPDATE resources SET title = ?, file_size = ? WHERE id = ?", (title, file_size, resource_id))
    from app.routers.resources import invalidate_catalog_cache
    invalidate_catalog_cache()
    return {"status": "ok"}


router.include_router(student_router)

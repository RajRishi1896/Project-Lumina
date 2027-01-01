"""Student course catalog, detail, progress, and assets routes."""
import os
import json
import asyncio
from datetime import datetime, timezone
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query
from app.async_db import db_exec, db_fetch, db_fetch_one
from app.dependencies import verify_student
from app.models import ProgressSync
from app.routers.teacher_courses import COURSES_DIR
from app.routers.student_quizzes import router as student_quizzes_router
from app.routers.student_enrollments import router as student_enrollments_router

router = APIRouter()

@router.get("/api/courses/similar-courses", response_model=list[dict],
            summary="Get all similar course links",
            description="Returns all rows from the similar_courses table for client-side recommendation graph.",
            tags=["Courses"],
            responses={401: {"description": "Unauthorized"}})
async def get_similar_courses(student_id: str = Depends(verify_student)):
    """Return the full similar-courses graph.

    Returns:
        List of dicts with course_id and similar_course_id for all links.
    """
    rows = await db_fetch(
        "SELECT sc.course_id, sc.similar_course_id, sc.created_by, sc.created_at "
        "FROM similar_courses sc "
        "JOIN courses src ON src.id = sc.course_id AND src.published = 1 "
        "JOIN courses dst ON dst.id = sc.similar_course_id AND dst.published = 1"
    )
    return [
        {"course_id": r["course_id"], "similar_course_id": r["similar_course_id"],
         "created_by": r["created_by"], "created_at": r["created_at"]}
        for r in rows
    ]


@router.get("/api/courses", response_model=dict,
            summary="List published courses",
            description="Returns paginated course catalog with optional filters for subject, grade, language, and search.",
            tags=["Courses"],
            responses={401: {"description": "Unauthorized"}})
async def list_courses(  # noqa: PLR0913
    subject: Optional[str] = Query(None, description="Filter by subject"),
    grade: Optional[int] = Query(None, description="Filter by grade"),
    language: Optional[str] = Query(None, description="Filter by language (ISO 639-1)"),
    search: Optional[str] = Query(None, description="Search by title substring"),
    page: int = Query(1, ge=1, description="Page number"),
    per_page: int = Query(20, ge=1, le=100, description="Items per page"),
    student_id: str = Depends(verify_student),
):
    """List published courses with optional filters and pagination.

    Returns:
        Dict with items, total, page, and per_page.
    """
    conditions = ["published = 1"]
    params = []

    if subject:
        conditions.append("subject = ?")
        params.append(subject)
    if grade is not None:
        conditions.append("grade = ?")
        params.append(grade)
    if language:
        conditions.append("language = ?")
        params.append(language)
    if search:
        conditions.append("title LIKE ?")
        params.append(f"%{search}%")

    where_clause = " WHERE " + " AND ".join(conditions)
    offset = (page - 1) * per_page

    count_row = await db_fetch_one(f"SELECT COUNT(*) FROM courses{where_clause}", tuple(params))
    total = count_row[0] if count_row else 0

    rows = await db_fetch(
        f"SELECT id, title, description, subject, grade, language, cover_image, published, version, teacher_username, enrollment_count, created_at, updated_at FROM courses{where_clause} ORDER BY created_at DESC LIMIT ? OFFSET ?",
        tuple(params) + (per_page, offset)
    )

    items = []
    for r in rows:
        items.append({
            "id": r["id"],
            "title": r["title"],
            "description": r["description"] or "",
            "subject": r["subject"] or "",
            "grade": r["grade"] or 0,
            "language": r["language"] or "en",
            "cover_image": r["cover_image"] or "",
            "published": r["published"],
            "version": r["version"] if r["version"] is not None else 1,
            "teacher_username": r["teacher_username"] or "",
            "enrollment_count": r["enrollment_count"] or 0,
            "created_at": r["created_at"] or "",
            "updated_at": r["updated_at"] or "",
        })

    return {"items": items, "total": total, "page": page, "per_page": per_page}


@router.get("/api/courses/{course_id}", response_model=dict,
            summary="Get course detail with enrollment status",
            description="Returns full course metadata, resource list, similar courses, and whether the student is enrolled.",
            tags=["Courses"],
            responses={401: {"description": "Unauthorized"}, 404: {"description": "Course not found"}})
async def get_course_detail(course_id: str, student_id: str = Depends(verify_student)):
    """Get course detail including resources, topics, similar courses, and enrollment status.

    Args:
        course_id: UUID of the course.

    Returns:
        Course detail with version, topics (id/title/position/unlock_mode),
        resources (each with topic_id/updated_at, plus quiz_version on quiz
        rows), similar_courses, is_enrolled, and progress.
    Raises:
        HTTPException 404: If course not found.
    """
    row = await db_fetch_one("SELECT id, title, description, subject, grade, language, cover_image, published, version, teacher_username, enrollment_count, created_at, updated_at FROM courses WHERE id = ? AND published = 1", (course_id,))
    if not row:
        raise HTTPException(status_code=404, detail="Course not found.")  # i18n: user-facing error message

    resources = await db_fetch(
        "SELECT id, course_id, resource_type, title, original_name, filename, file_size, position, page_count, duration_seconds, topic_id, updated_at FROM course_resources WHERE course_id = ? ORDER BY position",
        (course_id,)
    )

    topics = await db_fetch(
        "SELECT id, title, position, unlock_mode FROM topics WHERE course_id = ? ORDER BY position",
        (course_id,)
    )

    similar = await db_fetch(
        "SELECT sc.similar_course_id, c.title, c.subject, c.grade FROM similar_courses sc "
        "JOIN courses c ON c.id = sc.similar_course_id AND c.published = 1 "
        "WHERE sc.course_id = ?",
        (course_id,)
    )

    progress_row = await db_fetch_one(
        "SELECT current_position, completed_count, total_resources, completed, last_synced, enrolled_at FROM course_progress WHERE student_id = ? AND course_id = ?",
        (student_id, course_id)
    )

    is_enrolled = progress_row is not None
    progress = None
    if progress_row:
        # total_resources is always the live resource count, not the stored cache.
        progress = {
            "current_position": progress_row["current_position"],
            "completed_count": progress_row["completed_count"],
            "total_resources": len(resources),
            "completed": progress_row["completed"],
            "last_synced": progress_row["last_synced"],
            "enrolled_at": progress_row["enrolled_at"],
        }

    quiz_ids = [r["id"] for r in resources if r["resource_type"] == "quiz"]

    def _quiz_versions():
        """Read every quiz JSON version in one worker-thread call (default 1)."""
        out = {}
        for rid in quiz_ids:
            try:
                with open(os.path.join(COURSES_DIR, course_id, f"quiz_{rid}.json"), "r", encoding="utf-8") as f:
                    quiz_data = json.load(f)
                out[rid] = quiz_data.get("quiz", quiz_data).get("quiz_version", 1)
            except (OSError, ValueError, AttributeError):
                out[rid] = 1
        return out

    versions = await asyncio.to_thread(_quiz_versions) if quiz_ids else {}

    resource_items = []
    for r in resources:
        item = {
            "id": r["id"],
            "course_id": r["course_id"],
            "resource_type": r["resource_type"],
            "title": r["title"] or "",
            "original_name": r["original_name"] or "",
            "filename": r["filename"] or "",
            "file_size": r["file_size"] or 0,
            "position": r["position"],
            "page_count": r["page_count"] or 0,
            "duration_seconds": r["duration_seconds"] or 0,
            "topic_id": r["topic_id"] or "",
            "updated_at": r["updated_at"] or "",
        }
        if r["resource_type"] == "quiz":
            item["quiz_version"] = versions.get(r["id"], 1)
        resource_items.append(item)

    return {
        "id": row["id"],
        "title": row["title"],
        "description": row["description"] or "",
        "subject": row["subject"] or "",
        "grade": row["grade"] or 0,
        "language": row["language"] or "en",
        "cover_image": row["cover_image"] or "",
        "published": row["published"],
        "version": row["version"] if row["version"] is not None else 1,
        "teacher_username": row["teacher_username"] or "",
        "enrollment_count": row["enrollment_count"] or 0,
        "created_at": row["created_at"] or "",
        "updated_at": row["updated_at"] or "",
        "topics": [
            {
                "id": t["id"],
                "title": t["title"] or "",
                "position": t["position"],
                "unlock_mode": t["unlock_mode"] or "all",
            }
            for t in topics
        ],
        "resources": resource_items,
        "similar_courses": [
            {
                "course_id": similar_course_id,
                "title": r["title"],
                "subject": r["subject"],
                "grade": r["grade"],
            }
            for r in similar
            for similar_course_id in [r["similar_course_id"]]
        ],
        "is_enrolled": is_enrolled,
        "progress": progress,
    }


@router.put("/api/courses/{course_id}/progress", response_model=dict,
            summary="Sync course progress",
            description="Updates enrolled-course progress. Completion counts and completion status never decrease; current_position records the latest request.",
            tags=["Courses"],
            responses={401: {"description": "Unauthorized"}, 404: {"description": "Course not published or student not enrolled"}})
async def sync_progress(course_id: str, data: ProgressSync, student_id: str = Depends(verify_student)):
    """Sync the student's course progress (UPSERT).

    Args:
        course_id: UUID of the course.
        data: ProgressSync payload with current_position, completed_count,
            and completed (1 once the whole course is finished).

    Returns:
        Updated progress with cumulative completion and the live resource count.

    Raises:
        HTTPException: 401 without authentication; 404 for an unavailable course
            or enrollment removed before the update.
    """
    # Verify course exists and is published: unpublished courses are invisible to students
    course = await db_fetch_one("SELECT id FROM courses WHERE id = ? AND published = 1", (course_id,))
    if not course:
        raise HTTPException(status_code=404, detail="Course not found or not published.")  # i18n: user-facing error message

    # Progress only ever updates an existing enrollment; never auto-enrolls.
    # Grab enrolled_at here so the response can be built from
    # the payload without re-SELECTing the row we just updated.
    enrolled = await db_fetch_one("SELECT enrolled_at FROM course_progress WHERE student_id = ? AND course_id = ?", (student_id, course_id))
    if not enrolled:
        raise HTTPException(status_code=404, detail="Not enrolled in this course.")  # i18n: user-facing error message

    live_row = await db_fetch_one("SELECT COUNT(*) FROM course_resources WHERE course_id = ?", (course_id,))
    live = live_row[0] if live_row else 0
    # Completion is cumulative. An older offline sync may arrive after a
    # newer one, so it must not lower completed_count or clear completed.
    # current_position is a navigation location and can legitimately move
    # backwards, so it continues to follow the latest accepted request.
    await db_exec(
        "UPDATE course_progress SET current_position = ?, completed_count = MAX(COALESCE(completed_count, 0), ?), completed = MAX(COALESCE(completed, 0), ?), total_resources = ?, last_synced = datetime('now') WHERE student_id = ? AND course_id = ?",
        (data.current_position, data.completed_count, data.completed, live, student_id, course_id)
    )

    progress = await db_fetch_one(
        "SELECT current_position, completed_count, completed, enrolled_at FROM course_progress WHERE student_id = ? AND course_id = ?",
        (student_id, course_id))
    if not progress:
        # The enrollment may have been removed while this sync was in flight.
        raise HTTPException(status_code=404, detail="Not enrolled in this course.")  # i18n: user-facing error message

    return {
        "current_position": progress["current_position"],
        "completed_count": progress["completed_count"],
        "total_resources": live,
        "completed": progress["completed"],
        "last_synced": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
        "enrolled_at": progress["enrolled_at"],
    }


# Preserve api.py's single course-router mount while keeping concerns focused.
router.include_router(student_enrollments_router)
router.include_router(student_quizzes_router)

"""Student course enrollment routes."""
from fastapi import APIRouter, Depends, HTTPException

from app.audit import audit, Action
from app.async_db import db_fetch, db_run
from app.dependencies import verify_student
from app.models import EnrollResponse, EnrolledCourseItem, EnrolledCoursesResponse

router = APIRouter()


@router.post("/api/courses/{course_id}/enroll", response_model=EnrollResponse,
             summary="Enroll in a course",
             description="Enrolls the authenticated student in a published course. Returns 409 if already enrolled.",
             tags=["Courses"],
             responses={404: {"description": "Course not found"}, 409: {"description": "Already enrolled"}})
async def enroll_course(course_id: str, student_id: str = Depends(verify_student)):
    """Enroll the current student in a published course."""
    def _enroll(conn):
        """Check eligibility and update enrollment plus count atomically."""
        conn.execute("BEGIN IMMEDIATE")
        course = conn.execute(
            "SELECT id, title FROM courses WHERE id = ? AND published = 1",
            (course_id,),
        ).fetchone()
        if not course:
            return None, None
        existing = conn.execute(
            "SELECT 1 FROM course_progress WHERE student_id = ? AND course_id = ?",
            (student_id, course_id),
        ).fetchone()
        if existing:
            return False, course["title"]
        conn.execute(
            "INSERT INTO course_progress (student_id, course_id, current_position, completed_count, enrolled_at) VALUES (?, ?, 0, 0, datetime('now'))",
            (student_id, course_id),
        )
        conn.execute(
            "UPDATE courses SET enrollment_count = enrollment_count + 1 WHERE id = ?",
            (course_id,),
        )
        conn.commit()
        return True, course["title"]

    enrolled, course_title = await db_run(_enroll)
    if enrolled is None:
        raise HTTPException(status_code=404, detail="Course not found or not published.")  # i18n: user-facing error message
    if not enrolled:
        raise HTTPException(status_code=409, detail="Already enrolled in this course.")  # i18n: user-facing error message
    await audit(action=Action.ENROLL_COURSE, username=student_id,
                resource_type="course", resource_id=course_id,
                resource_name=course_title)
    return EnrollResponse(
        status="ok", course_id=course_id, message="Successfully enrolled.",
    )  # i18n: user-facing success message


@router.delete("/api/courses/{course_id}/enroll", response_model=dict,
               summary="Unenroll from a course",
               description="Deletes the caller's enrollment row and decrements the course enrollment count (floor 0). Returns 404 when not enrolled.",
               tags=["Courses"],
               responses={404: {"description": "Not enrolled in this course"}})
async def unenroll_course(course_id: str, student_id: str = Depends(verify_student)):
    """Remove this student's enrollment while retaining their quiz history."""
    def _unenroll(conn):
        """Remove the enrollment and decrement its course count atomically."""
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            "SELECT c.title FROM course_progress cp "
            "LEFT JOIN courses c ON c.id = cp.course_id "
            "WHERE cp.student_id = ? AND cp.course_id = ?",
            (student_id, course_id),
        ).fetchone()
        if not existing:
            return None
        conn.execute(
            "DELETE FROM course_progress WHERE student_id = ? AND course_id = ?",
            (student_id, course_id),
        )
        conn.execute(
            "UPDATE courses SET enrollment_count = MAX(0, enrollment_count - 1) WHERE id = ?",
            (course_id,),
        )
        conn.commit()
        return existing["title"]

    course_title = await db_run(_unenroll)
    if course_title is None:
        raise HTTPException(status_code=404, detail="Not enrolled in this course.")  # i18n: user-facing error message
    await audit(action=Action.UNENROLL_COURSE, username=student_id,
                resource_type="course", resource_id=course_id,
                resource_name=course_title or course_id)
    return {"status": "ok", "course_id": course_id}


@router.get("/student/enrolled-courses", response_model=EnrolledCoursesResponse,
            summary="Get all enrolled courses with progress",
            description="Returns all courses the student is enrolled in, with course metadata and progress. Used for restoring enrollment after app data clear.",
            tags=["Courses"],
            responses={401: {"description": "Unauthorized"}})
async def get_enrolled_courses(student_id: str = Depends(verify_student)):
    """Return every enrolled course with its live resource count."""
    rows = await db_fetch("""
        SELECT c.id, c.title, c.description, c.subject, c.grade, c.language, c.cover_image,
               c.published, c.teacher_username, c.enrollment_count, c.created_at, c.updated_at,
               cp.current_position, cp.completed_count, cp.total_resources, cp.completed, cp.enrolled_at
        FROM course_progress cp
        JOIN courses c ON c.id = cp.course_id
        WHERE cp.student_id = ? AND c.published != -1
        ORDER BY cp.enrolled_at DESC
    """, (student_id,))
    counts = {}
    if rows:
        placeholders = ",".join("?" for _ in rows)
        for course in await db_fetch(
            f"SELECT course_id, COUNT(*) AS n FROM course_resources WHERE course_id IN ({placeholders}) GROUP BY course_id",
            tuple(row["id"] for row in rows),
        ):
            counts[course["course_id"]] = course["n"]
    courses = []
    for row in rows:
        stored = row["total_resources"] or 0
        total = counts.get(row["id"], stored if stored > 0 else 0)
        courses.append(EnrolledCourseItem(
            course_id=row["id"], title=row["title"] or "",
            description=row["description"] or "", subject=row["subject"] or "",
            grade=row["grade"] or 0, language=row["language"] or "en",
            cover_image=row["cover_image"] or "", published=row["published"] or 0,
            teacher_username=row["teacher_username"] or "",
            enrollment_count=row["enrollment_count"] or 0,
            created_at=row["created_at"] or "", updated_at=row["updated_at"] or "",
            current_position=row["current_position"] or 0,
            completed_count=row["completed_count"] or 0,
            total_resources=total, completed=row["completed"] or 0,
            enrolled_at=row["enrolled_at"] or "",
        ))
    return {"courses": courses}

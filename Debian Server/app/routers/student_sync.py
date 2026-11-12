"""Student sync, analytics, bookmarks, and quiz best-score routes."""
from fastapi import APIRouter, Depends, HTTPException

from app.async_db import db_exec, db_fetch, db_fetch_one, db_run
from app.dependencies import verify_student
from app.models import (
    BookmarkSync,
    QuizBestScoreResponse,
    QuizBestScoreUpdate,
    StatusResponse,
    StudentAnalyticsResponse,
    StudyTimeSync,
    SubjectTimeSync,
)

router = APIRouter()


@router.post("/student/sync-study-time", response_model=StatusResponse, summary="Sync weekly study time", description="Updates the student's total study seconds and streak days for the current week. Uses an upsert pattern against the weekly_study table.", tags=["Sync"], responses={200: {"description": "Study time synced successfully"}})
async def sync_study_time(data: StudyTimeSync, student_id: str = Depends(verify_student)):
    """Sync a student's weekly study time and streak without regressing on out-of-order replays."""
    await db_exec(
        "INSERT INTO weekly_study (scholar_id, total_seconds, streak_days, updated_at) "
        "VALUES (?, ?, ?, datetime('now')) "
        "ON CONFLICT(scholar_id) DO UPDATE SET "
        "total_seconds = MAX(weekly_study.total_seconds, excluded.total_seconds), "
        "streak_days = MAX(weekly_study.streak_days, excluded.streak_days), "
        "updated_at = datetime('now')",
        (student_id, data.total_seconds, data.streak_days),
    )
    return {"status": "ok"}


@router.post("/student/sync-subject-time", response_model=StatusResponse, summary="Sync per-subject study minutes", description="Replaces the student's subject-level study minutes breakdown with the provided data. Limited to 30 subjects per request.", tags=["Sync"], responses={200: {"description": "Subject time synced successfully"}, 400: {"description": "Too many subjects (max 30)"}})
async def sync_subject_time(data: SubjectTimeSync, student_id: str = Depends(verify_student)):
    """Sync a student's per-subject study minutes."""
    if len(data.subjects) > 30:
        raise HTTPException(status_code=400, detail="Too many subjects (max 30)")  # i18n: user-facing error message

    def _replace_subject_minutes(conn):
        """Swap the student's subject-minute rows for the synced list in one transaction."""
        c = conn.cursor()
        c.execute("DELETE FROM subject_minutes WHERE scholar_id = ?", (student_id,))
        c.executemany(
            "INSERT INTO subject_minutes (scholar_id, subject_name, minutes, seconds) VALUES (?, ?, ?, ?)",
            [(student_id, subj.name, subj.minutes, subj.seconds or subj.minutes * 60) for subj in data.subjects],
        )
        conn.commit()

    await db_run(_replace_subject_minutes)
    return {"status": "ok"}


@router.get("/student/analytics", response_model=StudentAnalyticsResponse, summary="Get student analytics", description="Returns aggregated study minutes this week, streak days, total downloaded resources, and a per-subject breakdown of study minutes.", tags=["Student"], responses={200: {"description": "Analytics retrieved successfully"}})
async def get_analytics(student_id: str = Depends(verify_student)):
    """Get aggregated analytics for a student."""
    row = await db_fetch_one("""
        SELECT COALESCE(w.total_seconds, 0), COALESCE(w.streak_days, 0),
               COALESCE(dl.cnt, 0)
        FROM scholars s
        LEFT JOIN weekly_study w ON w.scholar_id = s.id
        LEFT JOIN (SELECT scholar_id, COUNT(*) AS cnt FROM scholar_downloads GROUP BY scholar_id) dl
               ON dl.scholar_id = s.id
        WHERE s.id = ?
    """, (student_id,))
    week_secs = row[0] if row else 0
    streak = row[1] if row else 0
    downloaded = row[2] if row else 0
    subject_rows = await db_fetch(
        "SELECT subject_name, minutes, COALESCE(seconds, minutes * 60) FROM subject_minutes WHERE scholar_id = ? ORDER BY minutes DESC",
        (student_id,),
    )
    subjects = [{"name": r[0], "minutes": r[1], "seconds": r[2]} for r in subject_rows]
    return {
        "study_minutes_this_week": week_secs // 60,
        "study_seconds_this_week": week_secs,
        "streak_days": streak,
        "resources_downloaded": downloaded,
        "subjects": subjects,
    }


@router.post("/student/sync-bookmarks", response_model=StatusResponse, summary="Sync bookmarks", description="Replaces all server-side bookmarks with the provided list, then prunes rows that can never resolve again (deleted/missing resources, archived/missing courses). Draft courses are kept.", tags=["Sync"], responses={200: {"description": "Bookmarks synced successfully"}, 401: {"description": "Unauthorized"}})
async def sync_bookmarks(data: BookmarkSync, student_id: str = Depends(verify_student)):
    """Replace the student's server-side bookmarks with the synced list and prune tombstoned items."""
    def _replace(conn):
        """Delete old bookmarks, insert the synced ones, then prune tombstones."""
        c = conn.cursor()
        c.execute("DELETE FROM student_bookmarks WHERE scholar_id = ?", (student_id,))
        if data.bookmarks:
            c.executemany(
                "INSERT INTO student_bookmarks (scholar_id, resource_id, title, subject, grade, resource_type) VALUES (?, ?, ?, ?, ?, ?)",
                [(student_id, b.resource_id, b.title, b.subject, b.grade, b.resource_type) for b in data.bookmarks],
            )
        c.execute("DELETE FROM student_bookmarks WHERE scholar_id = ? AND COALESCE(resource_type, '') != 'course' AND resource_id NOT IN (SELECT id FROM resources WHERE status != 'deleted')", (student_id,))
        c.execute("DELETE FROM student_bookmarks WHERE scholar_id = ? AND resource_type = 'course' AND resource_id NOT IN (SELECT id FROM courses WHERE published != -1)", (student_id,))
        conn.commit()

    await db_run(_replace)
    return {"status": "ok"}


@router.get("/student/bookmarks", response_model=BookmarkSync, summary="Get bookmarks", description="Returns the student's synced bookmarks, including course saves stored as resource_type 'course'.", tags=["Sync"], responses={200: {"description": "Bookmarks retrieved successfully"}, 401: {"description": "Unauthorized"}})
async def get_bookmarks(student_id: str = Depends(verify_student)):
    """Return the student's server-side bookmarks."""
    rows = await db_fetch("SELECT resource_id, title, subject, grade, resource_type FROM student_bookmarks WHERE scholar_id = ? ORDER BY saved_at", (student_id,))
    return {"bookmarks": [{"resource_id": r[0], "title": r[1] or "", "subject": r[2] or "", "grade": r[3] or "", "resource_type": r[4] or ""} for r in rows]}


@router.get("/student/quiz-best-score/{course_id}/{resource_id}", response_model=QuizBestScoreResponse, summary="Get best quiz score", description="Returns the student's best score, best attempt id, and total attempt count for a quiz.", tags=["Student"], responses={401: {"description": "Unauthorized"}})
async def get_quiz_best_score(course_id: str, resource_id: str, student_id: str = Depends(verify_student)):
    """Return the student's best recorded score for a quiz and how many attempts were made."""
    best = await db_fetch_one("SELECT best_score, best_attempt_id FROM quiz_best_scores WHERE scholar_id = ? AND course_id = ? AND resource_id = ?", (student_id, course_id, resource_id))
    count_row = await db_fetch_one("SELECT COUNT(*) FROM quiz_attempts WHERE student_id = ? AND course_id = ? AND resource_id = ?", (student_id, course_id, resource_id))
    return {
        "best_score": best["best_score"] if best else 0.0,
        "best_attempt_id": best["best_attempt_id"] if best else "",
        "attempts_count": count_row[0] if count_row else 0,
    }


@router.post("/student/quiz-best-score/{course_id}/{resource_id}", response_model=StatusResponse, summary="Update best quiz score", description="Upserts the student's best score, keeping the existing value when the new score is not higher. The referenced attempt must exist, belong to this student, and match this course/quiz; the accepted score never exceeds the server-graded attempt score.", tags=["Student"], responses={401: {"description": "Unauthorized"}, 403: {"description": "Attempt belongs to another student or course/quiz"}, 404: {"description": "Attempt not found"}})
async def update_quiz_best_score(course_id: str, resource_id: str, data: QuizBestScoreUpdate, student_id: str = Depends(verify_student)):
    """Record a new best score for a quiz if it beats the stored one."""
    attempt = await db_fetch_one(
        "SELECT student_id, course_id, resource_id, score FROM quiz_attempts WHERE id = ?",
        (data.attempt_id,))
    if attempt is None:
        raise HTTPException(status_code=404, detail="Attempt not found.")  # i18n: user-facing error message
    if (attempt["student_id"] != student_id or attempt["course_id"] != course_id
            or attempt["resource_id"] != resource_id):
        raise HTTPException(status_code=403, detail="Attempt does not belong to this student.")  # i18n: user-facing error message

    accepted_score = min(data.score, attempt["score"] if attempt["score"] is not None else 0.0)
    await db_exec(
        """INSERT INTO quiz_best_scores
           (scholar_id, course_id, resource_id, best_score, best_attempt_id, updated_at)
           VALUES (?, ?, ?, ?, ?, datetime('now'))
           ON CONFLICT(scholar_id, course_id, resource_id) DO UPDATE SET
             best_score = excluded.best_score,
             best_attempt_id = excluded.best_attempt_id,
             updated_at = datetime('now')
           WHERE excluded.best_score > COALESCE(quiz_best_scores.best_score, 0.0)""",
        (student_id, course_id, resource_id, accepted_score, data.attempt_id))
    return {"status": "ok"}

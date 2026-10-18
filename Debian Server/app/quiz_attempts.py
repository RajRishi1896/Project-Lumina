"""Atomic persistence rules shared by course and standalone quiz attempts."""
import sqlite3
from app.async_db import db_run


async def record_quiz_attempt(  # noqa: PLR0913
    *, attempt_id, student_id, course_id, resource_id, attempt_number,
    score, passed, answers_json, started_at, submitted_at,
    time_taken_seconds, quiz_version, threshold, max_attempts,
):
    """Insert once, enforcing the per-student limit in the same transaction.

    Returns ``(status, row)`` with status ``stored``, ``existing``, ``limit``,
    or ``not_found`` for an ID already owned by another scope.
    """
    if (not isinstance(max_attempts, int) or isinstance(max_attempts, bool)
            or not 0 <= max_attempts <= 50):
        raise ValueError("Quiz max_attempts must be an integer from 0 to 50")

    values = (
        attempt_id, student_id, course_id, resource_id, attempt_number,
        score, passed, answers_json, started_at, submitted_at,
        time_taken_seconds, quiz_version, threshold,
    )

    def _record(conn):
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            "SELECT * FROM quiz_attempts WHERE id = ?", (attempt_id,),
        ).fetchone()
        if existing is not None:
            same_scope = (
                existing["student_id"] == student_id
                and existing["course_id"] == course_id
                and existing["resource_id"] == resource_id
            )
            conn.commit()
            return ("existing", dict(existing)) if same_scope else ("not_found", None)

        if max_attempts:
            count = conn.execute(
                "SELECT COUNT(*) FROM quiz_attempts "
                "WHERE student_id = ? AND course_id = ? AND resource_id = ?",
                (student_id, course_id, resource_id),
            ).fetchone()[0]
            if count >= max_attempts:
                conn.rollback()
                return "limit", None

        try:
            conn.execute(
                """INSERT INTO quiz_attempts
                   (id, student_id, course_id, resource_id, attempt_number, score,
                    passed, answers_json, started_at, submitted_at,
                    time_taken_seconds, quiz_version, threshold_at_submission)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                values,
            )
        except sqlite3.IntegrityError:
            existing = conn.execute(
                "SELECT * FROM quiz_attempts WHERE id = ?", (attempt_id,),
            ).fetchone()
            same_scope = existing is not None and (
                existing["student_id"] == student_id
                and existing["course_id"] == course_id
                and existing["resource_id"] == resource_id
            )
            conn.commit()
            return ("existing", dict(existing)) if same_scope else ("not_found", None)
        row = conn.execute(
            "SELECT * FROM quiz_attempts WHERE id = ?", (attempt_id,),
        ).fetchone()
        conn.commit()
        return "stored", dict(row) if row is not None else None

    return await db_run(_record)

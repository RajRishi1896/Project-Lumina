"""Protect private resource files and shape student-facing quiz responses."""

import posixpath

from app.async_db import db_fetch_one

SAFE_QUESTION_FIELDS = frozenset({"id", "question", "type", "options", "image"})


async def is_private_resource_file_path(path: str) -> bool:
    """Match quiz and recycled resource rows to decoded upload paths."""
    normalized = posixpath.normpath(path.replace("\\", "/"))
    basename = normalized.rsplit("/", 1)[-1].casefold()
    if basename.endswith(".quiz") or (
            basename.startswith("quiz_") and basename.endswith(".json")):
        return True
    course_id = ""
    if normalized.startswith("courses/"):
        parts = normalized.split("/")
        if len(parts) < 2 or not parts[1]:
            return True
        course_id = parts[1]
    found = await db_fetch_one(
        """SELECT 1 FROM courses WHERE id = ? AND COALESCE(published, 0) != 1
           UNION ALL
           SELECT 1 FROM resources
           WHERE (resource_type = 'quiz' OR status = 'deleted')
             AND replace(filename, char(92), '/') = ?
           UNION ALL
           SELECT 1 FROM course_resources
           WHERE resource_type = 'quiz'
             AND (
                 'courses/' || course_id || '/' || replace(filename, char(92), '/') = ?
                 OR 'courses/' || course_id || '/resources/' || replace(filename, char(92), '/') = ?
             )
           UNION ALL
           SELECT 1 WHERE ? != '' AND NOT EXISTS (
               SELECT 1 FROM courses WHERE id = ? AND published = 1
           )
           LIMIT 1""",
        (course_id, normalized, normalized, normalized, course_id, course_id),
    )
    return found is not None


def strip_answer_keys(questions: list) -> list:
    """Return copies of questions containing only student-safe fields."""
    return [{key: value for key, value in question.items()
             if key in SAFE_QUESTION_FIELDS} for question in questions]

"""Persist and resolve immutable quiz definitions for offline attempts."""
import asyncio
import json
import os
import tempfile

from app.async_db import db_exec, db_fetch_one
from app.quiz_grading import load_quiz_file


QUIZ_EDIT_LOCK = asyncio.Lock()


class QuizVersionUnavailable(Exception):
    """The requested quiz definition is unknown or has no retained snapshot."""


def quiz_definition_version(quiz: dict) -> int:
    """Read a positive persisted version, treating legacy files as version 1."""
    version = quiz.get("quiz_version", 1)
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        return 1
    return version


async def resolve_quiz_definition(course_id: str, resource_id: str, current: dict,
                                  requested_version=None) -> dict:
    """Resolve a submitted client version to the current or saved definition.

    ``None`` means the caller omitted the version and should use the current
    definition for compatibility with older clients.
    """
    current_version = quiz_definition_version(current)
    version = current_version if requested_version is None else requested_version
    if (not isinstance(version, int) or isinstance(version, bool) or version < 1
            or version > current_version):
        raise QuizVersionUnavailable
    if version == current_version:
        return current

    row = await db_fetch_one(
        "SELECT definition_json FROM quiz_versions "
        "WHERE course_id = ? AND resource_id = ? AND quiz_version = ?",
        (course_id, resource_id, version),
    )
    if row is None:
        raise QuizVersionUnavailable
    try:
        definition = json.loads(row["definition_json"])
    except (TypeError, ValueError):
        raise QuizVersionUnavailable from None
    if (not isinstance(definition, dict)
            or quiz_definition_version(definition) != version):
        raise QuizVersionUnavailable
    return definition


def _atomic_write_quiz(path: str, definition: dict) -> int:
    """Replace one quiz file atomically and return its encoded size."""
    parent = os.path.dirname(path)
    fd, temporary_path = tempfile.mkstemp(prefix=".quiz-", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as output:
            json.dump({"quiz": definition}, output, indent=2)
        os.replace(temporary_path, path)
        return os.path.getsize(path)
    finally:
        if os.path.exists(temporary_path):
            os.remove(temporary_path)


async def save_quiz_edit(course_id: str, resource_id: str, path: str,
                         definition: dict) -> tuple[int, int]:
    """Snapshot the current definition, then atomically publish its successor."""
    async with QUIZ_EDIT_LOCK:
        previous = await asyncio.to_thread(load_quiz_file, path)
        has_previous_definition = isinstance(previous, dict)
        current_version = quiz_definition_version(previous) if has_previous_definition else 0

        latest = await db_fetch_one(
            "SELECT MAX(quiz_version) AS version FROM quiz_versions "
            "WHERE course_id = ? AND resource_id = ?",
            (course_id, resource_id),
        )
        latest_version = latest["version"] if latest else None
        if not isinstance(latest_version, int) or isinstance(latest_version, bool):
            latest_version = 0
        # Snapshots contain prior definitions only. If the current file is
        # unreadable, reserve its implied version so queued attempts fail closed.
        next_version = (
            max(current_version, latest_version) + 1
            if has_previous_definition else latest_version + 2
        )

        if isinstance(previous, dict):
            snapshot = dict(previous)
            snapshot["quiz_version"] = current_version
            await db_exec(
                "INSERT OR IGNORE INTO quiz_versions "
                "(course_id, resource_id, quiz_version, definition_json) "
                "VALUES (?, ?, ?, ?)",
                (course_id, resource_id, current_version,
                 json.dumps(snapshot, ensure_ascii=False, separators=(",", ":"))),
            )

        updated = dict(definition)
        updated["quiz_version"] = next_version
        file_size = await asyncio.to_thread(_atomic_write_quiz, path, updated)
        return next_version, file_size

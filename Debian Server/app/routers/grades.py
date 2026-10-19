"""Grade listing and administration routes."""
import os
import re
import shutil
import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Request

from app.async_db import db_fetch, db_run
from app.audit import Action, audit
from app.database import UPLOAD_DIR, gen_uid
from app.dependencies import verify_admin, verify_teacher, verify_user
from app.maintenance import cleanup_zim_for_filenames, remove_files_best_effort
from app.models import GradeInfo, StatusResponse
from app.routers.resource_catalog import invalidate_catalog_cache
from zim_handler import invalidate_zim_cache

router = APIRouter()


def _numeric_grade_identity(name: str) -> int | None:
    """Recognize only the supported numeric labels, never digits in custom names."""
    if name == "General":
        return 0
    match = re.fullmatch(r"(?:Grade )?(0|[1-9]\d*)", name)
    return int(match.group(1)) if match else None


def _grade_values(
        conn, name: str, *, allowed_existing: tuple[str, ...] = (),
) -> tuple[str, ...]:
    """Return stored aliases for one grade, rejecting duplicate numeric labels."""
    number = _numeric_grade_identity(name)
    if number is None:
        return (name,)
    values = ("General", "0") if number == 0 else (f"Grade {number}", str(number))
    placeholders = ", ".join("?" for _ in values)
    rows = conn.execute(
        f"SELECT name FROM grades WHERE name IN ({placeholders})", values,
    ).fetchall()
    existing = {row[0] for row in rows}
    if len(existing) > 1 or existing - {name, *allowed_existing}:
        raise HTTPException(
            status_code=400,
            detail="This numeric grade label conflicts with another grade.",
        )
    return values


def _move_grade_rows(conn, source_name: str, target_name: str) -> None:
    """Move grade rows by exact identity, preserving canonical/raw resource labels."""
    source_values = _grade_values(conn, source_name)
    source_number = _numeric_grade_identity(source_name)
    target_number = _numeric_grade_identity(target_name)
    _grade_values(conn, target_name, allowed_existing=(source_name,))
    target_course_grade = str(target_number) if target_number is not None else target_name

    if target_number is None or not 0 <= target_number <= 13:
        placeholders = ", ".join("?" for _ in source_values)
        if conn.execute(
                f"SELECT 1 FROM courses WHERE grade IN ({placeholders}) LIMIT 1",
                source_values,
        ).fetchone():
            raise HTTPException(
                status_code=400,
                detail="Courses require a supported numeric grade from 0 to 13.",
            )

    for source_value in source_values:
        if source_number is None or target_number is None:
            resource_grade = target_name
        elif source_value == "General" or source_value.startswith("Grade "):
            resource_grade = (
                target_name
                if target_name == "General" or target_name.startswith("Grade ")
                else str(target_number)
            )
        else:
            resource_grade = str(target_number)
        conn.execute(
            "UPDATE resources SET grade = ? WHERE grade = ?",
            (resource_grade, source_value),
        )

    placeholders = ", ".join("?" for _ in source_values)
    conn.execute(
        f"UPDATE courses SET grade = ? WHERE grade IN ({placeholders})",
        (target_course_grade, *source_values),
    )


@router.get("/grades", response_model=list[GradeInfo],
            summary="List all grades",
            description="Returns all grade levels ordered by name.",
            tags=["Subjects"],
            responses={401: {"description": "Unauthorized"}})
async def get_grades(teacher_user: str = Depends(verify_teacher)):
    """List all grade levels.

    Excludes 'General' (grade 0) which is a reserved virtual grade
    representing 'all grades'.

    Returns:
        List of dicts with name for each grade.
    """
    rows = await db_fetch("SELECT id, name FROM grades WHERE name != 'General' ORDER BY name ASC")
    return [{"id": r[0], "name": r[1]} for r in rows]


@router.get("/student/grades", response_model=list[GradeInfo],
            summary="List available grades for students",
            description="Returns all grade levels ordered by name. Accessible to any authenticated user including students.",
            tags=["Subjects"],
            responses={401: {"description": "Unauthorized"}})
async def student_get_grades(user: str = Depends(verify_user)):
    """List all grade levels for student profile setup.

    Includes 'General' (grade 0) as an option for students who don't
    belong to a specific grade. They see all resources regardless of grade.

    Returns:
        List of dicts with id and name for each grade.
    """
    rows = await db_fetch("SELECT id, name FROM grades ORDER BY name ASC")
    result = [{"id": r[0], "name": r[1]} for r in rows]
    has_general = any(r["name"] == "General" for r in result)
    if not has_general:
        result.insert(0, {"id": "GRD-00000000", "name": "General"})
    return result


@router.post("/grades", response_model=dict,
             summary="Create a grade",
             description="Creates a new grade level with a unique name (max 50 characters).",
             tags=["Subjects"],
             responses={400: {"description": "Missing name, too long, or duplicate"}, 401: {"description": "Unauthorized"}})
async def create_grade(data: dict, teacher_user: str = Depends(verify_teacher),
                       request: Request = None):
    """Create a new grade level.

    Args:
        data: Dict with a name field.

    Returns:
        Dict with status and the created name.
    Raises:
        HTTPException 400: If name is missing, too long, or already exists.
    """
    name = data.get("name", "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="Grade name is required.")  # i18n: user-facing error message
    if len(name) > 50:
        raise HTTPException(status_code=400, detail="Grade name too long (max 50 characters).")  # i18n: user-facing error message
    try:
        def _create_grade(conn):
            """Create a grade without introducing an ambiguous numeric alias."""
            conn.execute("BEGIN IMMEDIATE")
            _grade_values(conn, name)
            conn.execute("INSERT INTO grades (id, name) VALUES (?, ?)", (gen_uid("GRD"), name))
            conn.commit()

        await db_run(_create_grade)
        invalidate_catalog_cache()
        await audit(action=Action.CREATE_GRADE, username=teacher_user, resource_type="grade",
                    resource_id=name, resource_name=name)
        return {"status": "success", "name": name}
    except sqlite3.IntegrityError:
        raise HTTPException(status_code=400, detail="Grade already exists.")  # i18n: user-facing error message


@router.put("/grades/{grade_name}", response_model=StatusResponse,
            summary="Rename a grade", tags=["Subjects"],
            description="Admin-only: rename a grade level, propagating the change to resources and courses.",
            responses={400: {"description": "Missing new_name or duplicate name"}, 401: {"description": "Unauthorized"}, 403: {"description": "Forbidden"}, 404: {"description": "Grade not found"}})
async def update_grade(grade_name: str, data: dict, admin_user: str = Depends(verify_admin),
                       request: Request = None):
    """Rename a grade level.

    Admin-only: a rename updates exact grade references on resources and
    courses for every teacher, preserving the separate course integer contract.

    Raises:
        HTTPException: 400 if new name exists, 404 if grade not found.
    """
    new_name = (data.get("new_name") or "").strip()
    if not new_name:
        raise HTTPException(status_code=400, detail="new_name is required.")  # i18n: user-facing error message
    def _rename_grade(conn):
        """Rename the grade row and update numeric grade references in one transaction."""
        conn.execute("BEGIN IMMEDIATE")
        if not conn.execute("SELECT id FROM grades WHERE name = ?", (grade_name,)).fetchone():
            raise HTTPException(status_code=404, detail="Grade not found.")  # i18n: user-facing error message
        if conn.execute("SELECT id FROM grades WHERE name = ? AND name != ?", (new_name, grade_name)).fetchone():
            raise HTTPException(status_code=400, detail="A grade with that name already exists.")  # i18n: user-facing error message
        _grade_values(conn, new_name, allowed_existing=(grade_name,))
        _move_grade_rows(conn, grade_name, new_name)
        conn.execute("UPDATE grades SET name = ? WHERE name = ?", (new_name, grade_name))
        conn.commit()
    await db_run(_rename_grade)
    invalidate_catalog_cache()
    await audit(action=Action.UPDATE_GRADE, username=admin_user, resource_type="grade",
                resource_id=grade_name, resource_name=new_name,
                changes={"name": {"old": grade_name, "new": new_name}})
    return {"status": "ok"}


@router.delete("/grades/{name}", response_model=StatusResponse,
               summary="Delete a grade",
               description="Deletes a grade level, optionally transferring resources to another grade first. Admin-only: grade deletion removes assets for every teacher.",
               tags=["Subjects"],
               responses={400: {"description": "Target grade not found"}, 401: {"description": "Unauthorized"}, 403: {"description": "Forbidden"}})
async def delete_grade(name: str, transfer_to: str | None = None, admin_user: str = Depends(verify_admin),
                       request: Request = None):
    """Delete a grade level.

    Admin-only: without ``transfer_to`` this deletes files and DB rows for
    resources and courses belonging to every teacher.

    Args:
        name: The grade name to delete.
        transfer_to: Optional grade to transfer resources to before deletion.

    Returns:
        Status dict indicating success.
    Raises:
        HTTPException 400: If target grade does not exist.
    """
    def _delete_grade(conn):
        """Transfer or hard-delete grade resources/courses, then drop the grade."""
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("SELECT 1 FROM grades WHERE name = ?", (name,)).fetchone() is None:
            raise HTTPException(status_code=404, detail="Grade not found.")  # i18n: user-facing error message
        source_values = _grade_values(conn, name)
        zim_ids = []
        if transfer_to:
            if conn.execute("SELECT COUNT(*) FROM grades WHERE name = ?", (transfer_to,)).fetchone()[0] == 0:
                raise HTTPException(status_code=400, detail="Target grade does not exist.")  # i18n: user-facing error message
            _grade_values(conn, transfer_to, allowed_existing=(name,))
            _move_grade_rows(conn, name, transfer_to)
        else:
            placeholders = ", ".join("?" for _ in source_values)
            conn.execute(
                "DELETE FROM quiz_versions WHERE course_id IN "
                f"(SELECT id FROM courses WHERE grade IN ({placeholders}))",
                source_values,
            )
            conn.execute(
                "DELETE FROM quiz_versions WHERE course_id = '' AND resource_id IN "
                f"(SELECT id FROM resources WHERE grade IN ({placeholders}))",
                source_values,
            )
            files = conn.execute(
                f"SELECT filename, resource_type FROM resources WHERE grade IN ({placeholders})",
                source_values,
            ).fetchall()
            conn.execute(
                "DELETE FROM scholar_downloads WHERE resource_id IN "
                f"(SELECT id FROM resources WHERE grade IN ({placeholders}))",
                source_values,
            )
            conn.execute(
                "DELETE FROM student_bookmarks WHERE resource_id IN "
                f"(SELECT id FROM resources WHERE grade IN ({placeholders}))",
                source_values,
            )
            conn.execute(
                f"DELETE FROM resources WHERE grade IN ({placeholders})",
                source_values,
            )
            zim_ids = cleanup_zim_for_filenames(
                conn, [fname for fname, rtype in files if rtype == "kiwix" and fname],
            )
            remove_files_best_effort([os.path.join(UPLOAD_DIR, fname) for fname, _ in files if fname])
            course_ids = [row[0] for row in conn.execute(
                f"SELECT id FROM courses WHERE grade IN ({placeholders})",
                source_values,
            ).fetchall()]
            for course_id in course_ids:
                course_dir = os.path.join(UPLOAD_DIR, "courses", course_id)
                if os.path.isdir(course_dir):
                    shutil.rmtree(course_dir, ignore_errors=True)
            conn.execute(
                f"DELETE FROM courses WHERE grade IN ({placeholders})",
                source_values,
            )
        conn.execute("DELETE FROM grades WHERE name = ?", (name,))
        conn.commit()
        return zim_ids
    zim_ids = await db_run(_delete_grade)
    for aid in zim_ids:
        invalidate_zim_cache(aid)
    invalidate_catalog_cache()
    await audit(action=Action.DELETE_GRADE, username=admin_user, resource_type="grade",
                resource_id=name, resource_name=name,
                context={"transferred_to": transfer_to})
    return {"status": "success"}

"""Grade listing and administration routes."""
import os
import re
import shutil
import sqlite3
from fastapi import APIRouter, Depends, HTTPException, Request
from app.async_db import db_exec, db_fetch, db_run
from app.database import UPLOAD_DIR, gen_uid
from app.dependencies import verify_teacher, verify_user, verify_admin
from app.models import StatusResponse, GradeInfo
from app.audit import audit, Action

router = APIRouter()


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
        await db_exec("INSERT INTO grades (id, name) VALUES (?, ?)", (gen_uid("GRD"), name))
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

    Admin-only: a rename updates grade references on resources and courses
    for every teacher. Extracts numeric grade from old and new names to
    update resource references.  Enforces uniqueness.

    Raises:
        HTTPException: 400 if new name exists, 404 if grade not found.
    """
    new_name = (data.get("new_name") or "").strip()
    if not new_name:
        raise HTTPException(status_code=400, detail="new_name is required.")  # i18n: user-facing error message
    def _rename_grade(conn):
        """Rename the grade row and update numeric grade references in one transaction."""
        if not conn.execute("SELECT id FROM grades WHERE name = ?", (grade_name,)).fetchone():
            raise HTTPException(status_code=404, detail="Grade not found.")  # i18n: user-facing error message
        if conn.execute("SELECT id FROM grades WHERE name = ? AND name != ?", (new_name, grade_name)).fetchone():
            raise HTTPException(status_code=400, detail="A grade with that name already exists.")  # i18n: user-facing error message
        old_num = re.search(r'\d+', grade_name)
        new_num = re.search(r'\d+', new_name)
        if old_num and new_num:
            old_int = int(old_num.group())
            new_int = int(new_num.group())
            conn.execute("UPDATE resources SET grade = ? WHERE grade = ?", (new_int, old_int))
            conn.execute("UPDATE courses SET grade = ? WHERE grade = ?", (new_int, old_int))
        else:
            conn.execute("UPDATE resources SET grade = ? WHERE grade = ?", (new_name, grade_name))
            conn.execute("UPDATE courses SET grade = ? WHERE grade = ?", (new_name, grade_name))
        conn.execute("UPDATE grades SET name = ? WHERE name = ?", (new_name, grade_name))
        conn.commit()
    await db_run(_rename_grade)
    await audit(action=Action.UPDATE_GRADE, username=admin_user, resource_type="grade",
                resource_id=grade_name, resource_name=new_name,
                changes={"name": {"old": grade_name, "new": new_name}})
    return {"status": "ok"}


@router.delete("/grades/{name}", response_model=StatusResponse,
               summary="Delete a grade",
               description="Deletes a grade level, optionally transferring resources to another grade first. Admin-only: grade deletion removes assets for every teacher.",
               tags=["Subjects"],
               responses={400: {"description": "Target grade not found"}, 401: {"description": "Unauthorized"}, 403: {"description": "Forbidden"}})
async def delete_grade(name: str, transfer_to: str = None, admin_user: str = Depends(verify_admin),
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
        if transfer_to:
            if conn.execute("SELECT COUNT(*) FROM grades WHERE name = ?", (transfer_to,)).fetchone()[0] == 0:
                raise HTTPException(status_code=400, detail="Target grade does not exist.")  # i18n: user-facing error message
            target_num = re.search(r'\d+', transfer_to)
            src_num = re.search(r'\d+', name)
            if target_num and src_num:
                conn.execute("UPDATE resources SET grade = ? WHERE grade = ?", (int(target_num.group()), int(src_num.group())))
                conn.execute("UPDATE courses SET grade = ? WHERE grade = ?", (target_num.group(), src_num.group()))
            else:
                conn.execute("UPDATE resources SET grade = ? WHERE grade = ?", (transfer_to, name))
                conn.execute("UPDATE courses SET grade = ? WHERE grade = ?", (transfer_to, name))
        else:
            src_num = re.search(r'\d+', name)
            grade_filter = int(src_num.group()) if src_num else name
            conn.execute(
                "DELETE FROM quiz_versions WHERE course_id IN "
                "(SELECT id FROM courses WHERE grade = ?)",
                (grade_filter,),
            )
            conn.execute(
                "DELETE FROM quiz_versions WHERE course_id = '' AND resource_id IN "
                "(SELECT id FROM resources WHERE grade = ?)",
                (grade_filter,),
            )
            if src_num:
                grade_int = grade_filter
                files = conn.execute("SELECT filename FROM resources WHERE grade = ?", (grade_int,)).fetchall()
                for (fname,) in files:
                    fp = os.path.join(UPLOAD_DIR, fname) if fname else None
                    if fp and os.path.exists(fp):
                        os.remove(fp)
                conn.execute("DELETE FROM student_bookmarks WHERE resource_id IN (SELECT id FROM resources WHERE grade = ?)", (grade_int,))
                conn.execute("DELETE FROM resources WHERE grade = ?", (grade_int,))
                # Remove orphaned course directories for this grade
                course_ids = [r[0] for r in conn.execute("SELECT id FROM courses WHERE grade = ?", (grade_int,)).fetchall()]
                for cid in course_ids:
                    course_dir = os.path.join(UPLOAD_DIR, "courses", cid)
                    if os.path.isdir(course_dir):
                        shutil.rmtree(course_dir, ignore_errors=True)
            else:
                files = conn.execute("SELECT filename FROM resources WHERE grade = ?", (name,)).fetchall()
                for (fname,) in files:
                    fp = os.path.join(UPLOAD_DIR, fname) if fname else None
                    if fp and os.path.exists(fp):
                        os.remove(fp)
                conn.execute("DELETE FROM student_bookmarks WHERE resource_id IN (SELECT id FROM resources WHERE grade = ?)", (name,))
                conn.execute("DELETE FROM resources WHERE grade = ?", (name,))
                course_ids = [r[0] for r in conn.execute("SELECT id FROM courses WHERE grade = ?", (name,)).fetchall()]
                for cid in course_ids:
                    course_dir = os.path.join(UPLOAD_DIR, "courses", cid)
                    if os.path.isdir(course_dir):
                        shutil.rmtree(course_dir, ignore_errors=True)
            conn.execute("DELETE FROM courses WHERE grade = ?", (src_num.group() if src_num else name,))
        if conn.execute("SELECT COUNT(*) FROM grades WHERE name = ?", (name,)).fetchone()[0] == 0:
            raise HTTPException(status_code=404, detail="Grade not found.")  # i18n: user-facing error message
        conn.execute("DELETE FROM grades WHERE name = ?", (name,))
        conn.commit()
    await db_run(_delete_grade)
    await audit(action=Action.DELETE_GRADE, username=admin_user, resource_type="grade",
                resource_id=name, resource_name=name,
                context={"transferred_to": transfer_to})
    return {"status": "success"}


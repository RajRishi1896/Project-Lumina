"""Subject listing and administration routes."""
import os
import shutil
import logging
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from app.async_db import db_exec, db_fetch, db_run
from app.database import UPLOAD_DIR, gen_uid
from app.dependencies import verify_teacher, verify_user, verify_admin
from app.models import SubjectCreate, SubjectResponse, SubjectCreateResponse, StatusResponse
from app.audit import audit, Action

from app.routers.grades import router as grades_router

router = APIRouter()


@router.get("/student/subjects", response_model=list[SubjectResponse],
            summary="List all subjects for students",
            description="Returns all subjects with id, name, symbol, and class_name. Accessible to any authenticated user.",
            tags=["Subjects"],
            responses={401: {"description": "Unauthorized"}})
async def student_get_subjects(user: str = Depends(verify_user)):
    """List all subjects for student browsing.

    Returns:
        List of dicts with id, name, symbol, and class_name.
    """
    rows = await db_fetch("SELECT id, name, symbol, class_name FROM subjects ORDER BY class_name ASC, name ASC")
    return [{"id": r[0], "name": r[1], "symbol": r[2], "class_name": r[3] or "All Classes"} for r in rows]


@router.get("/subjects", response_model=list[SubjectResponse],
            summary="List all subjects",
            description="Returns all subjects with id, name, symbol, and class_name. Excludes 'General' which is a reserved virtual subject.",
            tags=["Subjects"],
            responses={401: {"description": "Unauthorized"}})
async def get_subjects(teacher_user: str = Depends(verify_teacher)):
    """List all subjects ordered by class and name.

    Excludes 'General', a reserved subject that cannot be managed
    but is still available as an upload option and visible to students.

    Returns:
        List of dicts with id, name, symbol, and class_name.
    """
    rows = await db_fetch("SELECT id, name, symbol, class_name FROM subjects WHERE name != 'General' ORDER BY class_name ASC, name ASC")
    return [{"id": r[0], "name": r[1], "symbol": r[2], "class_name": r[3] or "All Classes"} for r in rows]


@router.post("/teacher/subjects", response_model=SubjectCreateResponse,
             summary="Create a subject",
             description="Creates a new subject with name, symbol, and optional class_name.",
             tags=["Subjects"],
             responses={400: {"description": "Failed to create subject"}, 401: {"description": "Unauthorized"}})
async def create_subject(subject: SubjectCreate, teacher_user: str = Depends(verify_teacher),
                         request: Request = None):
    """Create a new subject.

    Args:
        subject: Subject creation payload.

    Returns:
        Dict with status, id, name, symbol, and class_name.
    """
    try:
        class_val = subject.class_name or "All Classes"
        subj_id = gen_uid("SUBJ")
        await db_exec("INSERT INTO subjects (id, name, symbol, class_name) VALUES (?, ?, ?, ?)",
                      (subj_id, subject.name, subject.symbol, class_val))
        await audit(action=Action.CREATE_SUBJECT, username=teacher_user, resource_type="subject",
                    resource_id=subj_id, resource_name=subject.name)
        return {"status": "success", "id": subj_id, "name": subject.name, "symbol": subject.symbol, "class_name": class_val}
    except Exception as e:
        logging.error(f"create_subject: {e}")
        raise HTTPException(status_code=400, detail="Failed to create subject")  # i18n: user-facing error message


@router.put("/teacher/subjects/{subject_id}", response_model=StatusResponse,
            summary="Edit a subject", tags=["Subjects"],
            description="Admin-only: update a subject's name, symbol, or class_name. A rename propagates to all resources, resource topics, and courses.",
            responses={400: {"description": "No fields given or duplicate name"}, 401: {"description": "Unauthorized"}, 403: {"description": "Forbidden"}, 404: {"description": "Subject not found"}})
async def update_subject(subject_id: str, data: dict, admin_user: str = Depends(verify_admin),
                         request: Request = None):
    """Update a subject's name, symbol, or class_name.

    Admin-only: a rename propagates to all resources, resource_topics,
    and courses across every teacher. Renames are propagated to all
    resources and resource_topics referencing the old name. Duplicate
    name check is enforced.

    Raises:
        HTTPException: 400 on duplicate name, 404 if subject not found.
    """
    allowed = {"name", "symbol", "class_name"}
    fields = {k: v for k, v in data.items() if k in allowed and v is not None}
    if not fields:
        raise HTTPException(status_code=400, detail="No fields to update.")  # i18n: user-facing error message
    def _update_subject(conn):
        """Apply the rename/update inside one transaction; returns the old subject name."""
        row = conn.execute("SELECT id, name FROM subjects WHERE id = ?", (subject_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Subject not found.")  # i18n: user-facing error message
        old_name = row[1]
        if "name" in fields:
            dup = conn.execute("SELECT id FROM subjects WHERE name = ? AND id != ?", (fields["name"], subject_id)).fetchone()
            if dup:
                raise HTTPException(status_code=400, detail="A subject with that name already exists.")  # i18n: user-facing error message
        set_parts = []
        params = []
        if "name" in fields:
            set_parts.append("name = ?")
            params.append(fields["name"])
        if "symbol" in fields:
            set_parts.append("symbol = ?")
            params.append(fields["symbol"])
        if "class_name" in fields:
            set_parts.append("class_name = ?")
            params.append(fields["class_name"])
        if set_parts:
            params.append(subject_id)
            conn.execute(f"UPDATE subjects SET {', '.join(set_parts)} WHERE id = ?", tuple(params))
        if "name" in fields and fields["name"] != old_name:
            conn.execute("UPDATE resources SET subject = ?, subject_id = ? WHERE subject_id = ?", (fields["name"], subject_id, subject_id))
            conn.execute("UPDATE resource_topics SET subject = ? WHERE subject = ?", (fields["name"], old_name))
            conn.execute("UPDATE courses SET subject = ?, subject_id = ? WHERE subject_id = ?", (fields["name"], subject_id, subject_id))
        conn.commit()
        return old_name
    old_name = await db_run(_update_subject)
    await audit(action=Action.UPDATE_SUBJECT, username=admin_user, resource_type="subject",
                resource_id=subject_id, resource_name=fields.get("name", old_name), changes=fields)
    return {"status": "ok"}


@router.delete("/teacher/subjects/{subject_id}", response_model=StatusResponse,
               summary="Delete a subject",
               description="Deletes a subject by id, optionally transferring resources to another subject. Admin-only: subject deletion removes resources and courses for every teacher.",
               tags=["Subjects"],
               responses={400: {"description": "Invalid request or target subject missing"}, 401: {"description": "Unauthorized"}, 403: {"description": "Forbidden"}, 404: {"description": "Subject not found"}})
async def delete_subject(subject_id: str, transfer_to: str = Query(None), admin_user: str = Depends(verify_admin),
                         request: Request = None):
    """Delete a subject, optionally transferring its resources first.

    Admin-only: without ``transfer_to`` this deletes physical files and
    DB rows for resources and courses belonging to every teacher.

    If ``transfer_to`` is provided, all resources with the old subject are
    reassigned.  Otherwise their files are removed from disk and DB rows
    deleted before the subject is removed.

    Raises:
        HTTPException: 400 if target subject missing, 404 if not found.
    """
    try:
        def _delete_subject(conn):
            """Transfer or hard-delete subject resources/courses, then drop the subject."""
            row = conn.execute("SELECT name FROM subjects WHERE id = ?", (subject_id,)).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Subject not found.")  # i18n: user-facing error message
            subject_name = row[0]

            if transfer_to:
                if conn.execute("SELECT COUNT(*) FROM subjects WHERE name = ?", (transfer_to,)).fetchone()[0] == 0:
                    raise HTTPException(status_code=400, detail="Target subject does not exist.")  # i18n: user-facing error message
                target_row = conn.execute("SELECT id FROM subjects WHERE name = ?", (transfer_to,)).fetchone()
                target_id = target_row[0] if target_row else ""
                conn.execute("UPDATE resources SET subject = ?, subject_id = ? WHERE subject_id = ?", (transfer_to, target_id, subject_id))
                conn.execute("UPDATE resource_topics SET subject = ? WHERE subject = ?", (transfer_to, subject_name))
                conn.execute("UPDATE courses SET subject = ?, subject_id = ? WHERE subject_id = ?", (transfer_to, target_id, subject_id))
            else:
                conn.execute(
                    "DELETE FROM quiz_versions WHERE course_id IN "
                    "(SELECT id FROM courses WHERE subject_id = ?)",
                    (subject_id,),
                )
                conn.execute(
                    "DELETE FROM quiz_versions WHERE course_id = '' AND resource_id IN "
                    "(SELECT id FROM resources WHERE subject_id = ?)",
                    (subject_id,),
                )
                files = [r[0] for r in conn.execute("SELECT filename FROM resources WHERE subject = ?", (subject_name,)).fetchall()]
                for fname in files:
                    fp = os.path.join(UPLOAD_DIR, fname) if fname else None
                    if fp and os.path.exists(fp):
                        try:
                            os.remove(fp)
                        except Exception as e:
                            logging.warning(f"Could not remove physical file {fp}: {e}")
                conn.execute("DELETE FROM student_bookmarks WHERE resource_id IN (SELECT id FROM resources WHERE subject_id = ?)", (subject_id,))
                conn.execute("DELETE FROM resources WHERE subject_id = ?", (subject_id,))
                conn.execute("DELETE FROM resource_topics WHERE subject = ?", (subject_name,))
                # Remove orphaned course directories for this subject
                course_ids = [r[0] for r in conn.execute("SELECT id FROM courses WHERE subject_id = ?", (subject_id,)).fetchall()]
                for cid in course_ids:
                    course_dir = os.path.join(UPLOAD_DIR, "courses", cid)
                    if os.path.isdir(course_dir):
                        shutil.rmtree(course_dir, ignore_errors=True)
                conn.execute("DELETE FROM courses WHERE subject_id = ?", (subject_id,))

            conn.execute("DELETE FROM subjects WHERE id = ?", (subject_id,))
            conn.commit()
            return subject_name

        subject_name = await db_run(_delete_subject)
        await audit(action=Action.DELETE_SUBJECT, username=admin_user, resource_type="subject",
                    resource_id=subject_id, resource_name=subject_name,
                    context={"transferred_to": transfer_to})
        return {"status": "success"}
    except HTTPException:
        raise
    except Exception as e:
        logging.error(f"delete_subject: {e}", exc_info=True)
        raise HTTPException(status_code=400, detail="Failed to delete subject.")  # i18n: user-facing error message


router.include_router(grades_router)

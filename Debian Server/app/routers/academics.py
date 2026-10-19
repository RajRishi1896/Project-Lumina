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
from app.maintenance import cleanup_zim_for_filenames, remove_files_best_effort
from app.routers.resource_catalog import invalidate_catalog_cache
from zim_handler import invalidate_zim_cache

from app.routers.grades import router as grades_router

router = APIRouter()


def _retarget_resource_topics(conn, subject_id, source_name, target_name,
                              preserve_source):
    """Move one subject's resource topics, cloning them when the name is shared."""
    if source_name == target_name:
        return

    topics = conn.execute(
        "SELECT id, name, position FROM resource_topics WHERE subject = ?",
        (source_name,),
    ).fetchall()
    for topic_id, topic_name, position in topics:
        target = conn.execute(
            "SELECT id FROM resource_topics WHERE subject = ? AND name = ?",
            (target_name, topic_name),
        ).fetchone()
        if target:
            target_id = target[0]
        elif preserve_source:
            target_id = gen_uid("RTOP")
            conn.execute(
                "INSERT INTO resource_topics (id, subject, name, position) VALUES (?, ?, ?, ?)",
                (target_id, target_name, topic_name, position),
            )
        else:
            # Keep the ID when this subject is the last owner of the old name.
            conn.execute(
                "UPDATE resource_topics SET subject = ? WHERE id = ?",
                (target_name, topic_id),
            )
            continue

        if target_id != topic_id:
            conn.execute(
                "UPDATE resources SET topic_id = ? WHERE subject_id = ? AND topic_id = ?",
                (target_id, subject_id, topic_id),
            )
            if not preserve_source:
                conn.execute(
                    "UPDATE flashcard_decks SET topic_id = ? WHERE topic_id = ?",
                    (target_id, topic_id),
                )
                conn.execute("DELETE FROM resource_topics WHERE id = ?", (topic_id,))


def _has_other_subject_with_name(conn, name, subject_id):
    """Whether a peer class still uses a subject's globally shared topic key."""
    return conn.execute(
        "SELECT 1 FROM subjects WHERE name = ? AND id != ? LIMIT 1",
        (name, subject_id),
    ).fetchone() is not None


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
        invalidate_catalog_cache()
        await audit(action=Action.CREATE_SUBJECT, username=teacher_user, resource_type="subject",
                    resource_id=subj_id, resource_name=subject.name)
        return {"status": "success", "id": subj_id, "name": subject.name, "symbol": subject.symbol, "class_name": class_val}
    except Exception as e:
        logging.error(f"create_subject: {e}")
        raise HTTPException(status_code=400, detail="Failed to create subject")  # i18n: user-facing error message


@router.put("/teacher/subjects/{subject_id}", response_model=StatusResponse,
            summary="Edit a subject", tags=["Subjects"],
            description="Admin-only: update a subject's name, symbol, or class_name. A rename updates that subject's resources and courses while preserving topic rows shared with other classes. Names may repeat across classes.",
            responses={400: {"description": "No fields given or duplicate name in the resulting class"}, 401: {"description": "Unauthorized"}, 403: {"description": "Forbidden"}, 404: {"description": "Subject not found"}})
async def update_subject(subject_id: str, data: dict, admin_user: str = Depends(verify_admin),
                         request: Request = None):
    """Update a subject's name, symbol, or class_name.

    Admin-only: a rename updates resources and courses linked to this subject.
    Topic IDs stay stable for sole-name subjects and are split when another
    class shares the old name. Duplicate names are allowed across classes.

    Raises:
        HTTPException: 400 on duplicate name, 404 if subject not found.
    """
    allowed = {"name", "symbol", "class_name"}
    fields = {k: v for k, v in data.items() if k in allowed and v is not None}
    if not fields:
        raise HTTPException(status_code=400, detail="No fields to update.")  # i18n: user-facing error message
    def _update_subject(conn):
        """Apply the rename/update inside one transaction; returns the old subject name."""
        row = conn.execute(
            "SELECT id, name, class_name FROM subjects WHERE id = ?", (subject_id,),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Subject not found.")  # i18n: user-facing error message
        old_name = row[1]
        if "name" in fields or "class_name" in fields:
            resulting_name = fields.get("name", old_name)
            resulting_class = fields.get("class_name", row[2])
            dup = conn.execute(
                "SELECT id FROM subjects WHERE name = ? AND class_name IS ? AND id != ?",
                (resulting_name, resulting_class, subject_id),
            ).fetchone()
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
            preserve_old_topics = _has_other_subject_with_name(conn, old_name, subject_id)
            _retarget_resource_topics(
                conn, subject_id, old_name, fields["name"], preserve_old_topics,
            )
            conn.execute("UPDATE resources SET subject = ?, subject_id = ? WHERE subject_id = ?", (fields["name"], subject_id, subject_id))
            conn.execute("UPDATE courses SET subject = ?, subject_id = ? WHERE subject_id = ?", (fields["name"], subject_id, subject_id))
        conn.commit()
        return old_name
    old_name = await db_run(_update_subject)
    invalidate_catalog_cache()
    await audit(action=Action.UPDATE_SUBJECT, username=admin_user, resource_type="subject",
                resource_id=subject_id, resource_name=fields.get("name", old_name), changes=fields)
    return {"status": "ok"}


@router.delete("/teacher/subjects/{subject_id}", response_model=StatusResponse,
               summary="Delete a subject",
               description="Deletes a subject by id, optionally transferring resources to another subject by ID. An unambiguous subject name is accepted for legacy callers. Admin-only: subject deletion removes resources and courses for every teacher.",
               tags=["Subjects"],
               responses={400: {"description": "Invalid request, missing target, or ambiguous legacy target name"}, 401: {"description": "Unauthorized"}, 403: {"description": "Forbidden"}, 404: {"description": "Subject not found"}, 500: {"description": "File deletion failed; database records retained for retry"}})
async def delete_subject(subject_id: str, transfer_to: str = Query(
                             None,
                             description="Target subject ID; an unambiguous subject name is accepted for legacy callers.",
                         ), admin_user: str = Depends(verify_admin),
                         request: Request = None):
    """Delete a subject, optionally transferring its resources first.

    Admin-only: without ``transfer_to`` this deletes physical files and
    DB rows for resources and courses belonging to every teacher.

    If ``transfer_to`` is provided, it identifies the target by subject ID.
    An unambiguous subject name remains accepted for legacy callers. All
    resources with the old subject are reassigned. Otherwise their files are
    removed from disk and DB rows deleted before the subject is removed.

    Raises:
        HTTPException: 400 if target is missing/ambiguous or is this subject;
            404 if the source subject is not found.
    """
    try:
        def _delete_subject(conn):
            """Transfer or hard-delete subject resources/courses, then drop the subject."""
            row = conn.execute("SELECT name FROM subjects WHERE id = ?", (subject_id,)).fetchone()
            if not row:
                raise HTTPException(status_code=404, detail="Subject not found.")  # i18n: user-facing error message
            subject_name = row[0]
            target_name = None
            zim_ids = []

            if transfer_to:
                target = conn.execute(
                    "SELECT id, name, class_name FROM subjects WHERE id = ?", (transfer_to,),
                ).fetchone()
                if target:
                    target_id, target_name, _target_class_name = target
                else:
                    matches = conn.execute(
                        "SELECT id, name FROM subjects WHERE name = ? ORDER BY class_name, id",
                        (transfer_to,),
                    ).fetchall()
                    if not matches:
                        raise HTTPException(status_code=400, detail="Target subject does not exist.")  # i18n: user-facing error message
                    if len(matches) > 1:
                        raise HTTPException(status_code=400, detail="Target subject name is ambiguous; use its ID.")  # i18n: user-facing error message
                    target_id, target_name = matches[0]
                if not target_id:
                    raise HTTPException(status_code=400, detail="Target subject does not exist.")  # i18n: user-facing error message
                if target_id == subject_id:
                    raise HTTPException(status_code=400, detail="Cannot transfer a subject to itself.")  # i18n: user-facing error message
                preserve_old_topics = _has_other_subject_with_name(conn, subject_name, subject_id)
                _retarget_resource_topics(
                    conn, subject_id, subject_name, target_name, preserve_old_topics,
                )
                conn.execute("UPDATE resources SET subject = ?, subject_id = ? WHERE subject_id = ?", (target_name, target_id, subject_id))
                conn.execute("UPDATE courses SET subject = ?, subject_id = ? WHERE subject_id = ?", (target_name, target_id, subject_id))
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
                rows = conn.execute(
                    "SELECT filename, resource_type FROM resources WHERE subject_id = ?",
                    (subject_id,),
                ).fetchall()
                conn.execute("DELETE FROM scholar_downloads WHERE resource_id IN (SELECT id FROM resources WHERE subject_id = ?)", (subject_id,))
                conn.execute("DELETE FROM student_bookmarks WHERE resource_id IN (SELECT id FROM resources WHERE subject_id = ?)", (subject_id,))
                conn.execute("DELETE FROM resources WHERE subject_id = ?", (subject_id,))
                zim_ids = cleanup_zim_for_filenames(
                    conn, [r[0] for r in rows if r[1] == "kiwix" and r[0]],
                )
                remove_files_best_effort([os.path.join(UPLOAD_DIR, r[0]) for r in rows if r[0]])
                if not _has_other_subject_with_name(conn, subject_name, subject_id):
                    conn.execute(
                        "UPDATE flashcard_decks SET topic_id = NULL WHERE topic_id IN "
                        "(SELECT id FROM resource_topics WHERE subject = ?)",
                        (subject_name,),
                    )
                    conn.execute("DELETE FROM resource_topics WHERE subject = ?", (subject_name,))
                # Remove orphaned course directories for this subject
                course_ids = [r[0] for r in conn.execute("SELECT id FROM courses WHERE subject_id = ?", (subject_id,)).fetchall()]
                for cid in course_ids:
                    course_dir = os.path.join(UPLOAD_DIR, "courses", cid)
                    try:
                        shutil.rmtree(course_dir)
                    except FileNotFoundError:
                        pass
                conn.execute("DELETE FROM courses WHERE subject_id = ?", (subject_id,))

            conn.execute("DELETE FROM subjects WHERE id = ?", (subject_id,))
            conn.commit()
            return subject_name, target_name, zim_ids

        subject_name, target_name, zim_ids = await db_run(_delete_subject)
        for aid in zim_ids:
            invalidate_zim_cache(aid)
        invalidate_catalog_cache()
        await audit(action=Action.DELETE_SUBJECT, username=admin_user, resource_type="subject",
                    resource_id=subject_id, resource_name=subject_name,
                    context={"transferred_to": target_name})
        return {"status": "success"}
    except HTTPException:
        raise
    except OSError as error:
        raise HTTPException(status_code=500, detail="Could not delete resource files; retry the deletion.") from error
    except Exception as e:
        logging.error(f"delete_subject: {e}", exc_info=True)
        raise HTTPException(status_code=400, detail="Failed to delete subject.")  # i18n: user-facing error message


router.include_router(grades_router)

"""Resource upload, edit, soft-delete, and standalone quiz creation routes."""
import os
import uuid
import asyncio
import logging
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Request, Query
from app.database import UPLOAD_DIR, gen_composite_uid, resolve_subject_id
from app.audit import audit, Action
from app.async_db import db_fetch, db_fetch_one, db_run
from app.dependencies import verify_teacher, can_manage_resource
from app.models import UploadResponse, DeleteResourceResponse
from app.routers.resource_catalog import invalidate_catalog_cache
from app.routers.teacher_courses import _write_chunked
from app import video_compression

router = APIRouter()

# Shared upload allowlists (also imported by teacher_course_resources.py).
# No .svg/.html/.js: those render as executable content when served.
ALLOWED_EXTENSIONS = {
    '.pdf', '.doc', '.docx', '.ppt', '.pptx', '.xls', '.xlsx', '.odt', '.ods', '.odp',
    '.txt', '.rtf', '.csv', '.json',
    '.mp4', '.webm', '.mkv', '.avi', '.mov', '.flv',
    '.mp3', '.wav', '.ogg', '.m4a',
    '.jpg', '.jpeg', '.png', '.gif', '.webp', '.bmp',
    '.epub', '.zim',
}
# Course ZIPs can contain supplementary files outside the resource allowlist,
# but never files that execute when served from the public /files origin.
BLOCKED_ACTIVE_CONTENT_EXTENSIONS = {
    ".htm", ".html", ".xhtml", ".svg", ".svgz", ".js", ".mjs", ".cjs",
}
ALLOWED_RESOURCE_TYPES = {"textbook", "videos", "pyq", "notes", "pastPaper", "kiwix"}
ALLOWED_LANGUAGES = {"en", "hi", "kn", "fr"}
_TYPE_ALIASES = {"khan": "videos", "video": "videos", "textbooks": "textbook",
                 "past_paper": "pastPaper", "pastpaper": "pastPaper"}


def _validate_grade(conn, grade: str) -> None:
    """Validate that grade is 'General', 0..13, or an existing grades row."""
    grade_str = str(grade)
    if grade_str != "General" and not (grade_str.isdigit() and 0 <= int(grade_str) <= 13):
        if not conn.execute("SELECT name FROM grades WHERE name = ?", (grade_str,)).fetchone():
            raise HTTPException(status_code=400, detail=f"Grade '{grade_str}' is not valid.")  # i18n: user-facing validation message


@router.post("/teacher/upload", response_model=UploadResponse,
             summary="Upload a resource", tags=["Resources"],
             description="Uploads a resource file with metadata. Validates extension, subject, grade, language, type, and chapter ownership by subject; enforces duplicate detection unless force_upload is set.",
             responses={400: {"description": "Validation or upload failure"}, 401: {"description": "Unauthorized"}, 409: {"description": "Duplicate resource (use force_upload to override)"}, 499: {"description": "Client disconnected"}, 507: {"description": "Hub storage full"}})
async def upload_resource(title: str = Query(..., description="Display title"),  # noqa: PLR0913
                          type: str = Query(..., description="Resource type"),
                          subject: str = Query("General", description="Subject"),
                          grade: str = Query("General", description="Grade level"),
                          language: str = Query("en", description="Language code (ISO 639-1)"),
                          source: str = Query("Unknown", description="Originating institution"),
                          license: str = Query("Internal Only", description="License identifier"),
                          topic_id: str = Query("", description="Topic ID to assign"),
                          force_upload: bool = Query(False, description="Override duplicate check"),
                          file: UploadFile = File(...),
                          teacher_user: str = Depends(verify_teacher),
                          request: Request = None):
    """Upload a resource file with metadata and duplicate detection.

    Checks disk space (rejects if < 2 GB free), validates the subject exists,
    checks for duplicate title+subject+grade+language+type unless force_upload
    is set, writes the file in chunks, and registers the resource in the DB.

    Raises:
        HTTPException: 400 for validation errors, 409 for duplicates,
            413 if disk full, 499 on client disconnect.
    """
    _, _, free = await asyncio.to_thread(_check_disk_space)
    if free // (2**30) < 2:
        logging.error("Upload rejected: Hub storage critically low (< 2GB free).")
        raise HTTPException(status_code=507, detail="Hub storage is full. Please delete older files before uploading.")  # i18n: user-facing error message
    original_filename = file.filename or 'unnamed_file'
    ext = os.path.splitext(original_filename)[1].lower()
    if not ext or ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(status_code=400, detail=f"File type '{ext}' is not allowed. Allowed types: {', '.join(sorted(ALLOWED_EXTENSIONS))}")  # i18n: user-facing error message
    uuid_name = f"{uuid.uuid4().hex}{ext}"

    type = _TYPE_ALIASES.get(type.lower(), type)

    if len(title) > 120:
        raise HTTPException(status_code=400, detail="Title must be 120 characters or fewer.")  # i18n: user-facing validation message
    if language not in ALLOWED_LANGUAGES:
        raise HTTPException(status_code=400, detail=f"Language '{language}' is not supported.")  # i18n: user-facing validation message
    if type not in ALLOWED_RESOURCE_TYPES:
        raise HTTPException(status_code=400, detail=f"Resource type '{type}' is not supported.")  # i18n: user-facing validation message

    def _validate_subject_and_topic(conn):
        _validate_grade(conn, grade)
        subject_id = resolve_subject_id(conn, subject, grade)
        if not subject_id:
            raise HTTPException(status_code=400, detail=f"Subject '{subject}' not found in the system.")
        if topic_id:
            topic = conn.execute("SELECT subject FROM resource_topics WHERE id = ?", (topic_id,)).fetchone()
            if not topic or topic["subject"] != subject:
                raise HTTPException(status_code=400, detail="Topic does not belong to the selected subject.")
        return subject_id

    try:
        await db_run(_validate_subject_and_topic)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error

    if not force_upload:
        existing = await db_fetch_one("""SELECT id FROM resources
            WHERE title = ? AND subject = ? AND grade = ? AND language = ? AND resource_type = ? AND status NOT IN ('deprecated', 'deleted')""",
            (title, subject, grade, language, type))
        if existing:
            raise HTTPException(status_code=409, detail=f"Duplicate resource exists (id={existing[0]}). Use force_upload=true to override.")  # i18n: user-facing error message

    file_path = os.path.join(UPLOAD_DIR, uuid_name)
    try:
        await _write_chunked(file_path, file, 100 * 1024 * 1024)
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(status_code=400, detail="Upload failed")  # i18n: user-facing error message
    if request and await request.is_disconnected():
        try:
            await asyncio.to_thread(os.remove, file_path)
        except FileNotFoundError:
            pass
        raise HTTPException(status_code=499, detail="Client disconnected")  # i18n: user-facing error message
    def _insert_resource(conn):
        """Insert the approved resource row and return its composite id."""
        conn.execute("BEGIN IMMEDIATE")
        subject_id = _validate_subject_and_topic(conn)
        resource_id = gen_composite_uid(conn, grade, subject, 'RES')
        conn.execute("""INSERT INTO resources
            (id, title, subject, subject_id, grade, language, resource_type, filename, original_name, source, license, uploaded_by, status, topic_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'approved', ?)""",
            (resource_id, title, subject, subject_id, grade, language, type, uuid_name, original_filename, source, license, teacher_user, topic_id))
        conn.commit()
        return resource_id
    try:
        resource_id = await db_run(_insert_resource)
    except Exception as error:
        await asyncio.to_thread(os.remove, file_path)
        if isinstance(error, ValueError):
            raise HTTPException(status_code=400, detail=str(error)) from error
        raise
    invalidate_catalog_cache()
    await audit(action=Action.UPLOAD_RESOURCE, username=teacher_user, resource_type="resource",
                resource_id=resource_id, resource_name=title,
                context={"subject": subject, "grade": grade, "type": type})
    await video_compression.enqueue_if_enabled("resources", resource_id, file_path, uuid_name)
    return {"status": "success", "filename": uuid_name, "original_name": original_filename}


@router.put("/teacher/resources/{resource_id}", response_model=dict,
            summary="Edit a resource", tags=["Resources"],
            description="Updates resource metadata fields (title, subject, grade, type, language, topic_id). Subject must exist.",
            responses={400: {"description": "No valid fields or subject not found"}, 401: {"description": "Unauthorized"}, 404: {"description": "Resource not found"}})
async def update_resource(resource_id: str, data: dict, teacher_user: str = Depends(verify_teacher)):
    """Update resource metadata fields (title, subject, grade, type, language, topic_id).

    Only allowed fields are updated. Subject is validated against the DB.

    Raises:
        HTTPException: 400 if no valid fields or subject not found,
            404 if resource does not exist.
    """
    allowed = {"title", "subject", "grade", "type", "language", "topic_id"}
    fields = {
        k: ("" if k == "topic_id" and v is None else v)
        for k, v in data.items()
        if k in allowed and (v is not None or k == "topic_id")
    }
    if not fields:
        raise HTTPException(status_code=400, detail="No fields to update.")  # i18n: user-facing error message
    row = await db_fetch_one("SELECT id, uploaded_by FROM resources WHERE id = ?", (resource_id,))
    if not row:
        raise HTTPException(status_code=404, detail="Resource not found.")  # i18n: user-facing error message
    if not await can_manage_resource(teacher_user, row["uploaded_by"]):
        raise HTTPException(status_code=403, detail="You can only edit your own resources.")  # i18n: user-facing auth error
    update_fields = dict(fields)

    def _update_resource(conn):
        """Keep subject and topic references coherent in the same write."""
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT subject, subject_id, grade, topic_id FROM resources WHERE id = ?",
            (resource_id,),
        ).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Resource not found.")  # i18n: user-facing error message

        if "grade" in fields:
            _validate_grade(conn, fields["grade"])

        subject_name = fields.get("subject", row["subject"])
        if "subject" in fields or "grade" in fields:
            subject_id = resolve_subject_id(conn, subject_name, fields.get("grade", row["grade"]))
            if not subject_id:
                raise HTTPException(status_code=400, detail=f"Subject '{subject_name}' not found.")  # i18n: user-facing error message
            update_fields["subject_id"] = subject_id

        topic_id = update_fields.get("topic_id", row["topic_id"] or "")
        if topic_id:
            topic = conn.execute(
                "SELECT subject FROM resource_topics WHERE id = ?", (topic_id,),
            ).fetchone()
            if not topic or topic["subject"] != subject_name:
                if "topic_id" in update_fields:
                    raise HTTPException(status_code=400, detail="Topic does not belong to the selected subject.")  # i18n: user-facing validation message
                update_fields["topic_id"] = ""

        col_map = {
            "title": "title", "subject": "subject", "subject_id": "subject_id",
            "grade": "grade", "type": "resource_type", "language": "language",
            "topic_id": "topic_id",
        }
        set_parts = []
        params = []
        for key, value in update_fields.items():
            set_parts.append(f"{col_map[key]} = ?")
            params.append(value)
        params.append(resource_id)
        conn.execute(f"UPDATE resources SET {', '.join(set_parts)} WHERE id = ?", tuple(params))
        conn.commit()

    try:
        await db_run(_update_resource)
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    invalidate_catalog_cache()
    await audit(action=Action.UPDATE_RESOURCE, username=teacher_user, resource_type="resource",
                resource_id=resource_id, resource_name=fields.get("title", ""), changes=fields)
    return {"status": "ok"}


def _check_disk_space():
    """Return disk usage tuple (total, used, free) for the root partition."""
    import shutil as _shutil
    return _shutil.disk_usage("/")


@router.delete("/teacher/resources/{resource_id}", response_model=DeleteResourceResponse,
               summary="Delete a resource", tags=["Resources"],
               description="Soft-deletes a resource into the 30-day recycle bin; the file and row are purged by the hourly background task.",
               responses={400: {"description": "Delete failed"}, 401: {"description": "Unauthorized"}, 404: {"description": "Resource not found"}})
async def delete_resource(resource_id: str, teacher_user: str = Depends(verify_teacher)):
    """Move a resource to the recycle bin (soft delete).

    Sets status to ``deleted`` and records ``deleted_at``. The file, DB row,
    and related records stay untouched until the hourly purge hard-deletes
    them after 30 days. Student bookmark rows for this resource are removed
    immediately so restores stop offering a dead backup.

    Returns:
        Dict with status and action (``recycled``).

    Raises:
        HTTPException: 404 if resource not found, 400 on failure.
    """
    try:
        owner_row = await db_fetch_one("SELECT uploaded_by, filename, resource_type FROM resources WHERE id = ?", (resource_id,))
        if not owner_row:
            raise HTTPException(status_code=404, detail="Resource not found.")  # i18n: user-facing error message
        if not await can_manage_resource(teacher_user, owner_row["uploaded_by"]):
            raise HTTPException(status_code=403, detail="You can only delete your own resources.")  # i18n: user-facing auth error

        def _recycle(conn):
            """Mark the resource deleted with a timestamp; returns its title or None."""
            row = conn.execute("SELECT title FROM resources WHERE id = ?", (resource_id,)).fetchone()
            if not row:
                return None
            conn.execute("UPDATE resources SET status = 'deleted', deleted_at = datetime('now') WHERE id = ?", (resource_id,))
            conn.execute("DELETE FROM student_bookmarks WHERE resource_id = ?", (resource_id,))
            conn.commit()
            return row[0]

        db_title = await db_run(_recycle)
        if db_title is None:
            raise HTTPException(status_code=404, detail="Resource not found.")  # i18n: user-facing error message
        invalidate_catalog_cache()
        if owner_row["resource_type"] == "kiwix":
            from zim_handler import invalidate_zim_cache
            archives = await db_fetch("SELECT id FROM zim_archives WHERE filename = ?", (owner_row["filename"],))
            for archive in archives:
                invalidate_zim_cache(archive["id"])
        await audit(action=Action.DELETE_RESOURCE, username=teacher_user, resource_type="resource",
                    resource_id=resource_id, resource_name=db_title,
                    context={"soft_delete": True, "purge_days": 30})
        return {"status": "success", "action": "recycled"}
    except HTTPException:
        raise
    except Exception as e:
        logging.error(f"delete_resource: {e}")
        raise HTTPException(status_code=400, detail="Failed to delete resource")  # i18n: user-facing error message

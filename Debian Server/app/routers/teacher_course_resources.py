"""Teacher course resource management: upload, ZIP import/export."""
import os
import uuid
import asyncio
import sqlite3
import shutil
import zipfile
from datetime import datetime, timezone
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File, Query
from fastapi.responses import FileResponse
from app.database import DB_PATH, gen_composite_uid, resolve_subject_id
from app.audit import audit, Action
from app.async_db import db_fetch, db_fetch_one
from app.course_meta import bump_course_version
from app.dependencies import verify_teacher
from app import video_compression
from app.routers.resources import ALLOWED_EXTENSIONS, ALLOWED_RESOURCE_TYPES, _TYPE_ALIASES
from app.routers import course_zip
# Canonical type allowlist lives in resources.py (top-level import is cycle-free:
# resources.py imports only from teacher_courses.py, never from this module).
# Legacy web file buckets map onto learning types below in upload_course_resource.
_LEGACY_COURSE_BUCKETS = {"document": "textbook", "image": "textbook", "archive": "textbook"}
from app.routers.teacher_courses import (
    _resources_dir, _ensure_course_exists, _write_chunked,
)

router = APIRouter()


class _TemporaryFileResponse(FileResponse):
    """Remove an export even when its client disconnects mid-transfer."""

    async def __call__(self, scope, receive, send):
        try:
            await super().__call__(scope, receive, send)
        finally:
            await asyncio.shield(
                asyncio.to_thread(course_zip.remove_export_file, self.path)
            )


@router.post("/api/teacher/courses/{course_id}/upload-resource",
             summary="Upload a resource file to a course", tags=["Teacher Courses"],
             description="Uploads a single resource file to a course. Accepts multipart form data with an optional title and topic assignment.",
             response_model=dict,
             responses={200: {"description": "Uploaded course_resources row"}, 400: {"description": "Disallowed file type"}, 404: {"description": "Course not found"}})
async def upload_course_resource(  # noqa: PLR0913
    course_id: str,
    resource_type: str = Query(..., description="Resource type"),
    title: str = Query("", description="Display title"),
    topic_id: str = Query("", description="Topic ID to assign"),
    file: UploadFile = File(...),
    teacher_user: str = Depends(verify_teacher),
):
    """Upload a single resource file to a course.

    Writes the file in chunks to ``uploads/courses/{id}/resources/``, registers
    it in ``course_resources`` with the next position index, and optionally
    assigns it to a topic. The ``resource_type`` query value is normalized
    through the library alias map (``khan``/``video`` → ``videos``; legacy web
    buckets ``document``/``image``/``archive`` → ``textbook``) and anything
    outside the library allowlist (+ ``quiz``) is rejected with 400.

    Returns:
        The created course_resources row.
    """
    await _ensure_course_exists(course_id)
    norm_type = _TYPE_ALIASES.get(resource_type.lower(), resource_type)
    norm_type = _LEGACY_COURSE_BUCKETS.get(norm_type.lower(), norm_type)
    if norm_type not in ALLOWED_RESOURCE_TYPES and norm_type != "quiz":
        raise HTTPException(status_code=400, detail=f"Resource type '{resource_type}' is not supported.")  # i18n: user-facing validation message
    original_name = file.filename or "unnamed_file"
    ext = os.path.splitext(original_name)[1].lower()
    if not ext or ext not in ALLOWED_EXTENSIONS:
        raise HTTPException(status_code=400, detail=f"File type '{ext}' is not allowed.")  # i18n: user-facing error message
    resource_id = str(uuid.uuid4())
    saved_name = f"{resource_id}{ext}"
    dest_path = os.path.join(_resources_dir(course_id), saved_name)

    total_size = await _write_chunked(dest_path, file, 500 * 1024 * 1024)
    disp_title = title if title else original_name

    from app.async_db import db_exec
    await db_exec(
        """INSERT INTO course_resources (id, course_id, resource_type, title, original_name, filename, file_size, position, topic_id, updated_at)
           SELECT ?, ?, ?, ?, ?, ?, ?, COALESCE(MAX(position), -1) + 1, ?, datetime('now')
           FROM course_resources WHERE course_id = ?""",
        (resource_id, course_id, norm_type, disp_title, original_name, saved_name, total_size, topic_id, course_id)
    )
    await bump_course_version(course_id)
    await audit(action=Action.UPLOAD_COURSE_RESOURCE, username=teacher_user, resource_type="course_resource",
                resource_id=resource_id, resource_name=disp_title,
                context={"course_id": course_id, "file_size": total_size})
    await video_compression.enqueue_if_enabled("course_resources", resource_id, dest_path, saved_name)
    row = await db_fetch_one("SELECT * FROM course_resources WHERE id = ?", (resource_id,))
    return dict(row)


@router.post("/api/teacher/courses/{course_id}/upload-zip",
             summary="Import course content from a ZIP archive", tags=["Teacher Courses"],
             description="Imports resources, assets, and quizzes from a ZIP archive into an existing course. ZIP files are limited to 500 MiB compressed and expanded; an optional course.json is limited to 4 MiB.",
             response_model=dict,
             responses={200: {"description": "Extraction counts"}, 400: {"description": "Invalid or oversized ZIP"}, 404: {"description": "Course not found"}})
async def upload_course_zip(
    course_id: str,
    file: UploadFile = File(...),
    teacher_user: str = Depends(verify_teacher),
):
    """Import resources into an existing course from a ZIP archive.

    Expects ``resources/`` entries for files, ``assets/`` for supplementary
    files, ``quiz_*.json`` for quizzes, and an optional ``course.json``
    metadata manifest.  Processes everything in a background thread.

    Returns:
        Counts of resources created, quizzes found, and assets extracted.
    """
    await _ensure_course_exists(course_id)
    tmp_dir, archive_path = await course_zip.stage_zip(file)

    def _process():
        """Extract the ZIP in a worker thread, validating paths and writing rows."""
        conn_sql = None
        created_files = []
        created_dirs = []
        committed = False
        try:
            with zipfile.ZipFile(archive_path, "r") as zf:
                members = course_zip.inspect_zip(zf)

                conn_sql = sqlite3.connect(DB_PATH, timeout=5.0)
                conn_sql.row_factory = sqlite3.Row
                last_row = conn_sql.execute(
                    "SELECT COALESCE(MAX(position), -1) AS mp FROM course_resources WHERE course_id = ?",
                    (course_id,)
                ).fetchone()
                next_pos = (last_row["mp"] if last_row and last_row["mp"] is not None else -1) + 1

                resources_created = quizzes_found = assets_extracted = 0

                manifest_info = members.get("course.json")
                md = {}
                if manifest_info:
                    md = course_zip.read_manifest(zf, manifest_info)
                    cur_row = conn_sql.execute(
                        "SELECT title, description, subject, grade, language FROM courses WHERE id=?", (course_id,)
                    ).fetchone()
                    fallback = dict(cur_row) if cur_row else {}
                    new_subj = md.get("subject", fallback.get("subject", ""))
                    new_grade = md.get("grade", fallback.get("grade", 0))
                    subject_id = resolve_subject_id(conn_sql, new_subj, new_grade)
                    conn_sql.execute(
                        """UPDATE courses SET title=?, description=?, subject=?, subject_id=?, grade=?, language=?, updated_at=datetime('now')
                           WHERE id=?""",
                        (md.get("title", fallback.get("title", "")),
                         md.get("description", fallback.get("description", "")),
                         new_subj, subject_id, new_grade,
                         md.get("language", fallback.get("language", "en")), course_id)
                    )

                resources_created, quizzes_found, assets_extracted, _ = course_zip.extract_into_course(
                    conn_sql, zf, members, course_id, next_pos,
                    manifest=md, old_to_new_topic=course_zip.import_topics(conn_sql, course_id, md),
                    created_files=created_files, created_dirs=created_dirs)

                conn_sql.commit()
                committed = True
                return {"status": "ok", "resources_created": resources_created,
                        "quizzes_found": quizzes_found, "assets_extracted": assets_extracted}
        except zipfile.BadZipFile:
            raise course_zip.ZipImportError(400, "Invalid ZIP archive.")
        except course_zip.ZipImportError:
            raise
        except Exception as e:
            raise course_zip.ZipImportError(400, f"Failed to extract archive: {e}")
        finally:
            try:
                if conn_sql:
                    conn_sql.close()
            except Exception:
                pass
            if not committed:
                course_zip.cleanup_created_files(created_files, created_dirs)
            shutil.rmtree(tmp_dir, ignore_errors=True)

    try:
        result = await asyncio.to_thread(_process)
    except course_zip.ZipImportError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)
    await bump_course_version(course_id)
    await audit(action=Action.IMPORT_ZIP, username=teacher_user, resource_type="course",
                resource_id=course_id,
                context={"resources_created": result['resources_created'],
                         "quizzes_found": result['quizzes_found'],
                         "assets_extracted": result['assets_extracted']})
    return result


@router.post("/api/teacher/courses/import",
             summary="Create a course by importing a ZIP archive", tags=["Teacher Courses"],
             description="Creates a new course from a ZIP archive containing a course.json manifest plus resources, assets, and quizzes. ZIP files are limited to 500 MiB compressed and expanded; course.json is limited to 4 MiB.",
             response_model=dict,
             responses={201: {"description": "Course created from import"}, 400: {"description": "Invalid ZIP"}})
async def import_course_zip(
    file: UploadFile = File(...),
    teacher_user: str = Depends(verify_teacher),
):
    """Create a new course by importing a ZIP archive.

    The ZIP must contain a ``course.json`` manifest with title, description,
    subject, grade, language, and optionally topics/resources metadata.
    Creates the course row, extracts resources/assets/quizzes, and maps
    topic assignments from the manifest.

    Returns:
        201 with the new course_id and extraction counts.
    """
    tmp_dir, archive_path = await course_zip.stage_zip(file)

    def _process():
        """Create the course and extract the ZIP in a worker thread."""
        conn_sql = None
        created_files = []
        created_dirs = []
        committed = False
        try:
            with zipfile.ZipFile(archive_path, "r") as zf:
                members = course_zip.inspect_zip(zf)
                manifest_info = members.get("course.json")
                if not manifest_info:
                    raise course_zip.ZipImportError(400, "ZIP must contain course.json.")
                md = course_zip.read_manifest(zf, manifest_info)
                title = md.get("title", "Imported Course")
                description = md.get("description", "")
                subject = md.get("subject", "gen")
                grade = md.get("grade", 0)
                language = md.get("language", "en")
                now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

                conn_sql = sqlite3.connect(DB_PATH, timeout=5.0)
                conn_sql.row_factory = sqlite3.Row
                subject_id = resolve_subject_id(conn_sql, subject, grade)
                course_id = gen_composite_uid(conn_sql, grade, subject, 'CRS')
                conn_sql.execute(
                    """INSERT INTO courses (id, title, description, subject, subject_id, grade, language, teacher_username, created_at, updated_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (course_id, title, description, subject, subject_id, grade, language, teacher_user, now, now)
                )

                resources_created, quizzes_found, assets_extracted, _ = course_zip.extract_into_course(
                    conn_sql, zf, members, course_id, 0,
                    manifest=md, old_to_new_topic=course_zip.import_topics(conn_sql, course_id, md),
                    created_files=created_files, created_dirs=created_dirs)

                conn_sql.commit()
                committed = True
            return {"status": "ok", "course_id": course_id, "resources_created": resources_created,
                    "quizzes_found": quizzes_found, "assets_extracted": assets_extracted}
        except zipfile.BadZipFile:
            raise course_zip.ZipImportError(400, "Invalid ZIP archive.")
        except course_zip.ZipImportError:
            raise
        except Exception as e:
            raise course_zip.ZipImportError(400, f"Failed to extract archive: {e}")
        finally:
            try:
                if conn_sql:
                    conn_sql.close()
            except Exception:
                pass
            if not committed:
                course_zip.cleanup_created_files(created_files, created_dirs)
            shutil.rmtree(tmp_dir, ignore_errors=True)

    try:
        result = await asyncio.to_thread(_process)
    except course_zip.ZipImportError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)
    await audit(action=Action.IMPORT_ZIP, username=teacher_user, resource_type="course",
                resource_id=result['course_id'],
                context={"resources_created": result['resources_created'],
                         "quizzes_found": result['quizzes_found'],
                         "assets_extracted": result['assets_extracted']})
    return result


@router.get("/api/teacher/courses/{course_id}/export",
            summary="Export course as ZIP", tags=["Teacher Courses"],
            description="Streams the course as a ZIP archive with course.json manifest, resources, assets, and quizzes.",
            responses={200: {"description": "ZIP file download"}, 404: {"description": "Course not found"}})
async def export_course(course_id: str, teacher_user: str = Depends(verify_teacher)):
    """Export a course as a ZIP archive.

    Bundles ``course.json`` (full metadata + resources + topics manifest),
    all resource files under ``resources/``, assets under ``assets/``, and
    any ``quiz_*.json`` files.  Returns a streaming ZIP response.

    Raises:
        HTTPException: 404 if the course does not exist.
    """
    row = await _ensure_course_exists(course_id)
    resources = await db_fetch(
        "SELECT * FROM course_resources WHERE course_id = ? ORDER BY position ASC", (course_id,))
    topics = await db_fetch(
        "SELECT * FROM topics WHERE course_id = ? ORDER BY position ASC", (course_id,))
    zip_path, safe_title = await asyncio.to_thread(
        course_zip.build_export_zip, course_id, row, resources, topics,
    )

    return _TemporaryFileResponse(
        zip_path,
        media_type="application/zip",
        filename=f"{safe_title}.zip",
    )

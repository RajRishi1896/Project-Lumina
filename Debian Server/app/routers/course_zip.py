"""Bounded ZIP staging and extraction for teacher course imports."""
import asyncio
import json
import os
import re
import shutil
import tempfile
import uuid
import zipfile

from fastapi import HTTPException, UploadFile

from app.database import gen_uid
from app.course_meta import normalize_unlock_mode
from app.routers.resources import (
    ALLOWED_RESOURCE_TYPES,
    BLOCKED_ACTIVE_CONTENT_EXTENSIONS,
    _TYPE_ALIASES,
)
from app.routers.teacher_courses import COURSES_DIR, _course_to_response

MAX_ARCHIVE_BYTES = 500 * 1024 * 1024
MAX_EXPANDED_ZIP_BYTES = 500 * 1024 * 1024
MAX_MANIFEST_BYTES = 4 * 1024 * 1024
_COPY_CHUNK_BYTES = 64 * 1024


class ZipImportError(Exception):
    """Carry an HTTP status through the ZIP worker-thread boundary."""

    def __init__(self, status_code: int, detail: str):
        self.status_code = status_code
        self.detail = detail
        super().__init__(detail)


async def stage_zip(file: UploadFile):
    """Stage the compressed upload in bounded chunks; caller removes the dir."""
    tmp_dir = os.path.join(COURSES_DIR, f"tmp_{uuid.uuid4().hex}")
    await asyncio.to_thread(os.makedirs, tmp_dir, exist_ok=True)
    safe_filename = re.sub(r"[^A-Za-z0-9_.-]", "_", file.filename or "archive.zip")
    archive_path = os.path.join(tmp_dir, safe_filename)
    total_size = 0
    buffered = []
    buffered_bytes = 0

    def _append_chunk(payload):
        with open(archive_path, "ab") as staged:
            staged.write(payload)

    try:
        while True:
            chunk = await file.read(_COPY_CHUNK_BYTES)
            if not chunk:
                break
            total_size += len(chunk)
            if total_size > MAX_ARCHIVE_BYTES:
                raise HTTPException(status_code=400, detail="ZIP exceeds 500 MB limit.")
            buffered.append(chunk)
            buffered_bytes += len(chunk)
            if buffered_bytes >= 4 * 1024 * 1024:
                await asyncio.to_thread(_append_chunk, b"".join(buffered))
                buffered.clear()
                buffered_bytes = 0
        if buffered:
            await asyncio.to_thread(_append_chunk, b"".join(buffered))
    except BaseException:
        await asyncio.to_thread(shutil.rmtree, tmp_dir, ignore_errors=True)
        raise
    finally:
        await file.close()
    return tmp_dir, archive_path


def _safe_member_name(name: str, *, is_dir: bool) -> str:
    if not name or "\x00" in name or "\\" in name or name.startswith("/"):
        raise ZipImportError(400, "ZIP contains an invalid path.")
    if re.match(r"^[A-Za-z]:", name):
        raise ZipImportError(400, "ZIP contains an invalid path.")
    parts = name.split("/")
    if is_dir and parts[-1] == "":
        parts.pop()
    if not parts or any(part in ("", ".", "..") for part in parts):
        raise ZipImportError(400, "ZIP contains an invalid path.")
    return "/".join(parts)


def inspect_zip(zf: zipfile.ZipFile) -> dict[str, zipfile.ZipInfo]:
    """Validate all member paths and declared expanded size before writes."""
    members = {}
    expanded_bytes = 0
    for info in zf.infolist():
        name = _safe_member_name(info.filename, is_dir=info.is_dir())
        if name in members:
            raise ZipImportError(400, "ZIP contains duplicate paths.")
        members[name] = info
        if not info.is_dir():
            expanded_bytes += info.file_size
            if expanded_bytes > MAX_EXPANDED_ZIP_BYTES:
                raise ZipImportError(400, "ZIP expanded content exceeds 500 MB limit.")
        if name == "course.json" and info.file_size > MAX_MANIFEST_BYTES:
            raise ZipImportError(400, "Course manifest exceeds 4 MB limit.")
    return members


def read_manifest(zf: zipfile.ZipFile, info: zipfile.ZipInfo) -> dict:
    """Read the small bounded course manifest without expanding arbitrary data."""
    with zf.open(info) as source:
        payload = source.read(MAX_MANIFEST_BYTES + 1)
    if len(payload) > MAX_MANIFEST_BYTES:
        raise ZipImportError(400, "Course manifest exceeds 4 MB limit.")
    try:
        manifest = json.loads(payload)
    except (UnicodeDecodeError, ValueError) as exc:
        raise ZipImportError(400, "Invalid course manifest.") from exc
    if not isinstance(manifest, dict):
        raise ZipImportError(400, "Invalid course manifest.")
    for field in ("topics", "resources"):
        items = manifest.get(field, [])
        if not isinstance(items, list) or any(not isinstance(item, dict) for item in items):
            raise ZipImportError(400, f"Invalid course manifest {field}.")
    return manifest


def import_topics(conn_sql, course_id, manifest):
    """Remap topic identities while preserving their learning order and policy."""
    next_position = conn_sql.execute(
        "SELECT COALESCE(MAX(position), -1) + 1 FROM topics WHERE course_id = ?",
        (course_id,),
    ).fetchone()[0]
    topic_ids = {}
    for topic in sorted(manifest.get("topics", []), key=lambda item: item.get("position", 0)):
        topic_id = gen_uid("TPC")
        conn_sql.execute(
            "INSERT INTO topics (id, course_id, title, description, position, unlock_mode) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (topic_id, course_id, topic.get("title", ""), topic.get("description", ""),
             next_position, normalize_unlock_mode(topic.get("unlock_mode"))),
        )
        topic_ids[topic["id"]] = topic_id
        next_position += 1
    return topic_ids


def _prepare_parent(path: str, created_dirs: list[str]):
    missing = []
    parent = os.path.dirname(path)
    while parent and not os.path.exists(parent):
        missing.append(parent)
        next_parent = os.path.dirname(parent)
        if next_parent == parent:
            break
        parent = next_parent
    os.makedirs(os.path.dirname(path), exist_ok=True)
    created_dirs.extend(reversed(missing))


def _copy_member(zf, info, dest, created_files, created_dirs, expanded):  # noqa: PLR0913
    _prepare_parent(dest, created_dirs)
    try:
        with zf.open(info) as source, open(dest, "xb") as target:
            created_files.append(dest)
            while True:
                chunk = source.read(_COPY_CHUNK_BYTES)
                if not chunk:
                    break
                expanded[0] += len(chunk)
                if expanded[0] > MAX_EXPANDED_ZIP_BYTES:
                    raise ZipImportError(400, "ZIP expanded content exceeds 500 MB limit.")
                target.write(chunk)
    except FileExistsError as exc:
        raise ZipImportError(400, "ZIP would overwrite an existing course file.") from exc


def extract_into_course(conn_sql, zf, members, course_id, next_pos,  # noqa: PLR0913
                        manifest=None, old_to_new_topic=None,
                        created_files=None, created_dirs=None):
    """Stream ZIP members into course storage and insert resource rows."""
    res_dir = os.path.join(COURSES_DIR, course_id, "resources")
    ast_dir = os.path.join(COURSES_DIR, course_id, "assets")
    manifest = manifest or {}
    metadata = {r.get("filename") or r.get("original_name"): r
                for r in manifest.get("resources", [])}
    old_to_new_topic = old_to_new_topic or {}
    created_files = created_files if created_files is not None else []
    created_dirs = created_dirs if created_dirs is not None else []
    expanded = [0]
    resources_created = quizzes_found = assets_extracted = 0

    ordered_members = sorted(members.items(), key=lambda item:
        metadata.get(item[0].rsplit("/", 1)[-1], {}).get("position", len(members)))
    for name, info in ordered_members:
        if info.is_dir() or name == "course.json":
            continue
        if os.path.splitext(name)[1].lower() in BLOCKED_ACTIVE_CONTENT_EXTENSIONS:
            raise ZipImportError(400, "ZIP contains an unsupported active-content file.")
        if name.startswith("assets/"):
            dest = os.path.join(ast_dir, *name[len("assets/"):].split("/"))
            _copy_member(zf, info, dest, created_files, created_dirs, expanded)
            assets_extracted += 1
            continue
        if name in ("cover.png", "cover.jpg", "cover.webp"):
            existing_cover = conn_sql.execute(
                "SELECT cover_image FROM courses WHERE id = ?", (course_id,),
            ).fetchone()[0]
            if not existing_cover:
                dest = os.path.join(COURSES_DIR, course_id, name)
                _copy_member(zf, info, dest, created_files, created_dirs, expanded)
                conn_sql.execute("UPDATE courses SET cover_image = ? WHERE id = ?",
                                 (f"courses/{course_id}/{name}", course_id))
            continue
        is_quiz = name.startswith("quiz_") and name.endswith(".json")
        if name.startswith("resources/") or is_quiz:
            original_name = name.rsplit("/", 1)[-1]
            resource = metadata.get(original_name, {})
            rid = str(uuid.uuid4())
            _, ext = os.path.splitext(original_name)
            saved_name = f"quiz_{rid}.json" if is_quiz else f"{rid}{ext}"
            dest = os.path.join(COURSES_DIR, course_id, saved_name) if is_quiz else os.path.join(res_dir, saved_name)
            size_before = expanded[0]
            _copy_member(zf, info, dest, created_files, created_dirs, expanded)
            file_size = expanded[0] - size_before
            inferred_type = "quiz" if is_quiz else ("videos" if ext.lower() in (
                ".mp4", ".webm", ".avi", ".mkv", ".mov", ".flv",
            ) else "textbook")
            resource_type = resource.get("resource_type", inferred_type)
            resource_type = _TYPE_ALIASES.get(resource_type, resource_type)
            if resource_type not in ALLOWED_RESOURCE_TYPES | {"quiz"}:
                raise ZipImportError(400, "Unsupported course resource type.")
            topic_fk = old_to_new_topic.get(resource.get("topic_id", ""), "")
            conn_sql.execute(
                """INSERT INTO course_resources
                   (id, course_id, resource_type, title, original_name, filename, file_size, position, topic_id, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, datetime('now'))""",
                (rid, course_id, resource_type, resource.get("title", original_name),
                 resource.get("original_name", original_name),
                 saved_name, file_size, next_pos, topic_fk),
            )
            next_pos += 1
            quizzes_found += int(is_quiz)
            resources_created += int(not is_quiz)

    return resources_created, quizzes_found, assets_extracted, next_pos


def cleanup_created_files(files: list[str], directories: list[str]):
    """Remove only paths this import created after a database rollback."""
    for path in reversed(files):
        try:
            os.remove(path)
        except OSError:
            pass
    for path in reversed(directories):
        try:
            os.rmdir(path)
        except OSError:
            pass


def build_export_zip(course_id: str, row, resources, topics):
    """Build an export archive on disk without holding file payloads in RAM."""
    fd, zip_path = tempfile.mkstemp(
        prefix=f"lumina-course-export-{course_id}-", suffix=".zip",
    )
    os.close(fd)
    course_dir = os.path.join(COURSES_DIR, course_id)
    assets_path = os.path.join(course_dir, "assets")
    try:
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
            manifest = _course_to_response(row)
            manifest["resources"] = [dict(resource) for resource in resources]
            manifest["topics"] = [dict(topic) for topic in topics]
            zf.writestr("course.json", json.dumps(manifest, indent=2, default=str))
            if os.path.isdir(course_dir):
                cover_name = os.path.basename(row["cover_image"] or "")
                if cover_name in ("cover.png", "cover.jpg", "cover.webp"):
                    cover_path = os.path.join(course_dir, cover_name)
                    if os.path.isfile(cover_path):
                        zf.write(cover_path, cover_name)
                for resource in resources:
                    is_quiz = resource["resource_type"] == "quiz"
                    filename = resource["filename"]
                    relative = filename if is_quiz else f"resources/{filename}"
                    path = os.path.join(course_dir, relative)
                    if os.path.isfile(path):
                        zf.write(path, relative)
                if os.path.isdir(assets_path):
                    for root, _, files in os.walk(assets_path):
                        for filename in files:
                            path = os.path.join(root, filename)
                            zf.write(path, os.path.relpath(path, course_dir))
        safe_title = re.sub(r"[^A-Za-z0-9_-]", "_", row["title"])
        return zip_path, safe_title
    except BaseException:
        remove_export_file(zip_path)
        raise


def remove_export_file(path):
    """Remove a completed or failed temporary course export."""
    try:
        os.remove(path)
    except FileNotFoundError:
        pass

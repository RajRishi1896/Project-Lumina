"""ZIM archive upload and processing.

Upload flow:
    1. Receive ZIM via HTTP upload
    2. Move to uploads/{archive_id}.zim
    3. Index article titles in zim_articles (for search)

No HTML extraction to disk. Articles are served lazily from the ZIM binary
via zim_handler.get_zim_page().
"""
import os
import re
import uuid
import shutil
import asyncio
from fastapi import APIRouter, Depends, Form, HTTPException, UploadFile, File, Request
from app.database import UPLOAD_DIR
from app.async_db import db_exec, db_fetch
from app.dependencies import verify_teacher
from zim_handler import invalidate_zim_cache, ZIM_THUMBS_DIR
from app.audit import audit, Action
from app.routers.zim_indexing import _process_zim_archive, _reindex_zim_articles

router = APIRouter()

_MIN_FREE_GB = 2


def _check_zim_magic(path: str) -> bool:
    """Return True when the file starts with the ZIM magic bytes (ZIM\\x00)."""
    try:
        with open(path, "rb") as f:
            return f.read(4) == b'ZIM\x00'
    except Exception:
        return False


@router.post("/teacher/upload-zim", response_model=dict,
             summary="Upload ZIM archive", tags=["Resources"],
             description="Uploads and indexes a ZIM archive. Articles are indexed for search but HTML is served lazily from the ZIM binary; nothing is extracted to disk.",
             responses={400: {"description": "Missing filename or processing failed"}, 401: {"description": "Unauthorized"}, 413: {"description": "Upload too large"}, 499: {"description": "Client disconnected"}, 507: {"description": "Insufficient disk space"}})
async def upload_zim(file: UploadFile = File(...), title: str = Form(""), teacher_user: str = Depends(verify_teacher), request: Request = None):
    """Upload and index a ZIM archive.

    Articles are indexed in the database for search, but HTML content is
    NOT extracted to disk. Articles are served lazily from the ZIM binary.

    Returns:
        Dict with status and article count.
    """
    _, used, free = await asyncio.to_thread(shutil.disk_usage, "/")
    if free // (2**30) < _MIN_FREE_GB:
        raise HTTPException(status_code=507, detail=f"Insufficient storage. Need at least {_MIN_FREE_GB} GB free.")
    if not file.filename:
        raise HTTPException(status_code=400, detail="Uploaded file has no filename.")

    tmp_dir = os.path.join(UPLOAD_DIR, f"tmp_{uuid.uuid4().hex}")
    safe_filename = re.sub(r'[^A-Za-z0-9_.-]', '_', file.filename or 'archive.zim')
    archive_path = os.path.join(tmp_dir, safe_filename)
    part_path = f"{archive_path}.part"
    await asyncio.to_thread(os.makedirs, tmp_dir, exist_ok=True)

    chunk_size = 64 * 1024
    total_size = 0
    max_size = free - (_MIN_FREE_GB * 1024 * 1024 * 1024)

    def _flush_chunks(chunks):
        """Append a batch of in-memory chunks to the .part file in one open/write/close cycle."""
        with open(part_path, "ab") as f:
            for c in chunks:
                f.write(c)

    buf = []
    while True:
        chunk = await file.read(chunk_size)
        if not chunk:
            break
        buf.append(chunk)
        total_size += len(chunk)
        if total_size > max_size:
            await asyncio.to_thread(shutil.rmtree, tmp_dir, True)
            raise HTTPException(status_code=413, detail=f"Upload too large.")
        if len(buf) >= 64:
            await asyncio.to_thread(_flush_chunks, buf)
            buf = []
    if buf:
        await asyncio.to_thread(_flush_chunks, buf)
    if request and await request.is_disconnected():
        raise HTTPException(status_code=499, detail="Client disconnected")

    await asyncio.to_thread(os.rename, part_path, archive_path)

    try:
        result = await asyncio.to_thread(_process_zim_archive, archive_path, safe_filename, teacher_user, tmp_dir, title, file.filename)
        await audit(action=Action.UPLOAD_ZIM, username=teacher_user, resource_type="zim_archive",
                    resource_name=file.filename, context={"article_count": result["article_count"]})
        return {"status": "success", "article_count": result["article_count"], "archive_id": result["archive_id"]}
    finally:
        await asyncio.to_thread(shutil.rmtree, tmp_dir, True)


@router.post("/teacher/import-local-zim", response_model=dict,
             summary="Import a ZIM file already on disk", tags=["Resources"],
             description="Imports and indexes a .zim file that already exists in uploads/; avoids uploading large archives over HTTP.",
             responses={400: {"description": "Not a valid ZIM archive or processing failed"}, 401: {"description": "Unauthorized"}, 404: {"description": "File not found in uploads/"}})
async def import_local_zim(
    filename: str,
    teacher_user: str = Depends(verify_teacher),
):
    """Import a ZIM file that's already on the server filesystem.

    The file must be in the uploads/ directory. This avoids uploading
    100GB+ files through HTTP.
    """
    safe_filename = re.sub(r'[^A-Za-z0-9_.-]', '_', filename)
    archive_path = os.path.join(UPLOAD_DIR, safe_filename)
    if not await asyncio.to_thread(os.path.isfile, archive_path):
        raise HTTPException(status_code=404, detail=f"File not found: {safe_filename}")

    if not await asyncio.to_thread(_check_zim_magic, archive_path):
        raise HTTPException(status_code=400, detail="Not a valid ZIM archive.")

    result = await asyncio.to_thread(_process_zim_archive, archive_path, safe_filename, teacher_user, UPLOAD_DIR)
    await audit(action=Action.UPLOAD_ZIM, username=teacher_user, resource_type="zim_archive",
                resource_name=safe_filename, context={"article_count": result["article_count"]})
    return {"status": "success", "article_count": result["article_count"], "archive_id": result["archive_id"]}


@router.post("/teacher/reindex-zim", response_model=dict,
             summary="Re-index articles for an already-registered ZIM archive", tags=["Resources"],
             description="Rebuilds the zim_articles index and FTS5 table for an archive whose articles are missing (e.g. after a manual DB insert or a lost FTS index).",
             responses={401: {"description": "Unauthorized"}, 404: {"description": "Archive or ZIM file not found"}})
async def reindex_zim(
    archive_id: str = Form(...),
    teacher_user: str = Depends(verify_teacher),
):
    """Re-index articles from a ZIM file that's already in zim_archives.

    Use this when articles weren't indexed (e.g. manual DB insert) or when
    the FTS5 index was lost. The ZIM file must already exist on disk.
    """
    archive = await db_fetch("SELECT id, filename, zim_path, title FROM zim_archives WHERE id = ?", (archive_id,))
    if not archive:
        raise HTTPException(status_code=404, detail="Archive not found.")
    arch = dict(archive[0])
    zim_path = arch.get("zim_path", "")
    if not zim_path or not await asyncio.to_thread(os.path.isfile, zim_path):
        raise HTTPException(status_code=404, detail="ZIM file not found on disk.")

    result = await asyncio.to_thread(_reindex_zim_articles, zim_path, archive_id, arch.get("title", ""))
    return {"status": "success", "article_count": result["article_count"]}


@router.get("/teacher/server-zim-files", response_model=list[dict],
            summary="List ZIM files on disk not yet indexed", tags=["Resources"],
            description="Scans uploads/ for .zim files and reports each one's size, indexed status, and archive id.",
            responses={401: {"description": "Unauthorized"}})
async def list_server_zim_files(teacher_user: str = Depends(verify_teacher)):
    """Scan uploads/ for .zim files and show which ones are already indexed."""
    existing = await db_fetch("SELECT id, filename FROM zim_archives")
    indexed = {r["filename"] for r in existing}

    def _scan_dir():
        out = []
        for f in os.listdir(UPLOAD_DIR):
            if not f.lower().endswith(".zim"):
                continue
            try:
                out.append((f, os.path.getsize(os.path.join(UPLOAD_DIR, f))))
            except OSError:
                out.append((f, 0))
        return out

    files = []
    for f, size in await asyncio.to_thread(_scan_dir):
        files.append({
            "filename": f,
            "size_bytes": size,
            "indexed": f in indexed,
            "archive_id": next((r["id"] for r in existing if r["filename"] == f), None),
        })

    files.sort(key=lambda x: (-x["indexed"], x["filename"].lower()))
    return files


@router.delete("/teacher/zim/{archive_id}", response_model=dict,
               summary="Delete a ZIM archive", tags=["Resources"],
               description="Deletes a ZIM archive: its articles, thumbnails, kiwix resource row, the .zim file on disk, and the ZIM cache entry.",
               responses={401: {"description": "Unauthorized"}, 404: {"description": "Archive not found"}})
async def delete_zim_archive(archive_id: str, teacher_user: str = Depends(verify_teacher)):
    """Delete a ZIM archive and all its indexed data."""
    archive = await db_fetch("SELECT * FROM zim_archives WHERE id = ?", (archive_id,))
    if not archive:
        raise HTTPException(status_code=404, detail="Archive not found.")
    archive = dict(archive[0])

    thumbs_dir = ZIM_THUMBS_DIR

    def _remove_scoped_thumbs_and_find_legacy():
        legacy_ids = []
        try:
            with os.scandir(thumbs_dir) as entries:
                for entry in entries:
                    if not entry.is_file(follow_symlinks=False) or not entry.name.endswith(".png"):
                        continue
                    if entry.name.startswith(f"{archive_id}_"):
                        try:
                            os.remove(entry.path)
                        except FileNotFoundError:
                            pass
                    elif "_" not in entry.name:
                        legacy_ids.append(entry.name[:-4])
        except FileNotFoundError:
            pass
        return legacy_ids

    # Older clients shared article-id-only thumbnails, so remove those only
    # when this archive owns the ID and no other archive still references it.
    legacy_ids = await asyncio.to_thread(_remove_scoped_thumbs_and_find_legacy)
    for offset in range(0, len(legacy_ids), 400):
        batch = legacy_ids[offset:offset + 400]
        placeholders = ",".join("?" for _ in batch)
        rows = await db_fetch(
            f"SELECT article_id, archive_id FROM zim_articles WHERE article_id IN ({placeholders})",
            tuple(batch),
        )
        target_ids = set()
        shared_ids = set()
        for row in rows:
            if row["archive_id"] == archive_id:
                target_ids.add(row["article_id"])
            else:
                shared_ids.add(row["article_id"])
        removable = target_ids - shared_ids
        if removable:
            paths = [os.path.join(thumbs_dir, f"{article_id}.png") for article_id in removable]

            def _remove_legacy_paths():
                for path in paths:
                    try:
                        os.remove(path)
                    except FileNotFoundError:
                        pass

            await asyncio.to_thread(_remove_legacy_paths)

    await db_exec("DELETE FROM zim_articles WHERE archive_id = ?", (archive_id,))
    await db_exec("DELETE FROM zim_archives WHERE id = ?", (archive_id,))
    await db_exec("DELETE FROM resources WHERE resource_type = 'kiwix' AND filename = ?", (archive["filename"],))
    from app.routers.resources import invalidate_catalog_cache
    invalidate_catalog_cache()

    # Delete the ZIM file from disk
    zim_path = archive.get("zim_path", "")
    if zim_path and await asyncio.to_thread(os.path.isfile, zim_path):
        await asyncio.to_thread(os.remove, zim_path)

    invalidate_zim_cache(archive_id)
    await audit(action=Action.DELETE_ZIM, username=teacher_user, resource_type="zim_archive",
                resource_id=archive_id, resource_name=archive.get("title", ""))
    return {"status": "success"}

"""Queued video compression for uploaded videos.

The admin setting ``video_compression`` turns this on. When enabled, a video
upload is saved first so the request completes quickly, then one sequential
worker transcodes it with ffmpeg to 720p H.264/AAC MP4. The compressed file
replaces the original only when it is smaller; failed or larger transcodes
leave the original untouched.
"""

from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import uuid
from dataclasses import dataclass

from app import database as _database
from app.async_db import db_exec, db_fetch, db_fetch_one, db_run

VIDEO_EXTENSIONS = {".mp4", ".webm", ".mkv", ".avi", ".mov", ".flv"}
SETTING_KEY = "video_compression"
DEFAULT_TIMEOUT_SECONDS = 3600
_TABLES = {"resources", "course_resources"}
_VIDEO_FILTER = (
    "scale='min(1280,iw)':'min(720,ih)':force_original_aspect_ratio=decrease,"
    "scale=trunc(iw/2)*2:trunc(ih/2)*2"
)
logger = logging.getLogger("lumina.video_compression")


@dataclass(frozen=True)
class VideoJob:
    """One uploaded video awaiting background compression."""

    table: str
    resource_id: str
    file_path: str
    filename: str


_queue: asyncio.Queue[VideoJob] | None = None
_worker_task: asyncio.Task | None = None
_pending: set[tuple[str, str]] = set()


def is_video_file(filename: str) -> bool:
    """Whether a filename has a supported video extension."""
    return os.path.splitext(filename or "")[1].lower() in VIDEO_EXTENSIONS


def _timeout_seconds() -> int:
    """Timeout for one ffmpeg run, overridable for tests and small hubs."""
    try:
        return max(30, int(os.environ.get("LUMINA_VIDEO_COMPRESS_TIMEOUT", str(DEFAULT_TIMEOUT_SECONDS))))
    except ValueError:
        return DEFAULT_TIMEOUT_SECONDS


async def is_enabled() -> bool:
    """Whether the admin enabled automatic video compression."""
    row = await db_fetch_one("SELECT value FROM settings WHERE key = ?", (SETTING_KEY,))
    return bool(row and str(row[0]).strip().lower() in ("1", "true", "on", "yes"))


async def set_enabled(enabled: bool) -> None:
    """Persist the admin video compression setting."""
    await db_exec(
        "INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)",
        (SETTING_KEY, "1" if enabled else "0"),
    )


def _transcode_file(source: str, destination: str, timeout: int) -> tuple[bool, str]:
    """Run ffmpeg to produce a 720p H.264/AAC MP4; if output is larger, discard it in the caller."""
    command = [
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-i", source,
        "-vf", _VIDEO_FILTER,
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "28",
        "-c:a", "aac", "-b:a", "96k",
        "-movflags", "+faststart",
        destination,
    ]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        return False, "ffmpeg is not installed"
    except subprocess.TimeoutExpired:
        return False, f"ffmpeg timed out after {timeout}s"
    except (OSError, subprocess.SubprocessError) as error:
        return False, str(error)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()[:500]
        return False, detail or f"ffmpeg exited {result.returncode}"
    return True, ""


def _remove_cached_media(resource_id: str) -> None:
    """Drop cached thumbnail and preview sprite after the file changed."""
    for suffix in (f"{resource_id}.png", f"{resource_id}_previews.jpg"):
        try:
            os.remove(os.path.join(_database.THUMBNAILS_DIR, suffix))
        except OSError:
            pass


async def _update_db_file(table: str, resource_id: str, filename: str | None, size: int) -> int:
    """Update filename/file_size in the owning table and return rows changed."""
    if table not in _TABLES:
        return 0

    def _update(conn):
        if filename is None:
            cur = conn.execute(
                f"UPDATE {table} SET file_size = ?, video_compression_done = 1 WHERE id = ?",
                (size, resource_id),
            )
        else:
            cur = conn.execute(
                f"UPDATE {table} SET filename = ?, file_size = ?, video_compression_done = 1 WHERE id = ?",
                (filename, size, resource_id),
            )
        conn.commit()
        return cur.rowcount

    return await db_run(_update)


async def _mark_compression_done(table: str, resource_id: str) -> None:
    """Mark a successful transcode that was not smaller so bulk runs skip it."""
    if table not in _TABLES:
        return

    def _update(conn):
        conn.execute(
            f"UPDATE {table} SET video_compression_done = 1 WHERE id = ?",
            (resource_id,),
        )
        conn.commit()

    await db_run(_update)


def _remove_if_exists(path: str) -> None:
    """Delete a temporary file if it still exists."""
    try:
        os.remove(path)
    except OSError:
        pass


async def process_job(job: VideoJob, *, timeout: int | None = None) -> bool:
    """Compress one video job and atomically replace the stored file when smaller.

    Returns True only when the compressed file was installed.
    """
    if job.table not in _TABLES or not is_video_file(job.filename):
        return False
    if not await asyncio.to_thread(os.path.isfile, job.file_path):
        logger.warning("Video compression skipped; file missing for %s", job.resource_id)
        return False
    directory = os.path.dirname(job.file_path)
    stem = os.path.splitext(job.filename)[0]
    temp_path = os.path.join(directory, f".{stem}.compress-{uuid.uuid4().hex[:8]}.mp4")
    effective_timeout = timeout if timeout is not None else _timeout_seconds()
    old_size = await asyncio.to_thread(os.path.getsize, job.file_path)
    try:
        ok, error = await asyncio.to_thread(
            _transcode_file, job.file_path, temp_path, effective_timeout
        )
        if not ok or not await asyncio.to_thread(os.path.isfile, temp_path):
            logger.warning(
                "Video compression failed for %s (%s): %s",
                job.resource_id, job.filename, error or "no output file",
            )
            return False
        new_size = await asyncio.to_thread(os.path.getsize, temp_path)
        if new_size <= 0 or new_size >= old_size:
            logger.info(
                "Video compression skipped for %s: not smaller (%d -> %d bytes)",
                job.resource_id, old_size, new_size,
            )
            try:
                await _mark_compression_done(job.table, job.resource_id)
            except Exception:
                logger.exception("Could not mark compressed video %s", job.resource_id)
            return False

        ext = os.path.splitext(job.filename)[1].lower()
        if ext == ".mp4":
            await asyncio.to_thread(os.replace, temp_path, job.file_path)
            updated = await _update_db_file(job.table, job.resource_id, None, new_size)
            if not updated:
                # Resource was deleted while transcoding; the same path stays valid.
                logger.info("Video compressed for removed resource %s", job.resource_id)
            new_filename = job.filename
        else:
            new_filename = f"{stem}.mp4"
            final_path = os.path.join(directory, new_filename)
            if await asyncio.to_thread(os.path.exists, final_path):
                logger.warning("Video compression skipped; target exists for %s", job.resource_id)
                return False
            await asyncio.to_thread(os.replace, temp_path, final_path)
            updated = await _update_db_file(job.table, job.resource_id, new_filename, new_size)
            if not updated:
                # The row vanished mid-compression; keep the original file intact.
                try:
                    await asyncio.to_thread(os.remove, final_path)
                except OSError:
                    pass
                logger.info("Video compression discarded for removed resource %s", job.resource_id)
                return False
            try:
                await asyncio.to_thread(os.remove, job.file_path)
            except OSError:
                logger.warning("Could not remove original video file %s", job.file_path)

        await asyncio.to_thread(_remove_cached_media, job.resource_id)
        from app.routers.resource_catalog import invalidate_catalog_cache

        invalidate_catalog_cache()
        logger.info(
            "Compressed video %s -> %s: %d -> %d bytes (%.0f%% smaller)",
            job.resource_id, new_filename, old_size, new_size,
            100.0 * (old_size - new_size) / old_size,
        )
        return True
    except Exception:
        logger.exception("Video compression crashed for %s", job.resource_id)
        return False
    finally:
        await asyncio.to_thread(_remove_if_exists, temp_path)


async def _worker_loop() -> None:
    """Process queued compression jobs one at a time."""
    assert _queue is not None
    while True:
        job = await _queue.get()
        try:
            await process_job(job)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Video compression job failed for %s", job.resource_id)
        finally:
            _pending.discard((job.table, job.resource_id))
            _queue.task_done()


def start_worker() -> asyncio.Task:
    """Start the single background compression worker if it is not running."""
    global _queue, _worker_task
    if _worker_task is None or _worker_task.done():
        _queue = asyncio.Queue()
        _worker_task = asyncio.create_task(_worker_loop(), name="lumina-video-compression")
    return _worker_task


async def stop_worker() -> None:
    """Cancel the compression worker and clear its queue reference."""
    global _worker_task, _queue
    task = _worker_task
    _worker_task = None
    _queue = None
    _pending.clear()
    if task is not None:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def enqueue(job: VideoJob) -> None:
    """Queue a video job, starting the worker on demand; deduplicates pending jobs."""
    key = (job.table, job.resource_id)
    if key in _pending:
        return
    if _worker_task is None or _worker_task.done() or _queue is None:
        start_worker()
    assert _queue is not None
    _pending.add(key)
    await _queue.put(job)


async def enqueue_existing() -> dict[str, int]:
    """Queue every stored video that has not been compressed yet."""
    upload_dir = _database.UPLOAD_DIR
    resource_rows = await db_fetch(
        "SELECT id, filename FROM resources "
        "WHERE filename IS NOT NULL AND filename != '' "
        "AND COALESCE(status, 'approved') != 'deleted' "
        "AND COALESCE(video_compression_done, 0) = 0"
    )
    course_rows = await db_fetch(
        "SELECT id, course_id, filename FROM course_resources "
        "WHERE filename IS NOT NULL AND filename != '' "
        "AND COALESCE(video_compression_done, 0) = 0"
    )
    candidates: list[VideoJob] = []
    for row in resource_rows:
        if is_video_file(row["filename"]):
            candidates.append(VideoJob(
                "resources", row["id"],
                os.path.join(upload_dir, row["filename"]), row["filename"],
            ))
    for row in course_rows:
        if is_video_file(row["filename"]):
            candidates.append(VideoJob(
                "course_resources", row["id"],
                os.path.join(upload_dir, "courses", str(row["course_id"]),
                             "resources", row["filename"]),
                row["filename"],
            ))
    existing = await asyncio.to_thread(
        lambda jobs: [job for job in jobs if os.path.isfile(job.file_path)],
        candidates,
    )
    queued = 0
    for job in existing:
        if (job.table, job.resource_id) in _pending:
            continue
        await enqueue(job)
        queued += 1
    return {"queued": queued}


async def enqueue_if_enabled(table: str, resource_id: str, file_path: str, filename: str) -> bool:
    """Queue a video only when the setting is on and the file is a video."""
    if not is_video_file(filename):
        return False
    try:
        if not await is_enabled():
            return False
        await enqueue(VideoJob(table, resource_id, file_path, filename))
        return True
    except Exception:
        logger.exception("Could not queue video compression for %s", resource_id)
        return False

"""Recycle-bin purge for soft-deleted resources.

Runs in the DB thread pool via async_db; file I/O via asyncio.to_thread.
"""
import os
import asyncio
import logging
from app.async_db import db_run
from app.database import UPLOAD_DIR, THUMBNAILS_DIR
from zim_handler import invalidate_zim_cache


def remove_files_best_effort(paths: list[str]) -> None:
    """Remove files if present, ignoring missing files."""
    for path in paths:
        if not path:
            continue
        try:
            os.remove(path)
        except FileNotFoundError:
            pass


def cleanup_zim_for_filenames(conn, filenames: list[str]) -> list[str]:
    """Delete ZIM archive/article rows for unreferenced kiwix filenames."""
    archive_ids: list[str] = []
    for fname in {f for f in filenames if f}:
        still_used = conn.execute(
            "SELECT 1 FROM resources WHERE filename = ? AND resource_type = 'kiwix' LIMIT 1",
            (fname,),
        ).fetchone()
        if still_used:
            continue
        zim_rows = conn.execute(
            "SELECT id FROM zim_archives WHERE filename = ?", (fname,),
        ).fetchall()
        for (aid,) in zim_rows:
            invalidate_zim_cache(aid)
            conn.execute("DELETE FROM zim_articles WHERE archive_id = ?", (aid,))
            conn.execute("DELETE FROM zim_archives WHERE id = ?", (aid,))
            archive_ids.append(aid)
    return archive_ids


async def purge_recycled_resources(days: int = 30) -> dict:
    """Purge resources soft-deleted more than ``days`` days ago.

    Removes retained files and dependent rows, releasing cached ZIM handles
    before unlinking their archives. File operations run in the thread pool.
    """
    def _select(conn):
        """Return resource rows deleted more than ``days`` days ago."""
        rows = conn.execute(
            "SELECT id, filename, resource_type FROM resources "
            "WHERE status = 'deleted' AND deleted_at IS NOT NULL "
            "AND deleted_at < datetime('now', ?)", (f"-{days} days",)).fetchall()
        ambiguous = {row[0] for row in conn.execute(
            "SELECT z.filename FROM zim_archives z LEFT JOIN resources r "
            "ON r.filename = z.filename AND r.resource_type = 'kiwix' "
            "GROUP BY z.filename HAVING COUNT(DISTINCT z.id) > 1 OR COUNT(DISTINCT r.id) > 1"
        )}
        eligible = [row for row in rows if row[2] != 'kiwix' or row[1] not in ambiguous]
        return eligible, len(rows) - len(eligible)

    rows, retained_count = await db_run(_select)
    if retained_count:
        logging.warning(
            "Recycle purge retained %d ZIM records with ambiguous filenames; delete archives by ID.",
            retained_count,
        )
    if not rows:
        return {"purged_count": 0}

    # Collect ZIM paths before cleanup so we can delete the actual .zim files
    def _collect_zim_paths(conn):
        """Return filenames mapped to archive IDs and disk paths."""
        zim_map = {}
        for rid, fname, rtype in rows:
            if rtype == 'kiwix' and fname:
                zim_row = conn.execute("SELECT id, zim_path FROM zim_archives WHERE filename = ?", (fname,)).fetchone()
                if zim_row:
                    zim_map[fname] = (zim_row[0], zim_row[1])
        return zim_map

    zim_paths = await db_run(_collect_zim_paths)
    # Release decoder handles before unlinking the archive.
    for archive_id, _ in zim_paths.values():
        invalidate_zim_cache(archive_id)

    def _remove_files():
        removed = []
        for row in rows:
            rid, fname, _rtype = row
            paths = {os.path.join(THUMBNAILS_DIR, f"{rid}.png")}
            if fname:
                paths.add(os.path.join(UPLOAD_DIR, fname))
                zim_archive = zim_paths.get(fname)
                if zim_archive and zim_archive[1]:
                    paths.add(zim_archive[1])
            try:
                remove_files_best_effort(list(paths))
            except OSError as error:
                # The retained row keeps leftover files private until retry.
                logging.warning("Recycle purge retained %s: %s", rid, error)
            else:
                removed.append(row)
        return removed
    rows = await asyncio.to_thread(_remove_files)
    if not rows:
        return {"purged_count": 0}

    def _cleanup(conn):
        """Delete dependent rows (downloads, bookmarks, ZIM) and the resource row."""
        ids = [(r[0],) for r in rows]
        conn.executemany(
            "DELETE FROM quiz_versions WHERE course_id = '' AND resource_id = ?",
            ids,
        )
        conn.executemany("DELETE FROM scholar_downloads WHERE resource_id = ?", ids)
        conn.executemany("DELETE FROM student_bookmarks WHERE resource_id = ?", ids)
        conn.executemany("DELETE FROM resources WHERE id = ?", ids)
        cleanup_zim_for_filenames(
            conn, [fname for _rid, fname, rtype in rows if rtype == "kiwix" and fname],
        )
        conn.commit()
    await db_run(_cleanup)
    # Requests may have warmed the counts while cleanup was in flight.
    for archive_id, _ in zim_paths.values():
        invalidate_zim_cache(archive_id)
    return {"purged_count": len(rows)}

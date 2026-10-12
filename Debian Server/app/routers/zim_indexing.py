"""Worker-thread ZIM indexing and reindexing."""
import os
import uuid
import hashlib
import shutil
import sqlite3
import logging
from fastapi import HTTPException
from app.database import UPLOAD_DIR, DB_PATH, gen_composite_uid


def _process_zim_archive(archive_path: str, filename: str, teacher_user: str, tmp_dir: str, title: str = "", original_name: str = ""):  # noqa: PLR0913
    """Index ZIM archive in DB. No HTML extraction."""
    try:
        return _process_with_libzim(archive_path, filename, teacher_user, title, original_name)
    except Exception as e:
        logging.error(f"ZIM processing failed for '{filename}': {e}", exc_info=True)
        raise HTTPException(status_code=400, detail="Failed to process ZIM archive.")  # i18n: user-facing error message


def _process_with_libzim(archive_path: str, filename: str, teacher_user: str, title: str = "", original_name: str = ""):
    """Index a ZIM archive: register in DB, index article titles.

    The archive is moved to its permanent location ONLY after DB commit
    succeeds, so a failed registration leaves the file in tmp_dir for cleanup.
    """
    import libzim

    archive_id = f"ZIM-{uuid.uuid4().hex[:12]}"
    file_size = os.path.getsize(archive_path)
    zim_stored_path = os.path.join(UPLOAD_DIR, f"{archive_id}.zim")
    # Do NOT move yet: if DB registration fails, tmp_dir cleanup handles it.
    # Move happens after successful commit below.

    archive = libzim.Archive(archive_path)

    archive_title = getattr(archive, 'title', None) or os.path.splitext(filename)[0]
    archive_lang = getattr(archive, 'language', 'en') or 'en'
    article_count = getattr(archive, 'article_count', 0)

    try:
        conn = sqlite3.connect(DB_PATH)

        # Bulk-insert PRAGMAs. journal_mode MUST NOT be changed here: it is a
        # database-wide setting, and journal_mode=OFF removed the rollback
        # journal for every other connection to the shared hub.db (crash =>
        # corruption risk). synchronous and cache_size are per-connection and
        # never persist globally.
        conn.execute("PRAGMA synchronous = OFF")
        conn.execute("PRAGMA cache_size = -64000")
        # Wait (up to 60s) instead of instantly failing when another writer
        # (concurrent upload, activity sync flush) holds the write lock.
        conn.execute("PRAGMA busy_timeout = 60000")

        conn.execute("DROP INDEX IF EXISTS idx_zim_articles_archive")
        conn.execute("DROP INDEX IF EXISTS idx_zim_articles_title")
        conn.execute(
            "INSERT INTO zim_archives (id, filename, title, article_count, language, uploaded_by, file_size, zim_path) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (archive_id, filename, archive_title, article_count, archive_lang, teacher_user, file_size, zim_stored_path))

        batch = []
        total_indexed = 0
        try:
            entries_iter = archive.iter()
        except AttributeError:
            entries_iter = None
        if entries_iter is not None:
            for entry in entries_iter:
                article_path = entry.path
                raw_title = entry.title or article_path
                article_title = raw_title.replace('_', ' ') if raw_title else article_path
                article_id = hashlib.sha256(article_path.encode()).hexdigest()[:16].upper()
                batch.append((archive_id, article_id, article_title, article_path, 'A', 0))
                if len(batch) >= 5000:
                    conn.executemany(
                        "INSERT OR IGNORE INTO zim_articles (archive_id, article_id, title, path, namespace, has_thumbnail) VALUES (?, ?, ?, ?, ?, ?)",
                        batch)
                    total_indexed += len(batch)
                    if total_indexed % 100000 < 5000:
                        logging.info(f"ZIM indexing progress: {total_indexed} articles indexed from '{filename}'")
                    batch = []
        else:
            # Fallback for older libzim builds without iter()
            for i in range(archive.article_count):
                entry = archive._get_entry_by_id(i)
                article_path = entry.path
                raw_title = entry.title or article_path
                article_title = raw_title.replace('_', ' ') if raw_title else article_path
                article_id = hashlib.sha256(article_path.encode()).hexdigest()[:16].upper()
                batch.append((archive_id, article_id, article_title, article_path, 'A', 0))
                if len(batch) >= 5000:
                    conn.executemany(
                        "INSERT OR IGNORE INTO zim_articles (archive_id, article_id, title, path, namespace, has_thumbnail) VALUES (?, ?, ?, ?, ?, ?)",
                        batch)
                    total_indexed += len(batch)
                    if total_indexed % 100000 < 5000:
                        logging.info(f"ZIM indexing progress: {total_indexed} articles indexed from '{filename}'")
                    batch = []

        if batch:
            conn.executemany(
                "INSERT OR IGNORE INTO zim_articles (archive_id, article_id, title, path, namespace, has_thumbnail) VALUES (?, ?, ?, ?, ?, ?)",
                batch)
            total_indexed += len(batch)

        # IF NOT EXISTS: a concurrent uploader that recreated the indexes
        # between our DROP and CREATE must not crash this run.
        conn.execute("CREATE INDEX IF NOT EXISTS idx_zim_articles_archive ON zim_articles(archive_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_zim_articles_title ON zim_articles(title)")

        # Bridge into resources table so ZIM archives appear in content manager
        from datetime import datetime
        resource_title = title or archive_title or filename
        resource_id = gen_composite_uid(conn, 0, 'General', 'RES')
        conn.execute("""INSERT INTO resources
            (id, title, subject, grade, language, resource_type, filename, original_name, source, license, uploaded_by, uploaded_at, status)
            VALUES (?, ?, 'General', 0, ?, 'kiwix', ?, ?, 'Kiwix', 'CC BY-SA 4.0', ?, ?, 'approved')""",
            (resource_id, resource_title, archive_lang, filename,
             original_name or filename, teacher_user, datetime.utcnow().isoformat()))

        conn.commit()

        # Move archive to permanent location ONLY after DB commit succeeds.
        shutil.move(archive_path, zim_stored_path)

        from app.routers.resources import invalidate_catalog_cache
        invalidate_catalog_cache()

        # Create FTS5 trigram index for fast title search.
        # Commit FTS5 data BEFORE ANALYZE. ANALYZE on 19M trigram rows can
        # take minutes; if it hangs, the FTS5 data must already be on disk.
        try:
            conn.execute("DROP TABLE IF EXISTS zim_articles_fts")
            conn.execute("""
                CREATE VIRTUAL TABLE zim_articles_fts USING fts5(
                    title, content='zim_articles', content_rowid='id', tokenize='trigram'
                )
            """)
            conn.execute("""
                INSERT INTO zim_articles_fts(rowid, title)
                SELECT id, title FROM zim_articles
            """)
            conn.commit()
            logging.info(f"FTS5 trigram index created")
        except sqlite3.Error as e:
            logging.warning(f"FTS5 index creation failed (search will use LIKE fallback): {e}")

        # ANALYZE is optional: improves query planner stats but is not
        # required for FTS5 to function. Run after commit so a slow
        # ANALYZE cannot prevent FTS5 data from being persisted.
        try:
            conn.execute("ANALYZE")
            conn.commit()
        except Exception:
            pass
    except sqlite3.Error as e:
        logging.error(f"ZIM DB insert failed: {e}")
        raise
    finally:
        conn.close()

    logging.info(f"ZIM indexed: {article_count} articles from '{filename}'")
    return {"article_count": article_count, "archive_id": archive_id}


def _reindex_zim_articles(zim_path: str, archive_id: str, archive_title: str):
    """Re-index articles for an existing archive and rebuild FTS5."""
    import libzim
    import hashlib

    archive = libzim.Archive(zim_path)
    article_count = getattr(archive, 'article_count', 0)

    conn = sqlite3.connect(DB_PATH)
    try:
        # Per-connection bulk-insert PRAGMAs only. journal_mode is a
        # database-wide setting and must never be changed on the shared
        # hub.db (journal_mode=OFF disabled the rollback journal for every
        # other connection; crash => corruption risk).
        conn.execute("PRAGMA synchronous = OFF")
        conn.execute("PRAGMA cache_size = -64000")
        conn.execute("PRAGMA busy_timeout = 60000")

        conn.execute("DELETE FROM zim_articles WHERE archive_id = ?", (archive_id,))

        batch = []
        total_indexed = 0
        try:
            entries_iter = archive.iter()
        except AttributeError:
            entries_iter = None
        if entries_iter is not None:
            for entry in entries_iter:
                article_path = entry.path
                raw_title = entry.title or article_path
                article_title = raw_title.replace('_', ' ') if raw_title else article_path
                article_id = hashlib.sha256(article_path.encode()).hexdigest()[:16].upper()
                batch.append((archive_id, article_id, article_title, article_path, 'A', 0))
                if len(batch) >= 5000:
                    conn.executemany(
                        "INSERT OR IGNORE INTO zim_articles (archive_id, article_id, title, path, namespace, has_thumbnail) VALUES (?, ?, ?, ?, ?, ?)",
                        batch)
                    total_indexed += len(batch)
                    if total_indexed % 100000 < 5000:
                        logging.info(f"ZIM reindex progress: {total_indexed} articles from '{archive_id}'")
                    batch = []
        else:
            # Fallback for older libzim builds without iter()
            for i in range(archive.article_count):
                entry = archive._get_entry_by_id(i)
                article_path = entry.path
                raw_title = entry.title or article_path
                article_title = raw_title.replace('_', ' ') if raw_title else article_path
                article_id = hashlib.sha256(article_path.encode()).hexdigest()[:16].upper()
                batch.append((archive_id, article_id, article_title, article_path, 'A', 0))
                if len(batch) >= 5000:
                    conn.executemany(
                        "INSERT OR IGNORE INTO zim_articles (archive_id, article_id, title, path, namespace, has_thumbnail) VALUES (?, ?, ?, ?, ?, ?)",
                        batch)
                    total_indexed += len(batch)
                    if total_indexed % 100000 < 5000:
                        logging.info(f"ZIM reindex progress: {total_indexed} articles from '{archive_id}'")
                    batch = []

        if batch:
            conn.executemany(
                "INSERT OR IGNORE INTO zim_articles (archive_id, article_id, title, path, namespace, has_thumbnail) VALUES (?, ?, ?, ?, ?, ?)",
                batch)
            total_indexed += len(batch)

        conn.execute("CREATE INDEX IF NOT EXISTS idx_zim_articles_archive ON zim_articles(archive_id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_zim_articles_title ON zim_articles(title)")
        conn.commit()

        # Rebuild FTS5 and commit before ANALYZE
        try:
            conn.execute("DROP TABLE IF EXISTS zim_articles_fts")
            conn.execute("""
                CREATE VIRTUAL TABLE zim_articles_fts USING fts5(
                    title, content='zim_articles', content_rowid='id', tokenize='trigram'
                )
            """)
            conn.execute("INSERT INTO zim_articles_fts(rowid, title) SELECT id, title FROM zim_articles")
            conn.commit()
            logging.info(f"FTS5 rebuilt for archive {archive_id}")
        except sqlite3.Error as e:
            logging.warning(f"FTS5 rebuild failed: {e}")

        try:
            conn.execute("ANALYZE zim_articles_fts")
            conn.commit()
        except Exception:
            pass

        conn.execute("UPDATE zim_archives SET article_count = ? WHERE id = ?", (total_indexed, archive_id))
        conn.commit()
    finally:
        conn.close()

    logging.info(f"ZIM reindexed: {total_indexed} articles from archive {archive_id}")
    return {"article_count": total_indexed}



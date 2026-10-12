"""Filesystem-bounded ZIM deletion regression."""
import os
import sys
import tracemalloc
import uuid
from types import SimpleNamespace

import pytest

from app.async_db import db_exec, db_exec_many, db_fetch_one
from app.database import UPLOAD_DIR
from app.routers import resource_zim


@pytest.mark.asyncio
async def test_reindex_retains_archive_identity_and_replaces_articles(admin_client, monkeypatch):
    """The real reindex API reads SQLite rows and persists decoded entries."""
    archive_id = f"ZIM-{uuid.uuid4().hex[:12]}"
    zim_path = os.path.join(UPLOAD_DIR, f"{archive_id}.zim")
    with open(zim_path, "wb") as archive_file:
        archive_file.write(b"ZIM\x00")
    await db_exec(
        "INSERT INTO zim_archives "
        "(id, filename, title, article_count, language, uploaded_by, zim_path) "
        "VALUES (?, ?, 'Reindex test', 0, 'en', 'admin', ?)",
        (archive_id, f"{archive_id}.zim", zim_path),
    )

    class DecodedArchive:
        article_count = 1

        def __init__(self, path):
            assert path == zim_path

        def iter(self):
            return iter([SimpleNamespace(path="A/lesson.html", title="Lesson")])

    monkeypatch.setitem(sys.modules, "libzim", SimpleNamespace(Archive=DecodedArchive))
    response = await admin_client.post("/teacher/reindex-zim", data={"archive_id": archive_id})
    assert response.status_code == 200, response.text
    assert response.json()["article_count"] == 1
    article = await db_fetch_one("SELECT title, path FROM zim_articles WHERE archive_id = ?", (archive_id,))
    assert tuple(article) == ("Lesson", "A/lesson.html")


@pytest.mark.asyncio
async def test_delete_zim_scales_with_cached_thumbnails(admin_client, monkeypatch, tmp_path):
    """Deleting an archive scans real thumbnail files, not every article row."""
    archive_id = f"ZIM-{uuid.uuid4().hex[:12]}"
    other_archive_id = f"ZIM-{uuid.uuid4().hex[:12]}"
    zim_path = os.path.join(UPLOAD_DIR, f"{archive_id}.zim")
    with open(zim_path, "wb") as archive_file:
        archive_file.write(b"test archive")
    await db_exec(
        "INSERT INTO zim_archives "
        "(id, filename, title, article_count, language, uploaded_by, file_size, zim_path) "
        "VALUES (?, ?, 'Deletion test', 50000, 'en', 'admin', 12, ?)",
        (archive_id, f"{archive_id}.zim", zim_path),
    )
    await db_exec(
        "INSERT INTO zim_archives "
        "(id, filename, title, article_count, language, uploaded_by, file_size, zim_path) "
        "VALUES (?, ?, 'Other archive', 1, 'en', 'admin', 0, '')",
        (other_archive_id, f"{other_archive_id}.zim"),
    )

    articles = [
        (archive_id, f"{index:016X}", "Article", f"A/{index}.html", "A", 1)
        for index in range(50000)
    ]
    shared_id = articles[0][1]
    await db_exec_many(
        "INSERT INTO zim_articles "
        "(archive_id, article_id, title, path, namespace, has_thumbnail) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        articles,
    )
    await db_exec(
        "INSERT INTO zim_articles "
        "(archive_id, article_id, title, path, namespace, has_thumbnail) "
        "VALUES (?, ?, 'Shared article', 'A/shared.html', 'A', 1)",
        (other_archive_id, shared_id),
    )

    thumbs_dir = tmp_path / "thumbs"
    thumbs_dir.mkdir()
    monkeypatch.setattr(resource_zim, "ZIM_THUMBS_DIR", str(thumbs_dir))
    scoped_thumb = thumbs_dir / f"{archive_id}_{articles[1][1]}.png"
    unshared_legacy_thumb = thumbs_dir / f"{articles[1][1]}.png"
    shared_legacy_thumb = thumbs_dir / f"{shared_id}.png"
    other_scoped_thumb = thumbs_dir / f"{other_archive_id}_{shared_id}.png"
    for path in (scoped_thumb, unshared_legacy_thumb, shared_legacy_thumb, other_scoped_thumb):
        path.write_bytes(b"png")

    tracemalloc.start()
    try:
        response = await admin_client.delete(f"/teacher/zim/{archive_id}")
        _, peak_bytes = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()

    assert response.status_code == 200, response.text
    assert peak_bytes < 4 * 1024 * 1024, f"archive deletion allocated {peak_bytes / 1024 / 1024:.1f} MiB"
    assert not scoped_thumb.exists()
    assert not unshared_legacy_thumb.exists()
    assert shared_legacy_thumb.exists()
    assert other_scoped_thumb.exists()
    assert not os.path.exists(zim_path)
    assert await db_fetch_one(
        "SELECT 1 FROM zim_articles WHERE archive_id = ?", (archive_id,),
    ) is None

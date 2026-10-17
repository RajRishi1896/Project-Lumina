"""Filesystem-bounded ZIM deletion regression."""
import os
import asyncio
import io
import tracemalloc
import uuid
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import quote

import pytest
from libzim.writer import Creator, Hint, Item, StringProvider

from app.async_db import db_exec, db_exec_many, db_fetch, db_fetch_one
from app.database import UPLOAD_DIR
from app.routers import resource_zim
import zim_handler


class _ZimItem(Item):
    def __init__(self, path, title, mime, content):
        super().__init__()
        self.path, self.title, self.mime, self.content = path, title, mime, content

    def get_path(self):
        return self.path

    def get_title(self):
        return self.title

    def get_mimetype(self):
        return self.mime

    def get_contentprovider(self):
        return StringProvider(self.content)

    def get_hints(self):
        return {Hint.FRONT_ARTICLE: self.mime == "text/html"}


def _write_zim(path):
    with Creator(Path(path)).config_indexing(False, "eng") as creator:
        creator.add_metadata("Title", "Lesson archive")
        creator.add_metadata("Language", "fra")
        creator.add_item(_ZimItem("-/image.png", "Image", "image/png", b"image"))
        creator.add_item(_ZimItem("-/large & image.png", "Large image", "image/png", b"large"))
        creator.add_item(_ZimItem("-/background.svg", "Background", "image/svg+xml", b"background"))
        creator.add_item(_ZimItem("A/lesson.html", "Lesson", "text/html",
                                 b'''<img src="../-/image.png" srcset="../-/image.png 1x, ../-/large%20%26%20image.png 2x">
                                 <div style="background-image:url('../-/background.svg')"></div>
                                 <a href="#section">Section</a>'''))
        creator.add_item(_ZimItem("A/second.html", "Second lesson", "text/html",
                                 b"<h1>Second lesson</h1>"))


@pytest.mark.asyncio
async def test_reindex_retains_archive_identity_and_replaces_articles(admin_client):
    """The real reindex API reads SQLite rows and persists decoded entries."""
    archive_id = f"ZIM-{uuid.uuid4().hex[:12]}"
    zim_path = os.path.join(UPLOAD_DIR, f"{archive_id}.zim")
    _write_zim(zim_path)
    await db_exec(
        "INSERT INTO zim_archives "
        "(id, filename, title, article_count, language, uploaded_by, zim_path) "
        "VALUES (?, ?, 'Reindex test', 0, 'en', 'admin', ?)",
        (archive_id, "original-name.zim", zim_path),
    )

    zim_handler.invalidate_zim_cache(archive_id)
    assert (await admin_client.get("/zim/articles")).json()["total"] == 0
    assert (await admin_client.get("/zim/articles", params={"archive_id": archive_id})).json()["total"] == 0
    response = await admin_client.post("/teacher/reindex-zim", data={"archive_id": archive_id})
    assert response.status_code == 200, response.text
    assert response.json()["article_count"] == 2
    articles = await db_fetch("SELECT title, path FROM zim_articles WHERE archive_id = ?", (archive_id,))
    assert {tuple(row) for row in articles} == {
        ("Lesson", "A/lesson.html"), ("Second lesson", "A/second.html"),
    }
    assert (await admin_client.get("/zim/articles")).json()["total"] == 2
    assert (await admin_client.get("/zim/articles", params={"archive_id": archive_id})).json()["total"] == 2
    article = await db_fetch_one("SELECT article_id FROM zim_articles WHERE archive_id = ? AND title = 'Lesson'", (archive_id,))
    page = await admin_client.get("/zim/page", params={"archive_id": archive_id, "article_id": article[0]})
    assert page.status_code == 200, page.text
    urls = []
    try:
        for path, content in (("-/image.png", b"image"), ("-/large & image.png", b"large"), ("-/background.svg", b"background")):
            url = f"/zim/asset?archive_id={archive_id}&path={quote(path, safe='')}"
            urls.append(url)
            response = await admin_client.get(url)
            assert response.status_code == 200
            assert response.content == content
        html = page.json()["html"]
        assert f'src="{urls[0]}"' in html
        assert f'srcset="{urls[0]} 1x, {urls[1]} 2x"' in html
        assert f"url('{urls[2]}')" in html
        assert 'href="#section"' in html
    finally:
        zim_handler.invalidate_zim_cache(archive_id)
    files = (await admin_client.get("/teacher/server-zim-files")).json()
    assert files[0]["archive_id"] == archive_id
    assert files[0]["indexed"] is True


@pytest.mark.asyncio
async def test_thumbnail_cannot_read_private_files(client, monkeypatch, tmp_path):
    thumbs = tmp_path / "zim_pages" / "thumbs"
    thumbs.mkdir(parents=True)
    icons = tmp_path / "profile_icons"
    icons.mkdir()
    (icons / "student_icon.png").write_bytes(b"private profile image")
    (thumbs / "article.png").write_bytes(b"public thumbnail")
    await db_exec("INSERT INTO zim_archives (id, filename, title) "
                  "VALUES ('legacy', 'legacy.zim', 'Legacy')")
    await db_exec("INSERT INTO zim_articles (archive_id, article_id, title, path, namespace) "
                  "VALUES ('legacy', 'article', 'Lesson', 'A/lesson', 'A')")
    monkeypatch.setattr(zim_handler, "ZIM_THUMBS_DIR", str(thumbs))
    assert (await client.get("/student/profile/icon/student")).status_code == 401
    assert (await client.get("/zim/thumbnail", params={"article_id": "article"})).content == b"public thumbnail"
    for params in (
        {"article_id": "../../profile_icons/student_icon"},
        {"archive_id": "../../profile_icons/student", "article_id": "icon"},
    ):
        response = await client.get("/zim/thumbnail", params=params)
        assert response.status_code == 404


@pytest.mark.asyncio
async def test_article_counts_cache_is_bounded(client):
    zim_handler._article_count_cache.clear()
    zim_handler._article_count_ts.clear()
    for index in range(80):
        response = await client.get("/zim/articles", params={"archive_id": f"ZIM-unknown-{index}"})
        assert response.status_code == 200
    assert len(zim_handler._article_count_cache) <= 64
    assert set(zim_handler._article_count_cache) == set(zim_handler._article_count_ts)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["disconnect", "read_error"])
async def test_interrupted_upload_removes_staging(client, monkeypatch, failure):
    from fastapi import HTTPException, UploadFile

    before = set(os.listdir(UPLOAD_DIR))
    upload = UploadFile(filename="lesson.zim", file=io.BytesIO(b"ZIM\x00"))

    async def disconnected():
        return failure == "disconnect"

    if failure == "read_error":
        async def failed_read(_size):
            raise OSError("upload interrupted")
        monkeypatch.setattr(upload, "read", failed_read)
    try:
        with pytest.raises(HTTPException if failure == "disconnect" else OSError):
            await resource_zim.upload_zim(
                file=upload, title="Lesson", teacher_user="admin",
                request=SimpleNamespace(is_disconnected=disconnected),
            )
    finally:
        await upload.close()
    assert set(os.listdir(UPLOAD_DIR)) == before


@pytest.mark.asyncio
async def test_recycle_purge_evicts_zim_handles_and_counts(client):
    from app.maintenance import purge_recycled_resources

    archive_id = "ZIM-recycled"
    filename = f"{archive_id}.zim"
    zim_path = os.path.join(UPLOAD_DIR, filename)
    with open(zim_path, "wb") as archive:
        archive.write(b"ZIM\x00")
    await db_exec(
        "INSERT INTO zim_archives (id, filename, title, article_count, zim_path) VALUES (?, ?, 'Recycled', 1, ?)",
        (archive_id, filename, zim_path),
    )
    await db_exec(
        "INSERT INTO zim_articles (archive_id, article_id, title, path, namespace) VALUES (?, 'article', 'Lesson', 'A/lesson', 'A')",
        (archive_id,),
    )
    await db_exec(
        "INSERT INTO resources (id, title, filename, resource_type, status, deleted_at) VALUES ('recycled-resource', 'Recycled', ?, 'kiwix', 'deleted', datetime('now', '-31 days'))",
        (filename,),
    )
    zim_handler.invalidate_zim_cache(archive_id)
    zim_handler._archive_cache[archive_id] = object()
    assert (await client.get("/zim/articles")).json()["total"] == 0
    try:
        assert await purge_recycled_resources() == {"purged_count": 1}
        assert archive_id not in zim_handler._archive_cache
        assert not os.path.exists(zim_path)
        assert (await client.get("/zim/articles")).json()["total"] == 0
    finally:
        zim_handler.invalidate_zim_cache(archive_id)


@pytest.mark.asyncio
async def test_recycle_preserves_ambiguous_legacy_zim_files(admin_client, caplog):
    from app.maintenance import purge_recycled_resources

    for index in (1, 2):
        path = os.path.join(UPLOAD_DIR, f"ZIM-legacy-{index}.zim")
        with open(path, "wb") as archive:
            archive.write(b"ZIM\x00")
        await db_exec(
            "INSERT INTO zim_archives (id, filename, title, zim_path) VALUES (?, 'lesson.zim', 'Legacy', ?)",
            (f"ZIM-legacy-{index}", path),
        )
        await db_exec(
            "INSERT INTO resources (id, title, filename, resource_type, status, deleted_at) "
            "VALUES (?, 'Legacy', 'lesson.zim', 'kiwix', ?, datetime('now', '-31 days'))",
            (f"legacy-resource-{index}", "approved" if index == 1 else "deleted"),
        )
    assert await purge_recycled_resources() == {"purged_count": 0}
    assert "ambiguous filenames" in caplog.text
    assert os.path.isfile(os.path.join(UPLOAD_DIR, "ZIM-legacy-1.zim"))
    assert os.path.isfile(os.path.join(UPLOAD_DIR, "ZIM-legacy-2.zim"))
    assert (await admin_client.delete("/teacher/zim/ZIM-legacy-2")).status_code == 200
    assert await purge_recycled_resources() == {"purged_count": 0}
    assert os.path.isfile(os.path.join(UPLOAD_DIR, "ZIM-legacy-1.zim"))
    assert await db_fetch_one("SELECT id FROM resources WHERE id = 'legacy-resource-2'") is not None
    assert (await admin_client.delete("/teacher/zim/ZIM-legacy-1")).status_code == 200
    assert await db_fetch_one("SELECT id FROM resources WHERE filename = 'lesson.zim'") is None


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


@pytest.mark.asyncio
async def test_uploaded_archives_keep_distinct_storage_identities(admin_client, tmp_path, monkeypatch):
    source = tmp_path / "lesson.zim"
    _write_zim(source)
    zim_handler.invalidate_zim_cache("_all")
    assert (await admin_client.get("/zim/articles")).json()["total"] == 0
    archive_ids = []
    for title in ("First", "Second"):
        response = await admin_client.post(
            "/teacher/upload-zim", data={"title": title},
            files={"file": ("lesson.zim", source.read_bytes(), "application/octet-stream")},
        )
        assert response.status_code == 200, response.text
        archive_ids.append(response.json()["archive_id"])
    files = (await admin_client.get("/teacher/server-zim-files")).json()
    assert {entry["archive_id"] for entry in files if entry["indexed"]} == set(archive_ids)
    assert (await admin_client.get("/zim/articles")).json()["total"] == 4
    archives = (await admin_client.get("/zim/archives")).json()
    assert {(row["title"], row["language"]) for row in archives} == {("Lesson archive", "fra")}
    duplicate = await admin_client.post(
        "/teacher/import-local-zim", params={"filename": f"{archive_ids[0]}.zim"},
    )
    assert duplicate.status_code == 409
    first, second = archive_ids
    articles = (await admin_client.get("/zim/articles", params={"archive_id": first})).json()
    article_id = articles["articles"][0]["article_id"]
    thumbs = tmp_path / "thumbs"
    thumbs.mkdir()
    monkeypatch.setattr(zim_handler, "ZIM_THUMBS_DIR", str(thumbs))
    (thumbs / f"{first}_{article_id}.png").write_bytes(b"thumbnail")
    resource = await db_fetch_one("SELECT id FROM resources WHERE title = 'First'")
    assert (await admin_client.delete(f"/teacher/resources/{resource[0]}")).status_code == 200
    for route, params in (
        ("page", {"article_id": article_id}),
        ("asset", {"path": "-/image.png"}),
        ("thumbnail", {"article_id": article_id}),
    ):
        response = await admin_client.get(f"/zim/{route}", params={"archive_id": first, **params})
        assert response.status_code == 404, (route, response.text)
    assert {row["id"] for row in (await admin_client.get("/zim/archives")).json()} == {second}
    assert (await admin_client.get("/zim/articles")).json()["total"] == 2
    assert (await admin_client.get("/zim/articles", params={"archive_id": first})).json()["total"] == 0
    search = (await admin_client.get("/zim/search", params={"query": "Lesson"})).json()
    assert search["total"] == 2
    assert {row["archive_id"] for row in search["articles"]} == {second}
    assert (await admin_client.get("/zim/page", params={"article_id": article_id})).status_code == 200
    remove = os.remove

    def fail_archive_removal(path):
        if os.path.basename(path) == f"{first}.zim":
            raise PermissionError("archive is busy")
        return remove(path)

    with monkeypatch.context() as patch:
        patch.setattr(resource_zim.os, "remove", fail_archive_removal)
        response = await admin_client.delete(f"/teacher/zim/{first}")
        assert response.status_code == 500, response.text
    assert await db_fetch_one("SELECT id FROM zim_archives WHERE id = ?", (first,))
    assert (await admin_client.get(f"/files/{first}.zim")).status_code == 404
    response = await admin_client.delete(f"/teacher/zim/{archive_ids[0]}")
    assert response.status_code == 200, response.text
    row = await db_fetch_one("SELECT title FROM resources WHERE title = 'Second'")
    assert row is not None
    assert os.path.exists(os.path.join(UPLOAD_DIR, f"{archive_ids[1]}.zim"))


@pytest.mark.asyncio
async def test_concurrent_local_import_registers_one_archive(admin_client):
    filename = "local-lesson.zim"
    _write_zim(os.path.join(UPLOAD_DIR, filename))
    responses = await asyncio.gather(*(
        admin_client.post("/teacher/import-local-zim", params={"filename": filename})
        for _ in range(2)
    ))
    assert sorted(response.status_code for response in responses) in ([200, 404], [200, 409])
    row = await db_fetch_one("SELECT COUNT(*) FROM zim_archives")
    assert row[0] == 1
    archive = await db_fetch_one("SELECT zim_path FROM zim_archives")
    assert os.path.isfile(archive[0])

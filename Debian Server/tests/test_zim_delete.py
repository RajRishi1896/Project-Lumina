"""Filesystem-bounded ZIM deletion regression."""
import os
import uuid
from pathlib import Path
from urllib.parse import quote

import pytest
from libzim.writer import Creator, Hint, Item, StringProvider

from app.async_db import db_exec, db_fetch, db_fetch_one
from app.database import UPLOAD_DIR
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

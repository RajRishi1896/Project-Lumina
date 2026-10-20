"""Stability regression tests.

Covers the STABILITY fix batch:
    - Rate limiter: route-specific limits get their own per-IP bucket, so
      ordinary API traffic never counts against the ZIM upload budget.
    - Range header handling: end clamped to file size, inverted ranges 416.
    - Security headers: route-set Cache-Control is preserved, not clobbered.
    - Media endpoints: video preview routes require auth; thumbnail stays
      cookieless (Flutter Image.network sends no Authorization header).
"""
import os
import pytest
from starlette.requests import Request
from starlette.responses import PlainTextResponse

from app.middleware import RateLimitMiddleware


async def test_init_db_migrates_submissions_without_losing_rows(client):
    """An existing hub preserves submissions and accepts idempotent new ones."""
    import asyncio
    import app.database as database
    from app.async_db import db_exec, db_fetch_one, db_run

    def _old_schema(conn):
        conn.execute("DROP TABLE flashcard_submissions")
        conn.execute("""CREATE TABLE flashcard_submissions (
            id TEXT PRIMARY KEY,
            student_id TEXT NOT NULL,
            deck_id TEXT,
            title TEXT NOT NULL,
            cards_json TEXT NOT NULL,
            status TEXT DEFAULT 'pending',
            created_at TEXT DEFAULT CURRENT_TIMESTAMP,
            reviewed_by TEXT,
            reviewed_at TEXT,
            reason TEXT
        )""")
        conn.execute(
            "INSERT INTO flashcard_submissions (id, student_id, title, cards_json) "
            "VALUES ('legacy-1', 'student-1', 'Saved deck', '[]')"
        )
        conn.commit()

    await db_run(_old_schema)
    await asyncio.to_thread(database.init_db)
    await asyncio.to_thread(database.init_db)
    saved = await db_fetch_one(
        "SELECT student_id, title, cards_json, client_submission_id, request_fingerprint "
        "FROM flashcard_submissions WHERE id = 'legacy-1'"
    )
    assert tuple(saved) == ("student-1", "Saved deck", "[]", None, None)
    await db_exec(
        "INSERT INTO scholars (id, username, name, hashed_password, reset_required) "
        "VALUES ('student-1', 'upgrade-student', 'Upgrade student', '', 0)"
    )
    await db_exec(
        "INSERT INTO sessions (token, username, role, used, expiry) "
        "VALUES ('upgrade-session', 'student-1', 'student', 0, datetime('now', '+1 day'))"
    )
    payload = {"title": "New deck", "cards": [{"front": "2+2?", "back": "4"}],
               "client_submission_id": "upgrade-replay"}
    first = await client.post("/api/flashcards/submit", json=payload,
                              headers={"Authorization": "Bearer upgrade-session"})
    replay = await client.post("/api/flashcards/submit", json=payload,
                               headers={"Authorization": "Bearer upgrade-session"})
    assert first.status_code == replay.status_code == 200
    assert first.json() == replay.json()
    assert (await db_fetch_one("SELECT COUNT(*) AS n FROM flashcard_submissions"))["n"] == 2


def test_rate_limit_bucket_isolation_and_subpath_matching():
    """Route-specific limits isolate buckets per IP and match exact subpaths rather than string prefixes."""
    mw = RateLimitMiddleware(app=None, default_limit=5, default_window=60)
    ip_a = "10.42.0.55"
    for _ in range(5):
        assert mw._check(ip_a, "/api/resources")[0] is True
    assert mw._check(ip_a, "/api/other")[0] is False
    assert mw._check("10.42.0.59", "/api/resources")[0] is True

    # The ZIM-upload bucket (5 per 300s) is independent of the exhausted default bucket.
    assert mw._check(ip_a, "/teacher/upload-zim")[0] is True
    assert mw._check(ip_a, "/api/resources")[0] is False

    ip_b = "10.42.0.56"
    for _ in range(5):
        assert mw._check(ip_b, "/teacher/upload-zim")[0] is True
    allowed, retry_after = mw._check(ip_b, "/teacher/upload-zim")
    assert allowed is False and retry_after > 0
    assert mw._check(ip_b, "/teacher/upload-zim/resume")[0] is False
    assert mw._check(ip_b, "/teacher/upload-zimx")[0] is True
    assert mw._check(ip_b, "/api/resources")[0] is True


def _write_upload(name: str, size: int) -> None:
    """Write a test file of exactly ``size`` bytes into the uploads dir."""
    from app.routers.media import UPLOAD_DIR
    with open(os.path.join(UPLOAD_DIR, name), "wb") as f:
        f.write(b"x" * size)


@pytest.mark.asyncio
async def test_stream_range_clamping_and_invalid_ranges(client):
    """Range streaming clamps oversized, open-ended, and suffix ranges while rejecting inverted or out-of-bounds ranges."""
    _write_upload("range_test.bin", 1000)

    clamped = await client.get("/api/stream/range_test.bin", headers={"Range": "bytes=0-999999999"})
    assert clamped.status_code == 206
    assert clamped.headers["content-length"] == "1000"
    assert clamped.headers["content-range"] == "bytes 0-999/1000"
    assert len(clamped.content) == 1000

    open_ended = await client.get("/api/stream/range_test.bin", headers={"Range": "bytes=500-"})
    assert open_ended.status_code == 206
    assert open_ended.headers["content-range"] == "bytes 500-999/1000"
    assert open_ended.headers["content-length"] == "500"

    suffix = await client.get("/api/stream/range_test.bin", headers={"Range": "bytes=-100"})
    assert suffix.status_code == 206
    assert suffix.headers["content-range"] == "bytes 900-999/1000"

    inverted = await client.get("/api/stream/range_test.bin", headers={"Range": "bytes=100-50"})
    assert inverted.status_code == 416

    past_eof = await client.get("/api/stream/range_test.bin", headers={"Range": "bytes=2000-3000"})
    assert past_eof.status_code == 416


def _request(path: str) -> Request:
    """Build a minimal ASGI request for direct middleware dispatch calls."""
    return Request({"type": "http", "method": "GET", "path": path,
                    "headers": [], "query_string": b"",
                    "client": ("10.42.0.9", 1234)})


@pytest.mark.asyncio
async def test_security_headers_cache_control_policy():
    """Route-set Cache-Control is preserved while responses without one receive the private no-cache default."""
    from app.api import add_security_headers

    async def call_with_cache(_req):
        return PlainTextResponse("asset", headers={"Cache-Control": "public, max-age=86400"})

    preserved = await add_security_headers(_request("/zim/asset"), call_with_cache)
    assert preserved.headers["cache-control"] == "public, max-age=86400"
    assert preserved.headers["x-content-type-options"] == "nosniff"
    assert preserved.headers["x-frame-options"] == "DENY"

    async def call_default(_req):
        return PlainTextResponse("data")

    defaulted = await add_security_headers(_request("/api/resources"), call_default)
    assert defaulted.headers["cache-control"] == "no-cache, private"


@pytest.mark.asyncio
async def test_media_preview_and_thumbnail_auth_boundaries(client, admin_client):
    """Video preview endpoints require authentication while thumbnails remain accessible without auth headers."""
    assert (await client.get("/api/video/previews/whatever")).status_code == 401
    assert (await client.get("/api/video/previews/whatever/sprite")).status_code == 401
    assert (await admin_client.get("/api/video/previews/nonexistent-id")).status_code == 404
    assert (await client.get("/api/thumbnail/nonexistent-id")).status_code == 404


@pytest.mark.asyncio
async def test_review_maintainability_invariants(admin_client, client):
    """Verify scholar deletion FK order, canonical grade filtering, course subject_id sync,
    grade ZIM cleanup, deleted thumbnail suppression, and monotonic study-time sync."""
    from app.async_db import db_exec, db_fetch_one
    from app.dependencies import generate_session_token

    await db_exec(
        "INSERT INTO scholars (id, name, username) VALUES ('sch-active', 'Active Student', 'sch_active')"
    )
    student_tokens = await generate_session_token("sch-active", "student")
    student_headers = {"Authorization": f"Bearer {student_tokens['session_token']}"}

    # 1. Monotonic weekly study-time sync does not regress on stale replay.
    assert (await client.post(
        "/student/sync-study-time",
        json={"total_seconds": 600, "streak_days": 4},
        headers=student_headers,
    )).status_code == 200
    assert (await client.post(
        "/student/sync-study-time",
        json={"total_seconds": 120, "streak_days": 1},
        headers=student_headers,
    )).status_code == 200
    study_row = await db_fetch_one(
        "SELECT total_seconds, streak_days FROM weekly_study WHERE scholar_id = 'sch-active'"
    )
    assert (study_row[0], study_row[1]) == (600, 4)

    # 2. Canonical 'Grade 9' resources match GET /resources?grade=9, and deleted resources 404 on thumbnail.
    await db_exec(
        "INSERT INTO subjects (id, name, class_name) VALUES ('subj-old', 'Subj Old', 'Grade 9'), ('subj-new', 'Subj New', 'Grade 9')"
    )
    await db_exec(
        "INSERT INTO resources (id, title, subject, grade, filename, status, uploaded_by) "
        "VALUES ('res-grade9', 'Grade 9 Book', 'Subj Old', 'Grade 9', 'g9.pdf', 'approved', 'admin'), "
        "('res-deleted', 'Deleted Book', 'Subj Old', 'Grade 9', 'del.pdf', 'deleted', 'admin')"
    )
    grade9_ids = [r["id"] for r in (await admin_client.get("/resources", params={"grade": 9})).json()]
    assert "res-grade9" in grade9_ids
    assert (await admin_client.get("/api/thumbnail/res-deleted")).status_code == 404

    # 3. Course update keeps subject_id aligned with subject.
    await db_exec(
        "INSERT INTO courses (id, title, subject, subject_id, grade, teacher_username, published) "
        "VALUES ('crs-sync', 'Course Sync', 'Subj Old', 'subj-old', '9', 'admin', 1)"
    )
    resp = await admin_client.put(
        "/api/teacher/courses/crs-sync",
        json={"title": "Course Sync", "subject": "Subj New", "grade": 9},
    )
    assert resp.status_code == 200
    crs_row = await db_fetch_one("SELECT subject, subject_id FROM courses WHERE id = 'crs-sync'")
    assert (crs_row[0], crs_row[1]) == ("Subj New", "subj-new")

    # 4. Deleting a grade with a kiwix resource cleans up zim_archives and zim_articles.
    await db_exec("INSERT INTO grades (id, name) VALUES ('grd-zim', 'Grade ZIM Temp')")
    await db_exec(
        "INSERT INTO resources (id, title, subject, grade, filename, resource_type, uploaded_by) "
        "VALUES ('res-zim-temp', 'Temp ZIM', 'General', 'Grade ZIM Temp', 'temp_cleanup.zim', 'kiwix', 'admin')"
    )
    await db_exec(
        "INSERT INTO zim_archives (id, filename, title, zim_path) VALUES ('arch-temp', 'temp_cleanup.zim', 'Temp ZIM', '')"
    )
    await db_exec(
        "INSERT INTO zim_articles (archive_id, article_id, title, path) VALUES ('arch-temp', 'A/1', 'One', 'A/1')"
    )
    assert (await admin_client.delete("/grades/Grade%20ZIM%20Temp")).status_code == 200
    assert await db_fetch_one("SELECT id FROM zim_archives WHERE id = 'arch-temp'") is None
    assert await db_fetch_one("SELECT id FROM zim_articles WHERE archive_id = 'arch-temp'") is None

    # 5. Deleting a scholar who has activity_logs succeeds cleanly.
    await db_exec(
        "INSERT INTO activity_logs (scholar_id, action) VALUES ('sch-active', 'view')"
    )
    assert (await admin_client.delete("/teacher/scholars/sch-active")).status_code == 200
    assert await db_fetch_one("SELECT id FROM scholars WHERE id = 'sch-active'") is None

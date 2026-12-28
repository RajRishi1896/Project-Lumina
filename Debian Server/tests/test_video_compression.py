"""Automatic video compression setting, upload queueing, and file replacement."""

import asyncio
import os
from pathlib import Path

import pytest

from app import database, video_compression
from app.async_db import db_exec, db_fetch_one


async def test_video_compression_setting_round_trips_and_validates(admin_client):
    initial = await admin_client.get("/api/admin/settings")
    assert initial.status_code == 200
    assert initial.json()["video_compression"] is False
    assert initial.json()["log_retention"] == "30d"

    enabled = await admin_client.post(
        "/api/admin/settings", json={"video_compression": True},
    )
    assert enabled.status_code == 200, enabled.text
    after = await admin_client.get("/api/admin/settings")
    assert after.json()["video_compression"] is True
    assert after.json()["log_retention"] == "30d"

    policy_only = await admin_client.post("/api/admin/settings", json={"policy": "7d"})
    assert policy_only.status_code == 200, policy_only.text
    after = await admin_client.get("/api/admin/settings")
    assert after.json()["log_retention"] == "7d"
    assert after.json()["video_compression"] is True

    bad_value = await admin_client.post(
        "/api/admin/settings", json={"video_compression": "yes"},
    )
    assert bad_value.status_code == 400
    empty = await admin_client.post("/api/admin/settings", json={})
    assert empty.status_code == 400


async def test_video_upload_enqueues_compression_only_when_enabled(admin_client, monkeypatch):
    queued = []

    async def fake_enqueue(job):
        queued.append(job)

    monkeypatch.setattr(video_compression, "enqueue", fake_enqueue)

    params = {"title": "Compressed lesson", "type": "videos", "subject": "General", "grade": "General"}
    disabled = await admin_client.post(
        "/teacher/upload", params=params,
        files={"file": ("lesson.mp4", b"not-real-video", "video/mp4")},
    )
    assert disabled.status_code == 200, disabled.text
    assert queued == []

    await admin_client.post("/api/admin/settings", json={"video_compression": True})
    enabled = await admin_client.post(
        "/teacher/upload", params={**params, "title": "Compressed lesson 2", "force_upload": True},
        files={"file": ("lesson.mp4", b"not-real-video", "video/mp4")},
    )
    assert enabled.status_code == 200, enabled.text
    assert len(queued) == 1
    job = queued[0]
    assert job.table == "resources"
    assert job.filename == enabled.json()["filename"]
    assert os.path.isfile(job.file_path)

    text_upload = await admin_client.post(
        "/teacher/upload", params={**params, "title": "Not a video", "type": "notes"},
        files={"file": ("notes.txt", b"plain text", "text/plain")},
    )
    assert text_upload.status_code == 200, text_upload.text
    assert len(queued) == 1


async def test_course_video_upload_enqueues_compression(admin_client, monkeypatch):
    queued = []

    async def fake_enqueue(job):
        queued.append(job)

    monkeypatch.setattr(video_compression, "enqueue", fake_enqueue)
    await admin_client.post("/api/admin/settings", json={"video_compression": True})
    course = await admin_client.post(
        "/api/teacher/courses",
        json={"title": "Video course", "subject": "General", "grade": 9},
    )
    assert course.status_code == 200, course.text
    course_id = course.json()["id"]
    uploaded = await admin_client.post(
        f"/api/teacher/courses/{course_id}/upload-resource",
        params={"resource_type": "videos", "title": "Course clip"},
        files={"file": ("clip.mov", b"not-real-video", "video/quicktime")},
    )
    assert uploaded.status_code == 200, uploaded.text
    assert len(queued) == 1
    job = queued[0]
    assert job.table == "course_resources"
    assert job.filename == uploaded.json()["filename"]
    assert os.path.isfile(job.file_path)


async def _insert_resource(rid: str, filename: str) -> None:
    await db_exec(
        "INSERT INTO resources (id, title, subject, grade, language, resource_type, filename, status) "
        "VALUES (?, 'Clip', 'General', 'General', 'en', 'videos', ?, 'approved')",
        (rid, filename),
    )


async def test_process_job_replaces_mp4_and_clears_thumbnail(tmp_path, monkeypatch):
    source = tmp_path / "clip.mp4"
    source.write_bytes(b"original-video" * 100)
    await _insert_resource("RES-compress-1", source.name)
    thumb_dir = tmp_path / "thumbs"
    thumb_dir.mkdir()
    (thumb_dir / "RES-compress-1.png").write_bytes(b"thumb")
    monkeypatch.setattr(database, "THUMBNAILS_DIR", str(thumb_dir))

    def fake_transcode(_source, destination, _timeout):
        Path(destination).write_bytes(b"small")
        return True, ""

    monkeypatch.setattr(video_compression, "_transcode_file", fake_transcode)
    ok = await video_compression.process_job(
        video_compression.VideoJob("resources", "RES-compress-1", str(source), source.name),
        timeout=5,
    )
    assert ok is True
    assert source.read_bytes() == b"small"
    row = await db_fetch_one(
        "SELECT filename, file_size, video_compression_done FROM resources WHERE id = ?",
        ("RES-compress-1",),
    )
    assert (row["filename"], row["file_size"], row["video_compression_done"]) == ("clip.mp4", 5, 1)
    assert not (thumb_dir / "RES-compress-1.png").exists()
    assert not list(tmp_path.glob(".*.compress-*.mp4"))


async def test_process_job_converts_non_mp4_and_removes_original(tmp_path, monkeypatch):
    source = tmp_path / "clip.mkv"
    source.write_bytes(b"original-video" * 100)
    await _insert_resource("RES-compress-2", source.name)

    def fake_transcode(_source, destination, _timeout):
        Path(destination).write_bytes(b"small")
        return True, ""

    monkeypatch.setattr(video_compression, "_transcode_file", fake_transcode)
    ok = await video_compression.process_job(
        video_compression.VideoJob("resources", "RES-compress-2", str(source), source.name),
        timeout=5,
    )
    assert ok is True
    assert not source.exists()
    converted = tmp_path / "clip.mp4"
    assert converted.read_bytes() == b"small"
    row = await db_fetch_one(
        "SELECT filename, file_size FROM resources WHERE id = ?", ("RES-compress-2",),
    )
    assert (row["filename"], row["file_size"]) == ("clip.mp4", 5)


@pytest.mark.parametrize("mode", ["larger", "failed"])
async def test_process_job_keeps_original_when_not_smaller_or_failed(tmp_path, monkeypatch, mode):
    source = tmp_path / "clip.mp4"
    original = b"original-video" * 100
    source.write_bytes(original)
    await _insert_resource(f"RES-compress-{mode}", source.name)

    def fake_transcode(_source, destination, _timeout):
        if mode == "larger":
            Path(destination).write_bytes(b"x" * (len(original) + 100))
            return True, ""
        return False, "boom"

    monkeypatch.setattr(video_compression, "_transcode_file", fake_transcode)
    ok = await video_compression.process_job(
        video_compression.VideoJob(
            "resources", f"RES-compress-{mode}", str(source), source.name,
        ),
        timeout=5,
    )
    assert ok is False
    assert source.read_bytes() == original
    row = await db_fetch_one(
        "SELECT filename, file_size, video_compression_done FROM resources WHERE id = ?",
        (f"RES-compress-{mode}",),
    )
    assert (row["filename"], row["file_size"]) == ("clip.mp4", 0)
    # A successful transcode that was not smaller is marked done;
    # a failed transcode stays eligible for a retry.
    assert row["video_compression_done"] == (1 if mode == "larger" else 0)
    assert not list(tmp_path.glob("*.compress-*.mp4"))
    assert not list(tmp_path.glob(".*.compress-*.mp4"))


async def test_compress_existing_endpoint_queues_only_pending_videos(admin_client, monkeypatch):
    uploads = Path(database.UPLOAD_DIR)
    uploads.mkdir(parents=True, exist_ok=True)
    (uploads / "existing.mp4").write_bytes(b"video")
    (uploads / "already.txt").write_bytes(b"text")
    (uploads / "done.mp4").write_bytes(b"video")
    await db_exec(
        "INSERT INTO resources (id, title, subject, grade, language, resource_type, filename, status) "
        "VALUES ('RES-existing', 'Existing', 'General', 'General', 'en', 'videos', 'existing.mp4', 'approved')"
    )
    await db_exec(
        "INSERT INTO resources (id, title, subject, grade, language, resource_type, filename, status) "
        "VALUES ('RES-note', 'Note', 'General', 'General', 'en', 'notes', 'already.txt', 'approved')"
    )
    await db_exec(
        "INSERT INTO resources (id, title, subject, grade, language, resource_type, filename, status, video_compression_done) "
        "VALUES ('RES-done', 'Done', 'General', 'General', 'en', 'videos', 'done.mp4', 'approved', 1)"
    )
    course = await admin_client.post(
        "/api/teacher/courses",
        json={"title": "Existing videos course", "subject": "General", "grade": 9},
    )
    course_id = course.json()["id"]
    course_dir = uploads / "courses" / course_id / "resources"
    course_dir.mkdir(parents=True, exist_ok=True)
    (course_dir / "lesson.webm").write_bytes(b"video")
    await db_exec(
        "INSERT INTO course_resources (id, course_id, resource_type, title, original_name, filename, file_size, position) "
        "VALUES ('course-vid-1', ?, 'videos', 'Lesson', 'lesson.webm', 'lesson.webm', 5, 0)",
        (course_id,),
    )

    queued = []

    async def fake_enqueue(job):
        queued.append(job)

    monkeypatch.setattr(video_compression, "enqueue", fake_enqueue)
    response = await admin_client.post("/api/admin/videos/compress-existing")
    assert response.status_code == 200, response.text
    assert response.json()["queued"] == 2
    assert {(job.table, job.resource_id) for job in queued} == {
        ("resources", "RES-existing"),
        ("course_resources", "course-vid-1"),
    }


async def test_worker_processes_queued_jobs(monkeypatch):
    processed = []

    async def fake_process(job, **_kwargs):
        processed.append(job.resource_id)
        return True

    monkeypatch.setattr(video_compression, "process_job", fake_process)
    video_compression.start_worker()
    try:
        await video_compression.enqueue(
            video_compression.VideoJob("resources", "RES-queue", "x", "a.mp4")
        )
        await asyncio.wait_for(video_compression._queue.join(), timeout=2)
    finally:
        await video_compression.stop_worker()
    assert processed == ["RES-queue"]

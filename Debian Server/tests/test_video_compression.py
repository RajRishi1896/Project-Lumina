"""Automatic video compression setting, upload queueing, and file replacement."""

from pathlib import Path


from app import database, video_compression
from app.async_db import db_exec, db_fetch_one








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

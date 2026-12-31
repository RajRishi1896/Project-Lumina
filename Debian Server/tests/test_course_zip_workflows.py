"""Course ZIP import limits and transaction/file cleanup regressions."""
import io
import json
import uuid
import zipfile


from app.async_db import db_exec, db_fetch_one




def _course_zip(*, include_manifest=False, include_partial_files=False, expanded_bytes=0):
    """Build a small compressed archive, optionally with a large member."""
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
        if include_manifest:
            zf.writestr("course.json", json.dumps({
                "title": "ZIP import test", "subject": "General",
                "grade": 9, "language": "en", "topics": [],
            }))
        if include_partial_files:
            zf.writestr("quiz_imported.json", b'{"quiz": []}')
            zf.writestr("assets/images/cover.bin", b"cover")
        if expanded_bytes:
            with zf.open("resources/expanded.bin", "w") as member:
                block = b"x" * 65536
                for _ in range(expanded_bytes // len(block)):
                    member.write(block)
                remainder = expanded_bytes % len(block)
                if remainder:
                    member.write(block[:remainder])
        else:
            zf.writestr("resources/lesson.txt", b"lesson bytes")
    return archive.getvalue()


async def _seed_course():
    """Create one existing course for the append-import endpoint."""
    course_id = f"CRS-{uuid.uuid4().hex[:12]}"
    await db_exec(
        "INSERT INTO courses (id, title, subject, grade, language, teacher_username) "
        "VALUES (?, 'ZIP target', 'General', '9', 'en', 'admin')",
        (course_id,),
    )
    return course_id






def _archive_with_members(*members, subject="General", grade=9):
    """Build a manifest-backed import with the given (path, bytes) entries."""
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("course.json", json.dumps({
            "title": "ZIP security test", "subject": subject, "grade": grade,
            "language": "en", "topics": [], "resources": [],
        }))
        for path, content in members:
            zf.writestr(path, content)
    return archive.getvalue()




async def test_course_zip_rejects_same_origin_active_content(admin_client):
    mode, member = "new", "resources/payload.js"
    """ZIP imports cannot publish files that execute from the public hub origin."""
    payload = _archive_with_members((member, b"<script>document.title='x'</script>"))
    if mode == "existing":
        course_id = await _seed_course()
        path = f"/api/teacher/courses/{course_id}/upload-zip"
        prior_resource_count = await db_fetch_one(
            "SELECT COUNT(*) AS n FROM course_resources WHERE course_id = ?",
            (course_id,),
        )
    else:
        course_id = None
        path = "/api/teacher/courses/import"

    response = await admin_client.post(
        path, files={"file": ("course.zip", payload, "application/zip")},
    )

    assert response.status_code == 400, response.text
    if mode == "new":
        assert await db_fetch_one(
            "SELECT id FROM courses WHERE title = 'ZIP security test'",
        ) is None
    else:
        remaining = await db_fetch_one(
            "SELECT COUNT(*) AS n FROM course_resources WHERE course_id = ?",
            (course_id,),
        )
        assert remaining["n"] == prior_resource_count["n"]

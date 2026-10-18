"""Course ZIP import limits and transaction/file cleanup regressions."""
import io
import base64
import json
import os
import uuid
import zipfile
from pathlib import Path

import pytest

from app.async_db import db_exec, db_fetch_one
from app.routers import course_zip
from app.routers.teacher_courses import COURSES_DIR


@pytest.mark.parametrize("mode", ["new", "existing"])
async def test_course_export_import_preserves_the_learning_sequence(mode, admin_client, client):
    """A transferred course retains its cover, topic policy, resource order and grading."""
    cover = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aC9sAAAAASUVORK5CYII=")
    created = await admin_client.post("/api/teacher/courses", json={
        "title": "Transferable course", "subject": "General", "grade": 9,
        "cover_image": "data:image/png;base64," + base64.b64encode(cover).decode(),
    })
    assert created.status_code == 200, created.text
    original_id = created.json()["id"]
    topic = await admin_client.post(f"/api/teacher/courses/{original_id}/topics", json={
        "title": "Ordered topic", "unlock_mode": "sequential",
    })
    assert topic.status_code == 200, topic.text
    topic_id = topic.json()["id"]
    quiz = await admin_client.post(f"/api/teacher/courses/{original_id}/quiz", json={
        "title": "Checkpoint", "topic_id": topic_id,
        "questions": [{"id": "q1", "type": "mcq", "question": "2+2?",
                       "options": ["4", "5"], "correct_answer": 0}],
    })
    assert quiz.status_code == 200, quiz.text
    document = await admin_client.post(f"/api/teacher/courses/{original_id}/upload-resource",
        params={"resource_type": "notes", "title": "Revision notes", "topic_id": topic_id},
        files={"file": ("teacher-notes.txt", b"Keep learning", "text/plain")})
    assert document.status_code == 200, document.text
    exported = await admin_client.get(f"/api/teacher/courses/{original_id}/export",
                                     headers={"Accept-Encoding": "identity"})
    assert exported.status_code == 200, exported.text
    if mode == "new":
        path = "/api/teacher/courses/import"
    else:
        target = await admin_client.post("/api/teacher/courses", json={"title": "Empty target"})
        assert target.status_code == 200, target.text
        path = f"/api/teacher/courses/{target.json()['id']}/upload-zip"
    imported = await admin_client.post(path,
        files={"file": ("course.zip", exported.content, "application/zip")})
    assert imported.status_code == 200, imported.text
    course_id = imported.json()["course_id"] if mode == "new" else target.json()["id"]
    detail = await admin_client.get(f"/api/teacher/courses/{course_id}")
    assert detail.status_code == 200, detail.text
    course = detail.json()
    assert len(course["topics"]) == 1
    assert course["topics"][0]["unlock_mode"] == "sequential"
    assert [(r["title"], r["resource_type"]) for r in course["resources"]] == [
        ("Checkpoint", "quiz"), ("Revision notes", "notes")]
    assert all(r["topic_id"] == course["topics"][0]["id"] for r in course["resources"])
    assert (await client.get("/files/" + course["cover_image"])).content == cover
    assert (await client.get(f"/files/courses/{course_id}/resources/" +
                            course["resources"][1]["filename"])).content == b"Keep learning"
    published = await admin_client.put(f"/api/teacher/courses/{course_id}",
                                      json={"title": course["title"], "status": "published"})
    assert published.status_code == 200, published.text
    registered = await client.post("/register", json={
        "username": "zip-student", "password": "TestPass123", "grade": "9"})
    assert registered.status_code == 200, registered.text
    enrolled = await client.post(f"/api/courses/{course_id}/enroll")
    assert enrolled.status_code == 200, enrolled.text
    quiz_id = course["resources"][0]["id"]
    attempt = await client.post(f"/api/courses/{course_id}/quiz/{quiz_id}/submit", json={
        "attempt_id": "imported-quiz-attempt", "quiz_version": 1,
        "answers_json": json.dumps({"answers": {"0": {"question_id": "q1", "answer": "4"}}}),
    })
    assert attempt.status_code == 200, attempt.text
    assert attempt.json()["score"] == 1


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


@pytest.mark.parametrize("mode", ["existing", "new"])
async def test_course_zip_import_rejects_excess_expanded_size(
    mode, admin_client, monkeypatch,
):
    """Both ZIP import routes enforce total expanded size before saving files."""
    os.makedirs(COURSES_DIR, exist_ok=True)
    monkeypatch.setattr(
        course_zip, "MAX_EXPANDED_ZIP_BYTES", 1024,
    )
    before = set(Path(COURSES_DIR).iterdir())
    if mode == "existing":
        course_id = await _seed_course()
        path = f"/api/teacher/courses/{course_id}/upload-zip"
        payload = _course_zip(expanded_bytes=2 * 1024 * 1024)
    else:
        path = "/api/teacher/courses/import"
        payload = _course_zip(include_manifest=True, expanded_bytes=2 * 1024 * 1024)

    response = await admin_client.post(
        path, files={"file": ("large.zip", payload, "application/zip")},
    )

    assert response.status_code == 400, response.text
    if mode == "new":
        assert await db_fetch_one(
            "SELECT id FROM courses WHERE title = 'ZIP import test'",
        ) is None
    assert set(Path(COURSES_DIR).iterdir()) == before


@pytest.mark.parametrize("mode", ["existing", "new"])
async def test_course_zip_import_removes_files_after_database_rollback(
    mode, admin_client,
):
    """A failed row insert leaves neither committed rows nor extracted files."""
    os.makedirs(COURSES_DIR, exist_ok=True)
    await db_exec(
        "CREATE TRIGGER IF NOT EXISTS fail_zip_resource BEFORE INSERT ON course_resources "
        "BEGIN SELECT RAISE(ABORT, 'forced course import failure'); END",
    )
    try:
        before = set(Path(COURSES_DIR).iterdir())
        if mode == "existing":
            course_id = await _seed_course()
            path = f"/api/teacher/courses/{course_id}/upload-zip"
            payload = _course_zip(include_partial_files=True)
        else:
            path = "/api/teacher/courses/import"
            payload = _course_zip(include_manifest=True, include_partial_files=True)

        response = await admin_client.post(
            path, files={"file": ("rollback.zip", payload, "application/zip")},
        )

        assert response.status_code == 400, response.text
        if mode == "new":
            assert await db_fetch_one(
                "SELECT id FROM courses WHERE title = 'ZIP import test'",
            ) is None
        assert set(Path(COURSES_DIR).iterdir()) == before
    finally:
        await db_exec("DROP TRIGGER IF EXISTS fail_zip_resource")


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


async def test_course_zip_import_resolves_duplicate_subject_by_canonical_grade(admin_client):
    """A grade-9 manifest attaches a duplicate subject to the Grade 9 class."""
    subject_ids = {}
    for class_name in ("Grade 8", "Grade 9"):
        created = await admin_client.post("/teacher/subjects", json={
            "name": "Shared ZIP Physics", "symbol": "PH", "class_name": class_name,
        })
        assert created.status_code == 200, created.text
        subject_ids[class_name] = created.json()["id"]

    payload = _archive_with_members(
        ("resources/lesson.txt", b"Grade 9 lesson"),
        subject="Shared ZIP Physics",
        grade=9,
    )
    imported = await admin_client.post(
        "/api/teacher/courses/import",
        files={"file": ("course.zip", payload, "application/zip")},
    )

    assert imported.status_code == 200, imported.text
    course = await db_fetch_one(
        "SELECT subject_id, grade FROM courses WHERE id = ?",
        (imported.json()["course_id"],),
    )
    assert (course["subject_id"], str(course["grade"])) == (
        subject_ids["Grade 9"], "9",
    )


@pytest.mark.parametrize("mode", ["existing", "new"])
@pytest.mark.parametrize("member", [
    "assets/payload.html", "assets/payload.svg", "assets/payload.js",
    "resources/payload.html", "resources/payload.svg", "resources/payload.js",
])
async def test_course_zip_rejects_same_origin_active_content(mode, member, admin_client):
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


@pytest.mark.parametrize("mode", ["existing", "new"])
async def test_course_zip_keeps_binary_resources_and_assets_public(mode, admin_client, client):
    """The active-content filter keeps existing opaque binary course files usable."""
    content = b"course asset payload"
    payload = _archive_with_members(
        ("assets/figures/lesson.bin", content),
        ("resources/lesson.bin", content),
    )
    if mode == "existing":
        course_id = await _seed_course()
        path = f"/api/teacher/courses/{course_id}/upload-zip"
    else:
        course_id = None
        path = "/api/teacher/courses/import"

    imported = await admin_client.post(
        path, files={"file": ("course.zip", payload, "application/zip")},
    )

    assert imported.status_code == 200, imported.text
    course_id = course_id or imported.json()["course_id"]
    detail = await admin_client.get(f"/api/teacher/courses/{course_id}")
    assert detail.status_code == 200, detail.text
    assert len(detail.json()["resources"]) == 1
    filename = detail.json()["resources"][0]["filename"]
    for file_path in (
        f"courses/{course_id}/assets/figures/lesson.bin",
        f"courses/{course_id}/resources/{filename}",
    ):
        fetched = await client.get(f"/files/{file_path}")
        assert fetched.status_code == 200, fetched.text
        assert fetched.content == content

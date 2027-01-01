"""Security tests: resource editing/deletion, shared course management,
archived-file visibility, and auth gating on quiz-resource endpoints."""
import os
import uuid


from app.async_db import db_exec, db_fetch_one
from app.dependencies import hash_password


def _auth(token):
    """Build the Authorization header for a token."""
    return {"Authorization": f"Bearer {token}"}


async def _make_teacher(name):
    """Create a teacher account and session; return (name, token)."""
    token = f"LUMINA_HUB-{uuid.uuid4().hex}"
    await db_exec(
        "INSERT INTO users (username, hashed_password, name, role) VALUES (?, ?, ?, 'teacher')",
        (name, hash_password("TestPass123"), name))
    await db_exec(
        "INSERT INTO sessions (token, username, role, used, expiry) VALUES (?, ?, 'teacher', 0, datetime('now', '+1 day'))",
        (token, name))
    return name, token


async def _make_student(name):
    """Create a student account and session; return (id, token)."""
    sid = f"LUMINA_TEST-{uuid.uuid4().hex[:12]}"
    token = f"LUMINA_HUB-{uuid.uuid4().hex}"
    await db_exec(
        "INSERT INTO scholars (id, username, name, hashed_password, reset_required, grade) VALUES (?, ?, ?, ?, 0, 'General')",
        (sid, name, name, hash_password("TestPass123")))
    await db_exec(
        "INSERT INTO sessions (token, username, role, used, expiry) VALUES (?, ?, 'student', 0, datetime('now', '+1 day'))",
        (token, sid))
    return sid, token


async def _make_resource(owner, title="A's book"):
    """Insert an approved textbook resource owned by `owner`; return its id."""
    rid = f"RES-{uuid.uuid4().hex[:12]}"
    await db_exec(
        "INSERT INTO resources (id, title, subject, grade, language, resource_type, filename, original_name, source, license, uploaded_by, status) VALUES (?, ?, 'General', 'General', 'en', 'textbook', ?, 'book.pdf', 'Test', 'Internal Only', ?, 'approved')",
        (rid, title, f"{rid}.pdf", owner))
    return rid


async def _create_subject(admin_client, name, class_name):
    created = await admin_client.post("/teacher/subjects", json={
        "name": name, "symbol": name[:2], "class_name": class_name,
    })
    assert created.status_code == 200, created.text
    return created.json()["id"]


async def _create_resource_topic(admin_client, subject, name):
    created = await admin_client.post("/teacher/resource-topics", json={
        "subject": subject, "name": name,
    })
    assert created.status_code == 200, created.text
    return created.json()["id"]


async def test_teacher_ownership_enforced_on_edit_and_delete(client, admin_client):
    """Teachers can only edit/delete their own resources; admins can manage all."""
    teacher_a, token_a = await _make_teacher("teacher.a")
    _, token_b = await _make_teacher("teacher.b")
    rid = await _make_resource(teacher_a)

    # Teacher B cannot edit teacher A's resource (ownership enforced).
    resp = await client.put(f"/teacher/resources/{rid}",
                            json={"title": "Edited by B"}, headers=_auth(token_b))
    assert resp.status_code == 403, resp.text

    # Teacher B cannot delete teacher A's resource either.
    resp = await client.delete(f"/teacher/resources/{rid}", headers=_auth(token_b))
    assert resp.status_code == 403, resp.text

    # Owner can edit and delete their own resource.
    resp = await client.put(f"/teacher/resources/{rid}",
                            json={"title": "Owner edit"}, headers=_auth(token_a))
    assert resp.status_code == 200, resp.text
    resp = await client.delete(f"/teacher/resources/{rid}", headers=_auth(token_a))
    assert resp.status_code == 200, resp.text
    assert resp.json()["action"] == "recycled"

    row = await db_fetch_one("SELECT title, status FROM resources WHERE id = ?", (rid,))
    assert row and row["title"] == "Owner edit"
    assert row["status"] == "deleted"

    # Deleted resources stay out of the catalog until the 30-day purge.
    resp = await client.get("/api/catalog", headers=_auth(token_a))
    assert all(item["id"] != rid for item in resp.json()), resp.text

    # Admin may delete any teacher's resource.
    rid2 = await _make_resource(teacher_a, "Second")
    resp = await admin_client.delete(f"/teacher/resources/{rid2}")
    assert resp.status_code == 200, resp.text
    assert resp.json()["action"] == "recycled"


    archive_id = f"ZIM-{uuid.uuid4().hex[:12]}"
    await db_exec(
        "INSERT INTO zim_archives (id, filename, title, uploaded_by) VALUES (?, ?, 'Owned archive', ?)",
        (archive_id, f"{archive_id}.zim", teacher_a),
    )
    response = await client.post("/teacher/reindex-zim", data={"archive_id": archive_id}, headers=_auth(token_b))
    assert response.status_code == 403, response.text
    response = await client.delete(f"/teacher/zim/{archive_id}", headers=_auth(token_b))
    assert response.status_code == 403, response.text
    response = await client.delete(f"/teacher/zim/{archive_id}", headers=_auth(token_a))
    assert response.status_code == 200, response.text

    # Courses are shared hub content: another teacher may still manage,
    # export, or archive a course after its creator leaves.
    course_id = f"CRS-{uuid.uuid4().hex[:12]}"
    await db_exec(
        "INSERT INTO courses (id, title, teacher_username, published) VALUES (?, 'Shared course', ?, 0)",
        (course_id, teacher_a),
    )
    assert (await client.get(
        f"/api/teacher/courses/{course_id}", headers=_auth(token_b),
    )).status_code == 200
    assert (await client.put(
        f"/api/teacher/courses/{course_id}",
        json={"title": "Shared edit", "subject": "General", "grade": 5, "language": "en"},
        headers=_auth(token_b),
    )).status_code == 200
    assert (await client.post(
        f"/api/teacher/courses/{course_id}/topics",
        json={"title": "Shared topic"},
        headers=_auth(token_b),
    )).status_code == 200
    assert (await client.get(
        f"/api/teacher/courses/{course_id}/export", headers=_auth(token_b),
    )).status_code == 200
    assert (await client.delete(
        f"/api/teacher/courses/{course_id}", headers=_auth(token_b),
    )).status_code == 200


async def test_soft_deleted_resource_cannot_be_downloaded_from_raw_file_routes(
        client, admin_client):
    """Recycling a resource blocks both raw routes but keeps public APK files."""
    from app.database import UPLOAD_DIR

    rid = await _make_resource("admin", "Recycle file")
    filename = f"{rid}.pdf"
    with open(os.path.join(UPLOAD_DIR, filename), "wb") as resource_file:
        resource_file.write(b"resource must not be redownloaded")

    deleted = await admin_client.delete(f"/teacher/resources/{rid}")
    assert deleted.status_code == 200, deleted.text
    status = await db_fetch_one(
        "SELECT status FROM resources WHERE id = ?", (rid,),
    )
    assert status["status"] == "deleted"
    for route in (f"/files/{filename}", f"/api/stream/{filename}"):
        response = await client.get(route)
        assert response.status_code == 404, f"{route}: {response.status_code}"

    apk_content = b"not an executable test APK"
    with open(os.path.join(UPLOAD_DIR, "EduMesh.apk"), "wb") as apk_file:
        apk_file.write(apk_content)
    for route in ("/files/EduMesh.apk", "/api/stream/EduMesh.apk"):
        response = await client.get(route)
        assert response.status_code == 200, f"{route}: {response.status_code}"
        assert response.content == apk_content

    # Course files are public only while the course is published.
    cid = f"CRS-{uuid.uuid4().hex[:12]}"
    course_resource_id = f"CRS-RES-{uuid.uuid4().hex[:8]}"
    await db_exec(
        "INSERT INTO courses (id, title, teacher_username, published) VALUES (?, 'Live course', 'admin', 1)",
        (cid,),
    )
    await db_exec(
        "INSERT INTO course_resources (id, course_id, resource_type, title, filename, position) "
        "VALUES (?, ?, 'textbook', 'Lesson', 'lesson.pdf', 0)",
        (course_resource_id, cid),
    )
    course_dir = os.path.join(UPLOAD_DIR, "courses", cid, "resources")
    os.makedirs(course_dir, exist_ok=True)
    with open(os.path.join(course_dir, "lesson.pdf"), "wb") as lesson:
        lesson.write(b"published lesson bytes")
    from app.routers.media import THUMBNAILS_DIR

    os.makedirs(THUMBNAILS_DIR, exist_ok=True)
    with open(os.path.join(THUMBNAILS_DIR, f"{course_resource_id}_previews.jpg"), "wb") as sprite:
        sprite.write(b"cached sprite")
    course_routes = (
        f"/files/courses/{cid}/resources/lesson.pdf",
        f"/api/stream/courses/{cid}/resources/lesson.pdf",
    )
    for route in course_routes:
        assert (await client.get(route)).status_code == 200, route
    assert (await admin_client.get(
        f"/api/video/previews/{course_resource_id}/sprite",
    )).status_code == 200
    await db_exec("UPDATE courses SET published = -1 WHERE id = ?", (cid,))
    for route in course_routes:
        assert (await client.get(route)).status_code == 404, route
    assert (await client.get(f"/api/thumbnail/{course_resource_id}")).status_code == 404
    assert (await admin_client.get(
        f"/api/video/previews/{course_resource_id}/sprite",
    )).status_code == 404
































async def test_teacher_cannot_update_others_quiz(client, admin_client):
    """A teacher cannot update another teacher's quiz resource."""
    created = await admin_client.post("/api/teacher/quiz-resource", json={
        "title": "A quiz",
        "questions": [{"id": "q1", "type": "mcq", "question": "2+2?", "options": ["3", "4"], "correct_answer": 1}],
    })
    quiz_id = created.json()["id"]

    _, token_b = await _make_teacher("teacher.quizb")
    resp = await client.put(f"/api/teacher/quiz-resource/{quiz_id}",
                            json={"title": "Tampered",
                                  "questions": [{"id": "q1", "type": "mcq", "question": "Hijacked?"}]},
                            headers=_auth(token_b))
    assert resp.status_code == 403, resp.text

    row = await db_fetch_one("SELECT title FROM resources WHERE id = ?", (quiz_id,))
    assert row and row["title"] == "A quiz"


async def _make_course(title="BM course", published=0):
    """Insert a course row; return its id."""
    cid = f"CRS-{uuid.uuid4().hex[:12]}"
    await db_exec(
        "INSERT INTO courses (id, title, teacher_username, published) VALUES (?, ?, 'admin', ?)",
        (cid, title, published))
    return cid

"""Chapter delete flows: ungroup, transfer, delete-with-resources (+files)."""
import os

import pytest


async def _make_course(admin_client, n_topics=2):
    """Create a course with topics; return (course_id, [topic_ids])."""
    r = await admin_client.post("/api/teacher/courses", json={
        "title": "Topic Delete", "subject": "General", "grade": 5, "language": "en"})
    assert r.status_code == 200, r.text
    cid = r.json()["id"]
    tids = []
    for i in range(n_topics):
        t = await admin_client.post(
            f"/api/teacher/courses/{cid}/topics", json={"title": f"Ch {i + 1}"})
        assert t.status_code == 200, t.text
        tids.append(t.json()["id"])
    return cid, tids


async def _upload(admin_client, cid, topic_id):
    """Upload one PDF into a topic; return (resource_id, filename)."""
    up = await admin_client.post(
        f"/api/teacher/courses/{cid}/upload-resource"
        f"?resource_type=document&title=Doc&topic_id={topic_id}",
        files={"file": ("doc.pdf", b"%PDF-1.4 fake", "application/pdf")})
    assert up.status_code == 200, up.text
    return up.json()["id"], up.json()["filename"]


@pytest.mark.asyncio
async def test_delete_plain_ungroups(admin_client):
    """Plain delete removes the topic and ungroups its resources."""
    from app.async_db import db_fetch_one
    cid, (t1, _t2) = await _make_course(admin_client)
    rid, _fn = await _upload(admin_client, cid, t1)
    r = await admin_client.delete(f"/api/teacher/courses/{cid}/topics/{t1}")
    assert r.status_code == 200, r.text
    row = await db_fetch_one("SELECT topic_id FROM course_resources WHERE id = ?", (rid,))
    assert row["topic_id"] == ""
    gone = await db_fetch_one("SELECT id FROM topics WHERE id = ?", (t1,))
    assert gone is None


@pytest.mark.asyncio
async def test_delete_transfer_moves(admin_client):
    """Transfer moves rows to the target topic before deleting."""
    from app.async_db import db_fetch_one
    cid, (t1, t2) = await _make_course(admin_client)
    rid, _fn = await _upload(admin_client, cid, t1)
    r = await admin_client.delete(
        f"/api/teacher/courses/{cid}/topics/{t1}?transfer_to={t2}")
    assert r.status_code == 200, r.text
    row = await db_fetch_one("SELECT topic_id FROM course_resources WHERE id = ?", (rid,))
    assert row["topic_id"] == t2
    gone = await db_fetch_one("SELECT id FROM topics WHERE id = ?", (t1,))
    assert gone is None


@pytest.mark.asyncio
async def test_delete_resources_removes_files(admin_client, monkeypatch):
    """Failed file deletion retains the topic for retry; success removes both."""
    from app.async_db import db_fetch_one
    from app.routers.teacher_courses import COURSES_DIR
    cid, (t1, _t2) = await _make_course(admin_client)
    rid, fn = await _upload(admin_client, cid, t1)
    disk = os.path.join(COURSES_DIR, cid, "resources", fn)
    assert os.path.isfile(disk)
    remove = os.remove

    def fail_resource_remove(path):
        if os.path.normpath(path) == os.path.normpath(disk):
            raise PermissionError("simulated file removal failure")
        return remove(path)

    with monkeypatch.context() as patch:
        patch.setattr(os, "remove", fail_resource_remove)
        failed = await admin_client.delete(
            f"/api/teacher/courses/{cid}/topics/{t1}?delete_resources=true")
    assert failed.status_code == 500, failed.text
    assert await db_fetch_one("SELECT id FROM course_resources WHERE id = ?", (rid,))
    assert await db_fetch_one("SELECT id FROM topics WHERE id = ?", (t1,))
    r = await admin_client.delete(
        f"/api/teacher/courses/{cid}/topics/{t1}?delete_resources=true")
    assert r.status_code == 200, r.text
    gone = await db_fetch_one("SELECT id FROM course_resources WHERE id = ?", (rid,))
    assert gone is None
    assert not os.path.exists(disk), f"leaked file on disk: {disk}"


@pytest.mark.asyncio
async def test_delete_resources_removes_quiz_file(admin_client):
    """Quiz rows also drop their quiz JSON from disk."""
    from app.async_db import db_fetch_one
    from app.routers.teacher_courses import COURSES_DIR
    cid, (t1, _t2) = await _make_course(admin_client)
    q = await admin_client.post(f"/api/teacher/courses/{cid}/quiz", json={
        "title": "Q", "topic_id": t1, "time_limit_minutes": 0,
        "pass_threshold": 60, "max_attempts": 0, "shuffle_mode": "none",
        "questions": [{"id": "q1", "type": "mcq", "question": "2+2?",
                       "options": ["3", "4"], "correct_answer": 1}]})
    assert q.status_code == 200, q.text
    rid = q.json()["id"]
    disk = os.path.join(COURSES_DIR, cid, f"quiz_{rid}.json")
    assert os.path.isfile(disk)
    r = await admin_client.delete(
        f"/api/teacher/courses/{cid}/topics/{t1}?delete_resources=true")
    assert r.status_code == 200, r.text
    gone = await db_fetch_one("SELECT id FROM course_resources WHERE id = ?", (rid,))
    assert gone is None
    assert not os.path.exists(disk), f"leaked quiz file on disk: {disk}"


@pytest.mark.asyncio
async def test_course_quiz_hard_delete_removes_version_history(admin_client):
    """Deleting a course topic removes its quiz snapshots with the quiz row."""
    from app.async_db import db_fetch_one
    cid, (topic_id, _other) = await _make_course(admin_client)
    payload = {
        "title": "Versioned course quiz",
        "topic_id": topic_id,
        "questions": [{
            "id": "q1", "type": "mcq", "question": "1+1?",
            "options": ["2", "3"], "correct_answer": 0,
        }],
    }
    created = await admin_client.post(f"/api/teacher/courses/{cid}/quiz", json=payload)
    assert created.status_code == 200, created.text
    rid = created.json()["id"]
    updated = await admin_client.put(
        f"/api/teacher/courses/{cid}/quiz/{rid}",
        json={"quiz": {**payload, "pass_threshold": 60, "max_attempts": 0}},
    )
    assert updated.status_code == 200, updated.text
    history = await db_fetch_one(
        "SELECT COUNT(*) AS n FROM quiz_versions WHERE course_id = ? AND resource_id = ?",
        (cid, rid),
    )
    assert history["n"] == 1

    deleted = await admin_client.delete(
        f"/api/teacher/courses/{cid}/topics/{topic_id}?delete_resources=true",
    )
    assert deleted.status_code == 200, deleted.text
    remaining = await db_fetch_one(
        "SELECT COUNT(*) AS n FROM quiz_versions WHERE course_id = ? AND resource_id = ?",
        (cid, rid),
    )
    assert remaining["n"] == 0


async def _make_lib_topic(admin_client, subject, name):
    """Create a library topic (creating its subject first); return topic id."""
    import uuid as _uuid
    s = await admin_client.post("/teacher/subjects",
                                json={"name": subject, "symbol": subject[:4].upper()})
    assert s.status_code in (200, 201, 400), s.text  # 400 = already seeded
    r = await admin_client.post("/teacher/resource-topics",
                                json={"subject": subject, "name": name or f"T-{_uuid.uuid4().hex[:8]}"})
    assert r.status_code == 200, r.text
    return r.json()["id"]


async def _upload_lib(admin_client, subject, topic_id):
    """Upload one PDF into a library topic; return (resource_id, filename)."""
    from app.async_db import db_fetch_one
    up = await admin_client.post(
        f"/teacher/upload?title=LibDoc&type=textbook&subject={subject}&grade=General&topic_id={topic_id}",
        files={"file": ("lib.pdf", b"%PDF-1.4 fake", "application/pdf")})
    assert up.status_code == 200, up.text
    fn = up.json()["filename"]
    row = await db_fetch_one("SELECT id FROM resources WHERE filename = ?", (fn,))
    return row["id"], fn


async def test_library_topic_cannot_mutate_another_teachers_resources(admin_client, client):
    from app.async_db import db_exec, db_fetch_one
    from app.database import UPLOAD_DIR

    topic_id = await _make_lib_topic(admin_client, "Shared library", "Protected chapter")
    target_id = await _make_lib_topic(admin_client, "Shared library", "Other chapter")
    rid, filename = await _upload_lib(admin_client, "Shared library", topic_id)
    created = await admin_client.post("/api/admin/create-teacher", json={
        "username": "topic-teacher", "name": "Topic teacher", "password": "TopicTeacher!123",
    })
    assert created.status_code == 200, created.text
    login = await client.post("/token", data={
        "username": "topic-teacher", "password": "TopicTeacher!123",
    })
    assert login.status_code == 200, login.text
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    path = f"/teacher/resource-topics/{topic_id}"
    edited = await client.put(path, json={"name": "Changed chapter"}, headers=headers)
    assert edited.status_code == 403, edited.text
    for params in ({}, {"transfer_to": target_id}, {"delete_resources": "true"}):
        denied = await client.delete(path, params=params, headers=headers)
        assert denied.status_code == 403, denied.text
    assert os.path.isfile(os.path.join(UPLOAD_DIR, filename))
    resource = await db_fetch_one("SELECT topic_id FROM resources WHERE id = ?", (rid,))
    assert resource["topic_id"] == topic_id
    topic = await db_fetch_one("SELECT name FROM resource_topics WHERE id = ?", (topic_id,))
    assert topic["name"] == "Protected chapter"

    await db_exec("UPDATE resources SET uploaded_by = 'topic-teacher' WHERE id = ?", (rid,))
    deleted = await client.delete(path, params={"delete_resources": "true"}, headers=headers)
    assert deleted.status_code == 200, deleted.text
    assert not os.path.isfile(os.path.join(UPLOAD_DIR, filename))


async def test_upload_topic_must_exist_and_match_the_subject(admin_client):
    from app.async_db import db_fetch_one
    from app.database import UPLOAD_DIR

    topic_id = await _make_lib_topic(admin_client, "Topic contract", "Chapter")
    files_before = set(os.listdir(UPLOAD_DIR))
    for invalid_topic in (topic_id, "missing-topic"):
        rejected = await admin_client.post("/teacher/upload", params={
            "title": "Invalid chapter assignment", "type": "notes",
            "subject": "General", "grade": "General", "topic_id": invalid_topic,
        }, files={"file": ("lesson.txt", b"Lesson", "text/plain")})
        assert rejected.status_code == 400, rejected.text
    assert set(os.listdir(UPLOAD_DIR)) == files_before
    assert await db_fetch_one(
        "SELECT id FROM resources WHERE title = 'Invalid chapter assignment'",
    ) is None
    rid, _filename = await _upload_lib(admin_client, "Topic contract", topic_id)
    stored = await db_fetch_one("SELECT topic_id FROM resources WHERE id = ?", (rid,))
    assert stored["topic_id"] == topic_id


async def test_lib_topic_edit_refreshes_cached_catalog(admin_client):
    """Renaming a topic updates the joined topic label in the cached catalog."""
    topic_id = await _make_lib_topic(admin_client, "TopicCache", "Old chapter")
    rid, _filename = await _upload_lib(admin_client, "TopicCache", topic_id)
    before = await admin_client.get("/api/catalog")
    assert next(item for item in before.json() if item["id"] == rid)["topic_name"] == "Old chapter"

    renamed = await admin_client.put(
        f"/teacher/resource-topics/{topic_id}", json={"name": "New chapter"},
    )

    assert renamed.status_code == 200, renamed.text
    after = await admin_client.get("/api/catalog")
    assert next(item for item in after.json() if item["id"] == rid)["topic_name"] == "New chapter"


@pytest.mark.asyncio
async def test_lib_delete_transfer_moves(admin_client):
    """Library transfer moves rows to the target topic."""
    from app.async_db import db_fetch_one
    t1 = await _make_lib_topic(admin_client, "LibSub", None)
    t2 = await _make_lib_topic(admin_client, "LibSub", None)
    rid, _fn = await _upload_lib(admin_client, "LibSub", t1)
    before = await admin_client.get("/api/catalog")
    assert next(item for item in before.json() if item["id"] == rid)["topic_name"]
    r = await admin_client.delete(f"/teacher/resource-topics/{t1}?transfer_to={t2}")
    assert r.status_code == 200, r.text
    row = await db_fetch_one("SELECT topic_id FROM resources WHERE id = ?", (rid,))
    assert row["topic_id"] == t2
    topics = await admin_client.get("/teacher/resource-topics?subject=LibSub")
    target_name = next(topic["name"] for topic in topics.json() if topic["id"] == t2)
    after = await admin_client.get("/api/catalog")
    assert next(item for item in after.json() if item["id"] == rid)["topic_name"] == target_name


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["topic", "subject"])
async def test_lib_delete_resources_removes_files(admin_client, client, monkeypatch, scope):
    """Failed file deletion preserves access restrictions and permits retry."""
    import app.database as _db
    from app.async_db import db_fetch_one
    t1 = await _make_lib_topic(admin_client, "LibSub2", None)
    rid, fn = await _upload_lib(admin_client, "LibSub2", t1)
    disk = os.path.join(_db.UPLOAD_DIR, fn)
    assert os.path.isfile(disk)
    cached = await admin_client.get("/api/catalog")
    assert any(item["id"] == rid for item in cached.json())
    if scope == "topic":
        endpoint = f"/teacher/resource-topics/{t1}?delete_resources=true"
    else:
        row = await db_fetch_one("SELECT subject_id FROM resources WHERE id = ?", (rid,))
        endpoint = f"/teacher/subjects/{row['subject_id']}"
    recycled = await admin_client.delete(f"/teacher/resources/{rid}")
    assert recycled.status_code == 200, recycled.text
    remove = os.remove

    def locked_file(path, *args, **kwargs):
        if os.path.normpath(path) == os.path.normpath(disk):
            raise PermissionError("Fixture file is temporarily locked")
        return remove(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "remove", locked_file)
        failed = await admin_client.delete(endpoint)
    assert (await client.get(f"/files/{fn}")).status_code == 404
    assert failed.status_code >= 400
    assert await db_fetch_one("SELECT id FROM resources WHERE id = ?", (rid,))
    r = await admin_client.delete(endpoint)
    assert r.status_code == 200, r.text
    gone = await db_fetch_one("SELECT id FROM resources WHERE id = ?", (rid,))
    assert gone is None
    assert not os.path.exists(disk), f"leaked file on disk: {disk}"
    refreshed = await admin_client.get("/api/catalog")
    assert all(item["id"] != rid for item in refreshed.json())


@pytest.mark.asyncio
async def test_lib_hard_delete_removes_standalone_quiz_history(admin_client):
    """Deleting a library topic removes snapshots for its standalone quizzes."""
    from app.async_db import db_fetch_one
    topic_id = await _make_lib_topic(admin_client, "QuizHistory", None)
    created = await admin_client.post("/api/teacher/quiz-resource", json={
        "title": "Library quiz",
        "subject": "QuizHistory",
        "topic_id": topic_id,
        "questions": [{
            "id": "q1", "type": "mcq", "question": "1+1?",
            "options": ["2", "3"], "correct_answer": 0,
        }],
    })
    assert created.status_code == 200, created.text
    rid = created.json()["id"]
    updated = await admin_client.put(
        f"/api/teacher/quiz-resource/{rid}",
        json={"title": "Updated library quiz", "questions": [{
            "id": "q1", "type": "mcq", "question": "1+1?",
            "options": ["2", "3"], "correct_answer": 0,
        }]},
    )
    assert updated.status_code == 200, updated.text
    history = await db_fetch_one(
        "SELECT COUNT(*) AS n FROM quiz_versions WHERE course_id = '' AND resource_id = ?",
        (rid,),
    )
    assert history["n"] == 1

    deleted = await admin_client.delete(
        f"/teacher/resource-topics/{topic_id}?delete_resources=true",
    )
    assert deleted.status_code == 200, deleted.text
    remaining = await db_fetch_one(
        "SELECT COUNT(*) AS n FROM quiz_versions WHERE course_id = '' AND resource_id = ?",
        (rid,),
    )
    assert remaining["n"] == 0


@pytest.mark.asyncio
async def test_lib_delete_plain_ungroups(admin_client):
    """Plain library delete ungroups resources into General."""
    from app.async_db import db_fetch_one
    t1 = await _make_lib_topic(admin_client, "LibSub3", None)
    rid, _fn = await _upload_lib(admin_client, "LibSub3", t1)
    cached = await admin_client.get("/api/catalog")
    assert next(item for item in cached.json() if item["id"] == rid)["topic_name"]
    r = await admin_client.delete(f"/teacher/resource-topics/{t1}")
    assert r.status_code == 200, r.text
    row = await db_fetch_one("SELECT topic_id FROM resources WHERE id = ?", (rid,))
    assert row["topic_id"] == ""
    refreshed = await admin_client.get("/api/catalog")
    assert next(item for item in refreshed.json() if item["id"] == rid)["topic_name"] == ""

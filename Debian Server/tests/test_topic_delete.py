"""Chapter delete flows: ungroup, transfer, delete-with-resources (+files)."""
import os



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

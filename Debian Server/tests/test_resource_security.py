"""Security tests: resource editing/deletion, course export ownership,
and auth gating on quiz-resource endpoints."""
import glob
import io
import os
import tempfile
import uuid
import zipfile

import pytest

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


@pytest.mark.parametrize("deleted_subject", ["source", "target"])
async def test_resource_subject_edit_keeps_id_topic_and_file_coherent(
        deleted_subject, admin_client):
    """Editing A→B keeps the row/file attached only to B through later deletes."""
    import uuid
    from app.database import UPLOAD_DIR

    subjects = {}
    for name in ("MoveSource", "MoveTarget"):
        created = await admin_client.post("/teacher/subjects", json={
            "name": name, "symbol": name[:2], "class_name": "Move test",
        })
        assert created.status_code == 200, created.text
        subjects[name] = created.json()["id"]
    topic_ids = {}
    for name in subjects:
        created = await admin_client.post("/teacher/resource-topics", json={
            "subject": name, "name": f"{name} chapter",
        })
        assert created.status_code == 200, created.text
        topic_ids[name] = created.json()["id"]

    rid = f"RES-{uuid.uuid4().hex[:12]}"
    filename = f"{rid}.pdf"
    with open(os.path.join(UPLOAD_DIR, filename), "wb") as resource_file:
        resource_file.write(b"preserved resource")
    await db_exec(
        """INSERT INTO resources
           (id, title, subject, subject_id, grade, language, resource_type,
            filename, original_name, uploaded_by, status, topic_id)
           VALUES (?, 'Moved', 'MoveSource', ?, '8', 'en', 'textbook',
                   ?, 'Moved.pdf', 'admin', 'approved', ?)""",
        (rid, subjects["MoveSource"], filename, topic_ids["MoveSource"]),
    )

    cached = await admin_client.get("/api/catalog")
    assert cached.status_code == 200, cached.text
    assert next(item for item in cached.json() if item["id"] == rid)["topic_name"] == "MoveSource chapter"

    edited = await admin_client.put(f"/teacher/resources/{rid}", json={
        "subject": "MoveTarget", "grade": "9",
    })
    assert edited.status_code == 200, edited.text
    row = await db_fetch_one(
        "SELECT subject, subject_id, grade, topic_id FROM resources WHERE id = ?",
        (rid,),
    )
    assert (row["subject"], row["subject_id"], row["grade"], row["topic_id"]) == (
        "MoveTarget", subjects["MoveTarget"], "9", "",
    )
    moved_catalog = await admin_client.get("/api/catalog")
    assert next(item for item in moved_catalog.json() if item["id"] == rid)["subject"] == "MoveTarget"

    moved_topic = await admin_client.put(f"/teacher/resources/{rid}", json={
        "topic_id": topic_ids["MoveTarget"],
    })
    assert moved_topic.status_code == 200, moved_topic.text
    row = await db_fetch_one("SELECT subject, topic_id FROM resources WHERE id = ?", (rid,))
    assert (row["subject"], row["topic_id"]) == ("MoveTarget", topic_ids["MoveTarget"])
    refreshed = await admin_client.get("/api/catalog")
    assert next(item for item in refreshed.json() if item["id"] == rid)["topic_name"] == "MoveTarget chapter"

    clear_topic = await admin_client.put(
        f"/teacher/resources/{rid}", json={"topic_id": None},
    )
    assert clear_topic.status_code == 200, clear_topic.text
    row = await db_fetch_one("SELECT topic_id FROM resources WHERE id = ?", (rid,))
    assert row["topic_id"] == ""

    deleted_id = subjects[f"Move{deleted_subject.title()}"]
    deleted = await admin_client.delete(f"/teacher/subjects/{deleted_id}")
    assert deleted.status_code == 200, deleted.text
    remaining = await db_fetch_one("SELECT subject, subject_id FROM resources WHERE id = ?", (rid,))
    if deleted_subject == "source":
        assert remaining and tuple(remaining) == ("MoveTarget", subjects["MoveTarget"])
        assert os.path.isfile(os.path.join(UPLOAD_DIR, filename))
        catalog = await admin_client.get("/api/catalog")
        assert any(item["id"] == rid and item["subject"] == "MoveTarget" for item in catalog.json())
    else:
        assert remaining is None
        assert not os.path.exists(os.path.join(UPLOAD_DIR, filename))


async def test_subject_rename_refreshes_cached_resource_catalog(admin_client):
    """Admin subject renames are visible without waiting for the catalog TTL."""
    created = await admin_client.post("/teacher/subjects", json={
        "name": "CacheSubject", "symbol": "CS", "class_name": "Cache test",
    })
    assert created.status_code == 200, created.text
    subject_id = created.json()["id"]
    topic_id = await _create_resource_topic(
        admin_client, "CacheSubject", "Cached chapter",
    )
    rid = f"RES-{uuid.uuid4().hex[:12]}"
    await db_exec(
        "INSERT INTO resources (id, title, subject, subject_id, grade, resource_type, status, topic_id) "
        "VALUES (?, 'Cached subject', 'CacheSubject', ?, 'General', 'textbook', 'approved', ?)",
        (rid, subject_id, topic_id),
    )
    before = await admin_client.get("/api/catalog")
    assert next(item for item in before.json() if item["id"] == rid)["subject"] == "CacheSubject"

    renamed = await admin_client.put(
        f"/teacher/subjects/{subject_id}", json={"name": "CacheSubjectRenamed"},
    )

    assert renamed.status_code == 200, renamed.text
    after = await admin_client.get("/api/catalog")
    row = next(item for item in after.json() if item["id"] == rid)
    assert row["subject"] == "CacheSubjectRenamed"
    resource = await db_fetch_one(
        "SELECT topic_id FROM resources WHERE id = ?", (rid,),
    )
    assert resource["topic_id"] == topic_id
    topic = await db_fetch_one(
        "SELECT subject, name FROM resource_topics WHERE id = ?", (topic_id,),
    )
    assert tuple(topic) == ("CacheSubjectRenamed", "Cached chapter")


async def test_renaming_one_same_name_subject_keeps_peer_topic_identity(admin_client):
    """Renaming one class splits its resources from the other class's topics."""
    shared_ids = {
        class_name: await _create_subject(admin_client, "Shared Arts", class_name)
        for class_name in ("8", "9")
    }
    topic_id = await _create_resource_topic(admin_client, "Shared Arts", "Painting")
    resource_ids = {}
    for class_name, subject_id in shared_ids.items():
        resource_id = f"RES-{uuid.uuid4().hex[:12]}"
        await db_exec(
            "INSERT INTO resources (id, title, subject, subject_id, grade, topic_id) "
            "VALUES (?, ?, 'Shared Arts', ?, ?, ?)",
            (resource_id, f"Arts {class_name}", subject_id, class_name, topic_id),
        )
        resource_ids[class_name] = resource_id
    deck_id = f"DECK-{uuid.uuid4().hex[:12]}"
    await db_exec(
        "INSERT INTO flashcard_decks (id, title, topic_id, created_by) VALUES (?, 'Arts', ?, 'admin')",
        (deck_id, topic_id),
    )

    renamed = await admin_client.put(
        f"/teacher/subjects/{shared_ids['8']}", json={"name": "Visual Arts"},
    )

    assert renamed.status_code == 200, renamed.text
    peer_topic = await db_fetch_one(
        "SELECT subject, name FROM resource_topics WHERE id = ?", (topic_id,),
    )
    assert tuple(peer_topic) == ("Shared Arts", "Painting")
    renamed_resource = await db_fetch_one(
        "SELECT subject, subject_id, topic_id FROM resources WHERE id = ?",
        (resource_ids["8"],),
    )
    assert renamed_resource["subject"] == "Visual Arts"
    assert renamed_resource["subject_id"] == shared_ids["8"]
    renamed_topic = await db_fetch_one(
        "SELECT subject, name FROM resource_topics WHERE id = ?",
        (renamed_resource["topic_id"],),
    )
    assert tuple(renamed_topic) == ("Visual Arts", "Painting")
    peer_resource = await db_fetch_one(
        "SELECT subject, subject_id, topic_id FROM resources WHERE id = ?",
        (resource_ids["9"],),
    )
    assert tuple(peer_resource) == ("Shared Arts", shared_ids["9"], topic_id)
    deck_topic = await db_fetch_one(
        "SELECT topic_id FROM flashcard_decks WHERE id = ?", (deck_id,),
    )
    assert deck_topic["topic_id"] == topic_id


@pytest.mark.parametrize("transfer", [False, True], ids=["delete", "transfer"])
async def test_deleting_one_same_name_subject_preserves_peer_topics(
        admin_client, transfer):
    """Delete/transfer for one class must not remove shared peer topic rows."""
    shared_ids = {
        class_name: await _create_subject(admin_client, "Shared History", class_name)
        for class_name in ("8", "9")
    }
    target_id = None
    target_topic_id = None
    if transfer:
        target_id = await _create_subject(admin_client, "World History", "8")
        target_topic_id = await _create_resource_topic(
            admin_client, "World History", "Ancient World",
        )
    shared_topic_id = await _create_resource_topic(
        admin_client, "Shared History", "Ancient World",
    )
    resource_ids = {}
    for class_name, subject_id in shared_ids.items():
        resource_id = f"RES-{uuid.uuid4().hex[:12]}"
        await db_exec(
            "INSERT INTO resources (id, title, subject, subject_id, grade, topic_id) "
            "VALUES (?, ?, 'Shared History', ?, ?, ?)",
            (resource_id, f"History {class_name}", subject_id, class_name, shared_topic_id),
        )
        resource_ids[class_name] = resource_id

    params = {"transfer_to": target_id} if transfer else None
    deleted = await admin_client.delete(
        f"/teacher/subjects/{shared_ids['8']}", params=params,
    )

    assert deleted.status_code == 200, deleted.text
    topic = await db_fetch_one(
        "SELECT subject, name FROM resource_topics WHERE id = ?", (shared_topic_id,),
    )
    assert tuple(topic) == ("Shared History", "Ancient World")
    peer_resource = await db_fetch_one(
        "SELECT subject, subject_id, topic_id FROM resources WHERE id = ?",
        (resource_ids["9"],),
    )
    assert tuple(peer_resource) == ("Shared History", shared_ids["9"], shared_topic_id)
    if transfer:
        moved_resource = await db_fetch_one(
            "SELECT subject, subject_id, topic_id FROM resources WHERE id = ?",
            (resource_ids["8"],),
        )
        assert tuple(moved_resource) == ("World History", target_id, target_topic_id)
        assert await db_fetch_one(
            "SELECT id FROM resource_topics WHERE id = ?", (shared_topic_id,),
        )
    else:
        assert await db_fetch_one(
            "SELECT id FROM resources WHERE id = ?", (resource_ids["8"],),
        ) is None


async def test_transfer_of_sole_name_merges_topic_ids(admin_client):
    """A sole-name transfer keeps resource and deck topic references valid."""
    source_id = await _create_subject(admin_client, "Local History", "8")
    target_id = await _create_subject(admin_client, "World History", "8")
    source_topic = await _create_resource_topic(
        admin_client, "Local History", "Ancient World",
    )
    target_topic = await _create_resource_topic(
        admin_client, "World History", "Ancient World",
    )
    resource_id = f"RES-{uuid.uuid4().hex[:12]}"
    deck_id = f"DECK-{uuid.uuid4().hex[:12]}"
    await db_exec(
        "INSERT INTO resources (id, title, subject, subject_id, grade, topic_id) "
        "VALUES (?, 'Local lesson', 'Local History', ?, '8', ?)",
        (resource_id, source_id, source_topic),
    )
    await db_exec(
        "INSERT INTO flashcard_decks (id, title, topic_id, created_by) VALUES (?, 'History', ?, 'admin')",
        (deck_id, source_topic),
    )

    transferred = await admin_client.delete(
        f"/teacher/subjects/{source_id}", params={"transfer_to": "World History"},
    )

    assert transferred.status_code == 200, transferred.text
    resource = await db_fetch_one(
        "SELECT subject, subject_id, topic_id FROM resources WHERE id = ?",
        (resource_id,),
    )
    assert tuple(resource) == ("World History", target_id, target_topic)
    deck = await db_fetch_one(
        "SELECT topic_id FROM flashcard_decks WHERE id = ?", (deck_id,),
    )
    assert deck["topic_id"] == target_topic
    assert await db_fetch_one(
        "SELECT id FROM resource_topics WHERE id = ?", (source_topic,),
    ) is None


async def test_ambiguous_legacy_subject_transfer_name_is_rejected(admin_client):
    """Legacy name-only transfers cannot choose between class-specific targets."""
    source_id = await _create_subject(admin_client, "Local History", "8")
    await _create_subject(admin_client, "World History", "8")
    await _create_subject(admin_client, "World History", "9")
    resource_id = f"RES-{uuid.uuid4().hex[:12]}"
    await db_exec(
        "INSERT INTO resources (id, title, subject, subject_id, grade) "
        "VALUES (?, 'Local lesson', 'Local History', ?, '8')",
        (resource_id, source_id),
    )

    response = await admin_client.delete(
        f"/teacher/subjects/{source_id}", params={"transfer_to": "World History"},
    )

    assert response.status_code == 400
    assert "ambiguous" in response.json()["detail"].lower()
    source = await db_fetch_one("SELECT id FROM subjects WHERE id = ?", (source_id,))
    resource = await db_fetch_one(
        "SELECT subject, subject_id FROM resources WHERE id = ?", (resource_id,),
    )
    assert source is not None
    assert tuple(resource) == ("Local History", source_id)


async def test_subject_duplicate_check_uses_resulting_class(admin_client):
    """Same names across classes can be edited but not moved into a duplicate pair."""
    subject_ids = {
        class_name: await _create_subject(admin_client, "Shared Physics", class_name)
        for class_name in ("8", "9")
    }

    unchanged_name = await admin_client.put(
        f"/teacher/subjects/{subject_ids['8']}",
        json={"name": "Shared Physics", "class_name": "8", "symbol": "PHY"},
    )
    assert unchanged_name.status_code == 200, unchanged_name.text

    collision = await admin_client.put(
        f"/teacher/subjects/{subject_ids['8']}",
        json={"name": "Shared Physics", "class_name": "9"},
    )
    assert collision.status_code == 400, collision.text

    class_only_collision = await admin_client.put(
        f"/teacher/subjects/{subject_ids['8']}", json={"class_name": "9"},
    )
    assert class_only_collision.status_code == 400, class_only_collision.text

    peer = await db_fetch_one(
        "SELECT id FROM subjects WHERE name = 'Shared Physics' AND class_name = '9'",
    )
    assert peer["id"] == subject_ids["9"]


@pytest.mark.parametrize(
    ("class_8", "class_9"),
    [("8", "9"), ("Grade 8", "Grade 9")],
    ids=["numeric-class-name", "canonical-grade-class-name"],
)
async def test_resource_subject_edit_resolves_duplicate_names_by_grade(
        admin_client, class_8, class_9):
    """Uploads, edits, and courses select duplicate names by grade identity."""
    created_ids = {}
    for grade in (class_8, class_9):
        created = await admin_client.post("/teacher/subjects", json={
            "name": "Shared Physics", "symbol": "PH", "class_name": grade,
        })
        assert created.status_code == 200, created.text
        created_ids[grade] = created.json()["id"]
    uploaded = await admin_client.post("/teacher/upload", params={
        "title": "Grade-specific subject", "subject": "Shared Physics", "grade": "8", "type": "notes",
    }, files={"file": ("lesson.txt", b"Class lesson", "text/plain")})
    assert uploaded.status_code == 200, uploaded.text
    row = await db_fetch_one("SELECT id, subject_id FROM resources WHERE filename = ?", (uploaded.json()["filename"],))
    rid = row["id"]
    assert row["subject_id"] == created_ids[class_8]
    row = await db_fetch_one(
        "SELECT subject_id FROM resources WHERE id = ?", (rid,),
    )
    assert row["subject_id"] == created_ids[class_8]

    edited = await admin_client.put(f"/teacher/resources/{rid}", json={
        "grade": "9",
    })

    assert edited.status_code == 200, edited.text
    row = await db_fetch_one(
        "SELECT subject_id, grade FROM resources WHERE id = ?", (rid,),
    )
    assert (row["subject_id"], row["grade"]) == (created_ids[class_9], "9")

    course = await admin_client.post("/api/teacher/courses", json={
        "title": "Grade-specific course", "subject": "Shared Physics", "grade": 9,
    })
    assert course.status_code == 200, course.text
    row = await db_fetch_one("SELECT subject_id FROM courses WHERE id = ?", (course.json()["id"],))
    assert row["subject_id"] == created_ids[class_9]


async def test_grade_rename_and_delete_refresh_cached_resource_catalog(admin_client):
    """Grade taxonomy changes cannot leave stale cached resource rows."""
    from urllib.parse import quote

    old_name = "Grade 8"
    created = await admin_client.post("/grades", json={"name": old_name})
    assert created.status_code == 200, created.text
    rid = f"RES-{uuid.uuid4().hex[:12]}"
    await db_exec(
        "INSERT INTO resources (id, title, subject, grade, resource_type, status) "
        "VALUES (?, 'Cached grade', 'General', '8', 'textbook', 'approved')",
        (rid,),
    )
    uploaded = await admin_client.post(
        "/teacher/upload",
        params={"title": "Canonical stored grade", "subject": "General", "grade": old_name, "type": "notes"},
        files={"file": ("canonical-grade.txt", b"grade eight bytes", "text/plain")},
    )
    assert uploaded.status_code == 200, uploaded.text
    canonical_filename = uploaded.json()["filename"]
    before = await admin_client.get("/api/catalog")
    assert next(item for item in before.json() if item["id"] == rid)["grade"] == "8"

    renamed = await admin_client.put(
        f"/grades/{quote(old_name, safe='')}", json={"new_name": "Grade 9"},
    )

    assert renamed.status_code == 200, renamed.text
    after = await admin_client.get("/api/catalog")
    assert next(item for item in after.json() if item["id"] == rid)["grade"] == "9"
    assert next(item for item in after.json() if item["title"] == "Canonical stored grade")["grade"] == "Grade 9"
    deleted = await admin_client.delete(f"/grades/{quote('Grade 9', safe='')}")
    assert deleted.status_code == 200, deleted.text
    refreshed = await admin_client.get("/api/catalog")
    assert all(item["id"] != rid for item in refreshed.json())
    assert "Canonical stored grade" not in {item["title"] for item in refreshed.json()}
    assert (await admin_client.get(f"/files/{canonical_filename}")).status_code == 404


async def test_grade_create_rejects_a_duplicate_numeric_alias(admin_client):
    """A second spelling cannot make the grade impossible to mutate safely."""
    created = await admin_client.post("/grades", json={"name": "Grade 9"})
    assert created.status_code == 200, created.text

    duplicate = await admin_client.post("/grades", json={"name": "9"})

    assert duplicate.status_code == 400
    assert "conflicts" in duplicate.json()["detail"].lower()
    grades = await admin_client.get("/grades")
    assert [grade["name"] for grade in grades.json()] == ["Grade 9"]


async def test_deleting_numbered_custom_grade_preserves_numeric_grade_content(admin_client):
    """Deleting a numbered custom label affects only that exact grade's content."""
    from urllib.parse import quote

    for name in ("Grade 9", "Bridge 9"):
        created = await admin_client.post("/grades", json={"name": name})
        assert created.status_code == 200, created.text

    async def upload_note(title, grade, content):
        response = await admin_client.post(
            "/teacher/upload",
            params={"title": title, "subject": "General", "grade": grade, "type": "notes"},
            files={"file": (f"{title}.txt", content, "text/plain")},
        )
        assert response.status_code == 200, response.text
        return response.json()["filename"]

    canonical_filename = await upload_note("Grade Nine label", "Grade 9", b"canonical grade nine")
    numeric_filename = await upload_note("Grade Nine numeric", "9", b"numeric grade nine")
    custom_filename = await upload_note("Bridge Nine", "Bridge 9", b"bridge grade nine")
    canonical_course = await admin_client.post("/api/teacher/courses", json={
        "title": "Grade 9 course", "subject": "General", "grade": 9,
    })
    assert canonical_course.status_code == 200, canonical_course.text

    missing = await admin_client.delete(f"/grades/{quote('Missing 9', safe='')}")
    assert missing.status_code == 404
    for filename in (canonical_filename, numeric_filename, custom_filename):
        assert (await admin_client.get(f"/files/{filename}")).status_code == 200
    assert (await admin_client.get(
        f"/api/teacher/courses/{canonical_course.json()['id']}"
    )).status_code == 200

    deleted = await admin_client.delete(f"/grades/{quote('Bridge 9', safe='')}")

    assert deleted.status_code == 200, deleted.text
    for filename, expected_bytes in (
        (canonical_filename, b"canonical grade nine"),
        (numeric_filename, b"numeric grade nine"),
    ):
        fetched = await admin_client.get(f"/files/{filename}")
        assert fetched.status_code == 200, fetched.text
        assert fetched.content == expected_bytes
    removed = await admin_client.get(f"/files/{custom_filename}")
    assert removed.status_code == 404
    course = await admin_client.get(f"/api/teacher/courses/{canonical_course.json()['id']}")
    assert course.status_code == 200, course.text
    catalog = await admin_client.get("/api/catalog")
    assert "Grade Nine label" in {item["title"] for item in catalog.json()}
    assert "Grade Nine numeric" in {item["title"] for item in catalog.json()}
    assert "Bridge Nine" not in {item["title"] for item in catalog.json()}


async def test_renaming_numbered_custom_grade_does_not_move_numeric_grade_content(admin_client):
    """Renaming a custom label updates exact-label rows, not the same-number grade."""
    from urllib.parse import quote

    for name in ("Grade 9", "Bridge 9"):
        created = await admin_client.post("/grades", json={"name": name})
        assert created.status_code == 200, created.text

    async def upload_note(title, grade):
        response = await admin_client.post(
            "/teacher/upload",
            params={"title": title, "subject": "General", "grade": grade, "type": "notes"},
            files={"file": (f"{title}.txt", title.encode(), "text/plain")},
        )
        assert response.status_code == 200, response.text
        return response.json()["filename"]

    canonical_filename = await upload_note("Grade Nine label", "Grade 9")
    numeric_filename = await upload_note("Grade Nine numeric", "9")
    custom_filename = await upload_note("Bridge Nine", "Bridge 9")
    canonical_course = await admin_client.post("/api/teacher/courses", json={
        "title": "Grade 9 course", "subject": "General", "grade": 9,
    })
    assert canonical_course.status_code == 200, canonical_course.text

    renamed = await admin_client.put(
        f"/grades/{quote('Bridge 9', safe='')}", json={"new_name": "Bridge 10"},
    )

    assert renamed.status_code == 200, renamed.text
    catalog = await admin_client.get("/api/catalog")
    items = {item["title"]: item for item in catalog.json()}
    assert items["Grade Nine label"]["grade"] == "Grade 9"
    assert items["Grade Nine numeric"]["grade"] == "9"
    assert items["Bridge Nine"]["grade"] == "Bridge 10"
    course = await admin_client.get(f"/api/teacher/courses/{canonical_course.json()['id']}")
    assert course.status_code == 200, course.text
    assert course.json()["grade"] == "9"
    for filename in (canonical_filename, numeric_filename, custom_filename):
        assert (await admin_client.get(f"/files/{filename}")).status_code == 200


@pytest.mark.parametrize("new_name", ["Bridge Nine", "Grade 19"], ids=["custom", "out-of-range"])
async def test_numbered_grade_with_course_rejects_unrepresentable_rename(admin_client, new_name):
    """An existing course cannot be left outside the supported integer grades."""
    from urllib.parse import quote

    created = await admin_client.post("/grades", json={"name": "Grade 9"})
    assert created.status_code == 200, created.text
    course = await admin_client.post("/api/teacher/courses", json={
        "title": "Grade 9 course", "subject": "General", "grade": 9,
    })
    assert course.status_code == 200, course.text

    renamed = await admin_client.put(
        f"/grades/{quote('Grade 9', safe='')}", json={"new_name": new_name},
    )

    assert renamed.status_code == 400
    assert "grade" in renamed.json()["detail"].lower()
    grades = await admin_client.get("/grades")
    assert "Grade 9" in {grade["name"] for grade in grades.json()}
    fetched = await admin_client.get(f"/api/teacher/courses/{course.json()['id']}")
    assert fetched.status_code == 200, fetched.text
    assert fetched.json()["grade"] == "9"


async def test_purge_recycled_resources_deletes_old_and_keeps_fresh(client, monkeypatch):
    """Purge hard-deletes recycled resources older than 30 days only."""
    from app.database import UPLOAD_DIR
    from app.maintenance import purge_recycled_resources

    async def _seed(rid, title, deleted_days_ago):
        """Insert a deleted resource with a file, deleted N days ago."""
        fname = f"{rid}.pdf"
        with open(os.path.join(UPLOAD_DIR, fname), "w") as f:
            f.write("x")
        await db_exec(
            "INSERT INTO resources (id, title, subject, grade, language, resource_type, filename, original_name, source, license, uploaded_by, status, deleted_at) "
            "VALUES (?, ?, 'General', 'General', 'en', 'textbook', ?, ?, 'Test', 'Internal Only', 'admin', 'deleted', datetime('now', ?))",
            (rid, title, fname, title, deleted_days_ago))

    old_rid = f"RES-{uuid.uuid4().hex[:12]}"
    fresh_rid = f"RES-{uuid.uuid4().hex[:12]}"
    await _seed(old_rid, "Old", "-31 days")
    await _seed(fresh_rid, "Fresh", "-1 day")

    old_path = os.path.join(UPLOAD_DIR, f"{old_rid}.pdf")
    remove = os.remove

    def locked_file(path):
        if os.fspath(path) == old_path:
            raise PermissionError("File is temporarily locked")
        return remove(path)

    with monkeypatch.context() as patch:
        patch.setattr(os, "remove", locked_file)
        assert (await client.get(f"/files/{old_rid}.pdf")).status_code == 404
        blocked = await purge_recycled_resources(days=30)
        assert os.path.exists(old_path)
        assert (await client.get(f"/files/{old_rid}.pdf")).status_code == 404
        assert blocked == {"purged_count": 0}

    result = await purge_recycled_resources(days=30)
    assert result == {"purged_count": 1}

    assert not os.path.exists(os.path.join(UPLOAD_DIR, f"{old_rid}.pdf"))
    assert os.path.exists(os.path.join(UPLOAD_DIR, f"{fresh_rid}.pdf"))
    assert await db_fetch_one("SELECT id FROM resources WHERE id = ?", (old_rid,)) is None
    fresh_row = await db_fetch_one("SELECT id, status FROM resources WHERE id = ?", (fresh_rid,))
    assert fresh_row and fresh_row["status"] == "deleted"


async def test_quiz_resource_requires_auth_but_students_may_fetch(client, admin_client):
    """Quiz-resource fetch requires auth but students may read published quizzes."""
    resp = await client.get("/api/quiz-resource/nonexistent")
    assert resp.status_code == 401

    created = await admin_client.post("/api/teacher/quiz-resource", json={
        "title": "Sec quiz",
        "questions": [{"id": "q1", "type": "mcq", "question": "2+2?", "options": ["3", "4"], "correct_answer": 1}],
    })
    assert created.status_code == 200, created.text
    quiz_id = created.json()["id"]

    # The Flutter student app fetches standalone quizzes via this route.
    _, student_token = await _make_student("s.quiz")
    resp = await client.get(f"/api/quiz-resource/{quiz_id}", headers=_auth(student_token))
    assert resp.status_code == 200
    assert "questions" in resp.json()["quiz"]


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


async def test_bookmark_roundtrip_push_get(client):
    """POST sync-bookmarks then GET returns the same entries."""
    rid = await _make_resource("admin", "BM book")
    cid = await _make_course()
    _, token = await _make_student("s.bmround")
    payload = {"bookmarks": [
        {"resource_id": rid, "title": "BM book", "subject": "General", "grade": "General", "resource_type": "textbook"},
        {"resource_id": cid, "title": "BM course", "subject": "General", "grade": "5", "resource_type": "course"},
    ]}
    resp = await client.post("/student/sync-bookmarks", json=payload, headers=_auth(token))
    assert resp.status_code == 200, resp.text
    resp = await client.get("/student/bookmarks", headers=_auth(token))
    assert resp.status_code == 200, resp.text
    got = {b["resource_id"]: b for b in resp.json()["bookmarks"]}
    assert got[rid]["title"] == "BM book"
    assert got[rid]["resource_type"] == "textbook"
    assert got[cid]["resource_type"] == "course"


async def test_bookmark_get_requires_auth(client):
    """GET /student/bookmarks without a session returns 401."""
    resp = await client.get("/student/bookmarks")
    assert resp.status_code == 401


async def test_resource_soft_delete_removes_bookmarks(client, admin_client):
    """Soft-deleting a resource removes its student_bookmarks rows."""
    from app.async_db import db_fetch
    rid = await _make_resource("admin", "Doomed book")
    _, token = await _make_student("s.bmdel")
    resp = await client.post("/student/sync-bookmarks", json={"bookmarks": [
        {"resource_id": rid, "title": "Doomed book", "subject": "General", "grade": "General", "resource_type": "textbook"},
    ]}, headers=_auth(token))
    assert resp.status_code == 200, resp.text
    resp = await admin_client.delete(f"/teacher/resources/{rid}")
    assert resp.status_code == 200, resp.text
    rows = await db_fetch("SELECT resource_id FROM student_bookmarks WHERE resource_id = ?", (rid,))
    assert rows == []
    resp = await client.get("/student/bookmarks", headers=_auth(token))
    assert resp.status_code == 200
    assert all(b["resource_id"] != rid for b in resp.json()["bookmarks"])


async def test_course_soft_delete_removes_course_bookmarks(client, admin_client):
    """Archiving a course removes resource_type='course' bookmarks for it."""
    cid = await _make_course("Doomed course")
    _, token = await _make_student("s.bmcourse")
    resp = await client.post("/student/sync-bookmarks", json={"bookmarks": [
        {"resource_id": cid, "title": "Doomed course", "subject": "General", "grade": "5", "resource_type": "course"},
    ]}, headers=_auth(token))
    assert resp.status_code == 200, resp.text
    resp = await admin_client.delete(f"/api/teacher/courses/{cid}")
    assert resp.status_code == 200, resp.text
    resp = await client.get("/student/bookmarks", headers=_auth(token))
    assert resp.status_code == 200
    assert all(b["resource_id"] != cid for b in resp.json()["bookmarks"])


async def test_sync_prunes_tombstones_but_keeps_drafts(client):
    """Sync drops bookmarks for deleted/missing resources and archived/missing courses, keeps live + drafts."""
    live = await _make_resource("admin", "Live book")
    dead = await _make_resource("admin", "Dead book")
    await db_exec("UPDATE resources SET status = 'deleted', deleted_at = datetime('now') WHERE id = ?", (dead,))
    draft = await _make_course("Draft course", published=0)
    archived = await _make_course("Archived course", published=-1)
    ghost_res = f"RES-{uuid.uuid4().hex[:12]}"
    ghost_course = f"CRS-{uuid.uuid4().hex[:12]}"
    _, token = await _make_student("s.bmprune")
    payload = {"bookmarks": [
        {"resource_id": live, "title": "Live", "subject": "General", "grade": "General", "resource_type": "textbook"},
        {"resource_id": dead, "title": "Dead", "subject": "General", "grade": "General", "resource_type": "textbook"},
        {"resource_id": ghost_res, "title": "Ghost", "subject": "General", "grade": "General", "resource_type": "textbook"},
        {"resource_id": draft, "title": "Draft", "subject": "General", "grade": "5", "resource_type": "course"},
        {"resource_id": archived, "title": "Archived", "subject": "General", "grade": "5", "resource_type": "course"},
        {"resource_id": ghost_course, "title": "Ghost course", "subject": "General", "grade": "5", "resource_type": "course"},
    ]}
    resp = await client.post("/student/sync-bookmarks", json=payload, headers=_auth(token))
    assert resp.status_code == 200, resp.text
    resp = await client.get("/student/bookmarks", headers=_auth(token))
    assert resp.status_code == 200, resp.text
    got = {b["resource_id"] for b in resp.json()["bookmarks"]}
    assert got == {live, draft}, f"expected only live + draft bookmarks, got: {got}"


async def test_course_export_available_to_any_teacher(client):
    """Any teacher may export any course (shared hub content)."""
    teacher_a, token_a = await _make_teacher("teacher.expA")
    _, token_b = await _make_teacher("teacher.expB")
    cid = f"CRS-{uuid.uuid4().hex[:12]}"
    await db_exec(
        "INSERT INTO courses (id, title, teacher_username, published) VALUES (?, 'A course', ?, 1)",
        (cid, teacher_a))
    from app.routers.teacher_courses import COURSES_DIR
    resource_name = "export-test.bin"
    resource_path = os.path.join(COURSES_DIR, cid, "resources", resource_name)
    os.makedirs(os.path.dirname(resource_path), exist_ok=True)
    resource_content = bytes(range(256)) * 256
    with open(resource_path, "wb") as resource_file:
        resource_file.write(resource_content)
    await db_exec(
        "INSERT INTO course_resources (id, course_id, filename, title, resource_type) "
        "VALUES (?, ?, ?, 'Export test', 'textbook')",
        (f"RES-{uuid.uuid4().hex[:12]}", cid, resource_name),
    )

    # Any authenticated teacher may export any course (shared hub content).
    resp = await client.get(
        f"/api/teacher/courses/{cid}/export",
        headers={**_auth(token_b), "Accept-Encoding": "identity"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"].startswith("application/zip")
    assert int(resp.headers["content-length"]) == len(resp.content)
    with zipfile.ZipFile(io.BytesIO(resp.content)) as archive:
        assert archive.read(f"resources/{resource_name}") == resource_content
        assert "course.json" in archive.namelist()
    assert not glob.glob(os.path.join(
        tempfile.gettempdir(), f"lumina-course-export-{cid}-*.zip",
    ))

    resp = await client.get(
        f"/api/teacher/courses/{cid}/export",
        headers={**_auth(token_a), "Accept-Encoding": "identity"},
    )
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("application/zip")


async def test_catalog_cache_stays_bounded_for_distinct_searches(admin_client):
    """Distinct user search strings cannot grow the process cache indefinitely."""
    from app.routers.resource_catalog import _catalog_cache

    _catalog_cache.clear()
    for index in range(80):
        response = await admin_client.get(
            "/api/catalog", params={"search": f"unrepeatable-query-{index}"},
        )
        assert response.status_code == 200, response.text

    assert len(_catalog_cache) <= 64

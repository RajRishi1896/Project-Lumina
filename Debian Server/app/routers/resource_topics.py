"""Resource topic (chapter) management routes."""
import os
import sqlite3
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from app.async_db import db_exec, db_fetch, db_run
from app.database import UPLOAD_DIR, gen_uid
from app.dependencies import verify_teacher, can_manage_resource
from app.models import StatusResponse
from app.audit import audit, Action
from app.maintenance import cleanup_zim_for_filenames, remove_files_best_effort
from app.routers.resource_catalog import invalidate_catalog_cache
from zim_handler import invalidate_zim_cache

router = APIRouter()


def _require_topic_access(conn: sqlite3.Connection, topic_id: str,
                          teacher_user: str, is_admin: bool) -> None:
    """Preserve ownership when a shared topic changes its attached content."""
    if is_admin:
        return
    foreign_content = conn.execute(
        "SELECT 1 FROM resources WHERE topic_id = ? AND uploaded_by IS NOT ? "
        "UNION ALL SELECT 1 FROM flashcard_decks WHERE topic_id = ? "
        "AND created_by IS NOT ? LIMIT 1",
        (topic_id, teacher_user, topic_id, teacher_user),
    ).fetchone()
    if foreign_content:
        raise HTTPException(status_code=403, detail="Resource is owned by another teacher.")


@router.get("/teacher/resource-topics", response_model=list[dict],
            summary="List resource topics",
            description="Returns resource topics (id, subject, name, position). Omit subject to list all.",
            tags=["Subjects"],
            responses={401: {"description": "Unauthorized"}})
async def list_resource_topics(subject: str = Query(None, description="Subject name (omit for all)"),
                               teacher_user: str = Depends(verify_teacher)):
    """List resource topics, optionally filtered by subject.

    Returns topics ordered by position within each subject.
    """
    if subject:
        rows = await db_fetch(
            "SELECT id, subject, name, position FROM resource_topics WHERE subject = ? ORDER BY position ASC",
            (subject,))
    else:
        rows = await db_fetch(
            "SELECT id, subject, name, position FROM resource_topics ORDER BY subject ASC, position ASC")
    return [dict(r) for r in rows]


@router.post("/teacher/resource-topics", response_model=dict,
             summary="Create a resource topic (chapter)",
             description="Creates a new resource topic within a subject, assigning the next position automatically.",
             tags=["Subjects"],
             responses={201: {"description": "Topic created"}, 400: {"description": "Missing fields or topic already exists"}})
async def create_resource_topic(data: dict, teacher_user: str = Depends(verify_teacher),
                                request: Request = None):
    """Create a new resource topic (chapter) within a subject.

    Assigns the next position index automatically. Enforces unique
    (subject, name) constraint.

    Raises:
        HTTPException: 400 if missing fields or duplicate.
    """
    subject = (data.get("subject") or "").strip()
    name = (data.get("name") or "").strip()
    if not subject or not name:
        raise HTTPException(status_code=400, detail="Subject and name are required.")  # i18n: user-facing error message
    last = await db_fetch(
        "SELECT COALESCE(MAX(position), -1) AS mp FROM resource_topics WHERE subject = ?",
        (subject,))
    mp = last[0]["mp"] if last and last[0]["mp"] is not None else -1
    topic_id = gen_uid("RTOP")
    try:
        await db_exec(
            "INSERT INTO resource_topics (id, subject, name, position) VALUES (?, ?, ?, ?)",
            (topic_id, subject, name, mp + 1))
        invalidate_catalog_cache()
    except sqlite3.IntegrityError:
        raise HTTPException(status_code=400, detail=f"Topic '{name}' already exists for subject '{subject}'.")  # i18n: user-facing error message
    await audit(action=Action.CREATE_TOPIC, username=teacher_user, resource_type="topic",
                resource_id=topic_id, resource_name=name, context={"subject": subject})
    return {"status": "ok", "id": topic_id, "subject": subject, "name": name}


@router.put("/teacher/resource-topics/{topic_id}", response_model=StatusResponse,
            summary="Edit a resource topic", tags=["Subjects"],
            description="Updates a resource topic's name or subject, enforcing a unique (subject, name) pair. Teachers may change only topics whose attached content they own; admins may manage all.",
            responses={400: {"description": "No fields given or duplicate name"}, 401: {"description": "Unauthorized"}, 403: {"description": "Topic contains another teacher's content"}, 404: {"description": "Topic not found"}})
async def update_resource_topic(topic_id: str, data: dict, teacher_user: str = Depends(verify_teacher),
                                request: Request = None):
    """Update a resource topic's name or subject.

    Checks for duplicate (subject, name) combinations before applying.

    Raises:
        HTTPException: 400 on duplicate, 404 if topic not found.
    """
    allowed = {"name", "subject"}
    fields = {k: v for k, v in data.items() if k in allowed and v is not None}
    if not fields:
        raise HTTPException(status_code=400, detail="No fields to update.")  # i18n: user-facing error message
    is_admin = await can_manage_resource(teacher_user, None)

    def _update_topic(conn):
        conn.execute("BEGIN IMMEDIATE")
        old = conn.execute(
            "SELECT subject, name FROM resource_topics WHERE id = ?", (topic_id,),
        ).fetchone()
        if not old:
            raise HTTPException(status_code=404, detail="Topic not found.")
        _require_topic_access(conn, topic_id, teacher_user, is_admin)
        new_subject = fields.get("subject", old["subject"])
        new_name = fields.get("name", old["name"])
        dup = conn.execute(
            "SELECT id FROM resource_topics WHERE subject = ? AND name = ? AND id != ?",
            (new_subject, new_name, topic_id),
        ).fetchone()
        if dup:
            raise HTTPException(status_code=400, detail=f"Topic '{new_name}' already exists for subject '{new_subject}'.")
        conn.execute(
            "UPDATE resource_topics SET subject = ?, name = ? WHERE id = ?",
            (new_subject, new_name, topic_id),
        )
        conn.commit()
        return new_name

    new_name = await db_run(_update_topic)
    invalidate_catalog_cache()
    await audit(action=Action.UPDATE_TOPIC, username=teacher_user, resource_type="topic",
                resource_id=topic_id, resource_name=new_name, changes=fields)
    return {"status": "ok"}


@router.delete("/teacher/resource-topics/{topic_id}", response_model=dict,
               summary="Delete a resource topic",
               description="Deletes a resource topic, optionally transferring or hard-deleting its resources. Teachers may change only topics whose attached content they own; admins may manage all.",
               tags=["Subjects"],
               responses={200: {"description": "Deleted"}, 400: {"description": "Invalid transfer target"}, 401: {"description": "Unauthorized"}, 403: {"description": "Topic contains another teacher's content"}, 404: {"description": "Topic or transfer target not found"}, 500: {"description": "File deletion failed; database records retained for retry"}})
async def delete_resource_topic(topic_id: str,
                                delete_resources: bool = Query(False, description="Also hard-delete all resources in this topic"),
                                transfer_to: Optional[str] = Query(None, description="Transfer resources to this topic before deleting"),
                                teacher_user: str = Depends(verify_teacher),
                                request: Request = None):
    """Delete a resource topic.

    If ``transfer_to`` is set, resources are moved to that topic.
    If ``delete_resources`` is true, all resources are hard-deleted.
    Otherwise resources are moved to the General/unassigned bucket.

    Raises:
        HTTPException: 404 if topic or transfer target not found.
    """
    is_admin = await can_manage_resource(teacher_user, None)

    def _delete_topic(conn):
        conn.execute("BEGIN IMMEDIATE")
        topic = conn.execute(
            "SELECT subject FROM resource_topics WHERE id = ?", (topic_id,),
        ).fetchone()
        if not topic:
            raise HTTPException(status_code=404, detail="Topic not found.")
        _require_topic_access(conn, topic_id, teacher_user, is_admin)
        target_name = None
        resource_count = 0
        zim_ids = []
        if transfer_to:
            target = conn.execute(
                "SELECT subject, name FROM resource_topics WHERE id = ?", (transfer_to,),
            ).fetchone()
            if not target:
                raise HTTPException(status_code=404, detail="Transfer target topic not found.")
            if transfer_to == topic_id or target["subject"] != topic["subject"]:
                raise HTTPException(status_code=400, detail="Invalid transfer target.")
            target_name = target["name"]
            conn.execute("UPDATE resources SET topic_id = ? WHERE topic_id = ?", (transfer_to, topic_id))
            conn.execute("UPDATE flashcard_decks SET topic_id = ? WHERE topic_id = ?", (transfer_to, topic_id))
        elif delete_resources:
            resources = conn.execute(
                "SELECT filename, resource_type FROM resources WHERE topic_id = ?",
                (topic_id,),
            ).fetchall()
            resource_count = len(resources)
            conn.execute(
                "DELETE FROM quiz_versions WHERE course_id = '' "
                "AND resource_id IN (SELECT id FROM resources WHERE topic_id = ?)",
                (topic_id,),
            )
            conn.execute(
                "DELETE FROM student_bookmarks "
                "WHERE resource_id IN (SELECT id FROM resources WHERE topic_id = ?)",
                (topic_id,),
            )
            conn.execute(
                "DELETE FROM scholar_downloads "
                "WHERE resource_id IN (SELECT id FROM resources WHERE topic_id = ?)",
                (topic_id,),
            )
            conn.execute("DELETE FROM resources WHERE topic_id = ?", (topic_id,))
            zim_ids = cleanup_zim_for_filenames(
                conn,
                [r["filename"] for r in resources if r["resource_type"] == "kiwix" and r["filename"]],
            )
            try:
                remove_files_best_effort([
                    os.path.join(UPLOAD_DIR, r["filename"])
                    for r in resources if r["filename"]
                ])
            except OSError as error:
                raise HTTPException(status_code=500, detail="Could not delete resource files; retry the deletion.") from error
        else:
            conn.execute("UPDATE resources SET topic_id = '' WHERE topic_id = ?", (topic_id,))
        conn.execute("UPDATE flashcard_decks SET topic_id = NULL WHERE topic_id = ?", (topic_id,))
        conn.execute("DELETE FROM resource_topics WHERE id = ?", (topic_id,))
        conn.commit()
        return target_name, resource_count, zim_ids

    target_name, resource_count, zim_ids = await db_run(_delete_topic)
    for aid in zim_ids:
        invalidate_zim_cache(aid)
    invalidate_catalog_cache()
    if transfer_to:
        await audit(action=Action.DELETE_TOPIC, username=teacher_user, resource_type="topic",
                    resource_id=topic_id, context={"transferred_to": target_name})
        return {"status": "ok", "message": f"Topic deleted. Resources transferred to '{target_name}'.",
                "transferred_to": target_name}
    elif delete_resources:
        await audit(action=Action.DELETE_TOPIC, username=teacher_user, resource_type="topic",
                    resource_id=topic_id, context={"deleted_resources": resource_count})
        return {"status": "ok", "message": f"Topic and {resource_count} resource(s) deleted."}
    else:
        await audit(action=Action.DELETE_TOPIC, username=teacher_user, resource_type="topic",
                    resource_id=topic_id)
        return {"status": "ok", "message": "Topic deleted. Resources moved to General."}  # i18n: user-facing success message

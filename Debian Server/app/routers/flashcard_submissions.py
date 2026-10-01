"""Student submissions and teacher review routes for flashcard decks."""
import json
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query

from app.async_db import db_fetch, db_fetch_one, db_run
from app.dependencies import verify_student, verify_teacher
from app.routers.flashcard_helpers import (
    submission_fingerprint,
    validate_cards,
    validate_title,
)

router = APIRouter()


@router.get("/api/teacher/flashcards/submissions",
            summary="List student flashcard submissions",
            description="Returns student submissions joined with student names, optionally filtered by status (pending/approved/rejected).",
            tags=["Flashcards"],
            response_model=list,
            responses={401: {"description": "Unauthorized"}, 403: {"description": "Teacher access required"}, 200: {"description": "List of submissions"}})
async def list_submissions(status: str = Query(None, description="Filter by status: pending, approved, rejected"),
                           teacher_user: str = Depends(verify_teacher)):
    """List student submissions for teacher review.

    Args:
        status: Optional review-status filter.
        teacher_user: Authenticated reviewer.
    Returns:
        Submission metadata and card counts, newest first.
    Raises:
        HTTPException: Missing authentication or teacher access."""
    sql = ("SELECT s.id, s.student_id, s.title, s.cards_json, s.status, s.created_at, "
           "s.reviewed_by, s.reviewed_at, s.reason, COALESCE(sch.name, '') AS student_name "
           "FROM flashcard_submissions s LEFT JOIN scholars sch ON sch.id = s.student_id")
    params: tuple = ()
    if status:
        sql += " WHERE s.status = ?"
        params = (status,)
    sql += " ORDER BY s.created_at DESC"
    rows = await db_fetch(sql, params)
    result = []
    for row in rows:
        try:
            cards = json.loads(row["cards_json"])
            card_count = len(cards) if isinstance(cards, list) else 0
        except (json.JSONDecodeError, TypeError):
            card_count = 0
        item = dict(row)
        item.pop("cards_json", None)
        item["card_count"] = card_count
        result.append(item)
    return result


async def _get_submission(submission_id: str):
    """Fetch a submission row, raising 404 when it does not exist."""
    submission = await db_fetch_one(
        "SELECT * FROM flashcard_submissions WHERE id = ?", (submission_id,))
    if not submission:
        raise HTTPException(status_code=404, detail="Submission not found.")  # i18n: user-facing error message
    return submission


@router.post("/api/teacher/flashcards/submissions/{submission_id}/approve",
             summary="Approve a student submission into a published deck",
             description="Creates a published deck owned by the approving teacher with the submission's cards, and marks the submission approved. Returns the new deck id.",
             tags=["Flashcards"],
             response_model=dict,
             responses={401: {"description": "Unauthorized"}, 403: {"description": "Teacher access required"}, 200: {"description": "Approved, deck created"}, 400: {"description": "Invalid submission or topic"}, 404: {"description": "Submission not found"}, 409: {"description": "Submission already reviewed"}})
async def approve_submission(submission_id: str, data: dict, teacher_user: str = Depends(verify_teacher)):
    """Publish a pending submission and its cards atomically.

    Args:
        submission_id: Pending submission ID.
        data: Optional topic_id.
        teacher_user: Authenticated reviewer.
    Returns:
        The published deck_id.
    Raises:
        HTTPException: Invalid input, failed authorization, missing submission,
            or prior review."""
    submission = await _get_submission(submission_id)
    if submission["status"] != "pending":
        raise HTTPException(status_code=409, detail="Submission has already been reviewed.")  # i18n: user-facing error message
    topic_id = data.get("topic_id")
    if topic_id is not None and not isinstance(topic_id, str):
        raise HTTPException(status_code=400, detail="Topic does not exist.")  # i18n: user-facing error message
    topic_id = (topic_id or "").strip()

    def _approve(conn):
        """Claim review and create the deck in the same transaction."""
        claimed = conn.execute(
            "UPDATE flashcard_submissions SET status = 'approved', reviewed_by = ?, reviewed_at = datetime('now') WHERE id = ? AND status = 'pending'",
            (teacher_user, submission_id))
        if claimed.rowcount != 1:
            current = conn.execute(
                "SELECT status FROM flashcard_submissions WHERE id = ?", (submission_id,)).fetchone()
            return {"error": "not_found" if current is None else "reviewed"}

        current = conn.execute(
            "SELECT title, cards_json FROM flashcard_submissions WHERE id = ?", (submission_id,)).fetchone()
        try:
            cards = validate_cards(json.loads(current["cards_json"]))
        except (json.JSONDecodeError, TypeError):
            raise HTTPException(status_code=400, detail="Submission cards are invalid.")  # i18n: user-facing error message

        if topic_id:
            found = conn.execute("SELECT id FROM resource_topics WHERE id = ?", (topic_id,)).fetchone()
            if not found:
                raise HTTPException(status_code=400, detail="Topic does not exist.")  # i18n: user-facing error message

        deck_id = uuid.uuid4().hex
        conn.execute(
            "INSERT INTO flashcard_decks (id, title, topic_id, created_by, published) VALUES (?, ?, ?, ?, 1)",
            (deck_id, current["title"], topic_id or None, teacher_user))
        conn.executemany(
            "INSERT INTO flashcards (id, deck_id, front, back, position) VALUES (?, ?, ?, ?, ?)",
            [(uuid.uuid4().hex, deck_id, card["front"], card["back"], index)
             for index, card in enumerate(cards)])
        conn.commit()
        return {"deck_id": deck_id}

    result = await db_run(_approve)
    if result.get("error") == "not_found":
        raise HTTPException(status_code=404, detail="Submission not found.")  # i18n: user-facing error message
    if result.get("error") == "reviewed":
        raise HTTPException(status_code=409, detail="Submission has already been reviewed.")  # i18n: user-facing error message
    return result


@router.post("/api/teacher/flashcards/submissions/{submission_id}/reject",
             summary="Reject a student submission",
             description="Marks a pending submission as rejected with an optional reason. Returns 409 if the submission was already reviewed.",
             tags=["Flashcards"],
             response_model=dict,
             responses={401: {"description": "Unauthorized"}, 403: {"description": "Teacher access required"}, 200: {"description": "Submission rejected"}, 400: {"description": "Invalid reason"}, 404: {"description": "Submission not found"}, 409: {"description": "Submission already reviewed"}})
async def reject_submission(submission_id: str, data: dict, teacher_user: str = Depends(verify_teacher)):
    """Reject a pending submission once.

    Args:
        submission_id: Pending submission ID.
        data: Optional reason (up to 500 characters).
        teacher_user: Authenticated reviewer.
    Returns:
        An ok status.
    Raises:
        HTTPException: Invalid input, failed authorization, missing submission,
            or prior review."""
    submission = await _get_submission(submission_id)
    if submission["status"] != "pending":
        raise HTTPException(status_code=409, detail="Submission has already been reviewed.")  # i18n: user-facing error message
    reason = data.get("reason")
    if reason is not None and not isinstance(reason, str):
        raise HTTPException(status_code=400, detail="Invalid reason.")  # i18n: user-facing error message
    reason = (reason or "").strip()[:500]

    def _reject(conn):
        """Update only while pending so just one review can commit."""
        claimed = conn.execute(
            "UPDATE flashcard_submissions SET status = 'rejected', reviewed_by = ?, reviewed_at = datetime('now'), reason = ? WHERE id = ? AND status = 'pending'",
            (teacher_user, reason or None, submission_id))
        if claimed.rowcount != 1:
            current = conn.execute(
                "SELECT status FROM flashcard_submissions WHERE id = ?", (submission_id,)).fetchone()
            return "not_found" if current is None else "reviewed"
        conn.commit()
        return "ok"

    result = await db_run(_reject)
    if result == "not_found":
        raise HTTPException(status_code=404, detail="Submission not found.")  # i18n: user-facing error message
    if result == "reviewed":
        raise HTTPException(status_code=409, detail="Submission has already been reviewed.")  # i18n: user-facing error message
    return {"status": "ok"}


@router.post("/api/flashcards/submit",
             summary="Submit a flashcard deck for teacher approval",
             description="Submits a student's card list for teacher approval. Send a stable client_submission_id to replay the same submission after offline retries; the response reports its current status.",
             tags=["Flashcards"],
             response_model=dict,
             responses={401: {"description": "Unauthorized"}, 200: {"description": "Submission created or replayed"}, 400: {"description": "Invalid title, cards, or client submission id"}, 409: {"description": "Client submission id reused by another owner or payload"}})
async def submit_deck(data: dict, student_id: str = Depends(verify_student)):
    """Save or replay a submission by its stable client ID.

    Args:
        data: Title, cards, and optional deck_id and client_submission_id.
        student_id: Authenticated submission owner.
    Returns:
        Submission id, current status, and source deck_id.
    Raises:
        HTTPException: Invalid input, missing authentication, or a client ID
            reused with another owner or payload."""
    title = validate_title(data.get("title"))
    cards = validate_cards(data.get("cards"))
    deck_id = data.get("deck_id")
    if deck_id is not None and not isinstance(deck_id, str):
        raise HTTPException(status_code=400, detail="Invalid deck id.")  # i18n: user-facing error message
    deck_id = (deck_id or "").strip() or None
    client_submission_id = data.get("client_submission_id")
    if client_submission_id is not None:
        if (not isinstance(client_submission_id, str)
                or not client_submission_id.strip()
                or len(client_submission_id.strip()) > 128
                or not client_submission_id.strip().isprintable()):
            raise HTTPException(status_code=400, detail="Invalid client submission id.")  # i18n: user-facing error message
        client_submission_id = client_submission_id.strip()

    fingerprint = (submission_fingerprint(title, deck_id, cards)
                   if client_submission_id is not None else None)
    cards_json = json.dumps(cards, ensure_ascii=False, separators=(",", ":"))
    generated_id = uuid.uuid4().hex

    def _save(conn):
        """Insert once or return the matching prior request in one transaction."""
        if client_submission_id is None:
            conn.execute(
                "INSERT INTO flashcard_submissions (id, student_id, deck_id, title, cards_json, status) VALUES (?, ?, ?, ?, ?, 'pending')",
                (generated_id, student_id, deck_id, title, cards_json))
            conn.commit()
            return {"id": generated_id, "status": "pending", "deck_id": deck_id}

        conn.execute(
            """INSERT INTO flashcard_submissions
               (id, student_id, deck_id, client_submission_id, request_fingerprint,
                title, cards_json, status)
               VALUES (?, ?, ?, ?, ?, ?, ?, 'pending')
               ON CONFLICT(client_submission_id) DO NOTHING""",
            (generated_id, student_id, deck_id, client_submission_id, fingerprint,
             title, cards_json))
        existing = conn.execute(
            "SELECT id, student_id, deck_id, status, request_fingerprint FROM flashcard_submissions WHERE client_submission_id = ?",
            (client_submission_id,)).fetchone()
        if (existing is None or existing["student_id"] != student_id
                or existing["request_fingerprint"] != fingerprint):
            conn.commit()
            return {"error": "collision"}
        result = {"id": existing["id"], "status": existing["status"],
                  "deck_id": existing["deck_id"]}
        conn.commit()
        return result

    result = await db_run(_save)
    if result.get("error") == "collision":
        raise HTTPException(status_code=409, detail="Client submission id already used.")  # i18n: user-facing error message
    return result


@router.get("/api/flashcards/my-submissions",
            summary="List a student's own submissions",
            description="Returns the calling student's submissions with status and review reason, newest first.",
            tags=["Flashcards"],
            response_model=list,
            responses={401: {"description": "Unauthorized"}, 200: {"description": "List of the student's submissions"}})
async def my_submissions(student_id: str = Depends(verify_student)):
    """List submissions belonging to the authenticated student.

    Args:
        student_id: Authenticated submission owner.
    Returns:
        Owned submissions with client IDs, status, and review reason.
    Raises:
        HTTPException: 401 without authentication."""
    rows = await db_fetch(
        "SELECT id, client_submission_id, deck_id, title, status, reason, created_at FROM flashcard_submissions "
        "WHERE student_id = ? ORDER BY created_at DESC",
        (student_id,))
    return [dict(row) for row in rows]

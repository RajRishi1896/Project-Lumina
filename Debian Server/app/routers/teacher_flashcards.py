"""Teacher flashcard deck CRUD and published deck reads."""
import uuid
from fastapi import APIRouter, Depends, HTTPException, Query
from app.async_db import db_exec, db_fetch, db_fetch_one, db_run
from app.dependencies import verify_teacher, verify_student
from app.routers.flashcard_helpers import validate_cards, validate_title

router = APIRouter()

def _group_decks(rows) -> list[dict]:
    """Group JOINed deck/card rows into ordered deck dicts with card lists.

    Args:
        rows: Rows from a flashcard_decks LEFT JOIN flashcards query,
            ordered so each deck's cards appear contiguously by position.

    Returns:
        Deck dicts in first-seen order, each with title, topic_id,
        created_at, and its non-null cards.
    """
    decks: dict[str, dict] = {}
    for r in rows:
        d = decks.setdefault(r["id"], {
            "id": r["id"], "title": r["title"], "topic_id": r["topic_id"] or "",
            "created_at": r["created_at"], "cards": [],
        })
        if r["front"] is not None:
            d["cards"].append({"front": r["front"], "back": r["back"]})
    return list(decks.values())


@router.post("/api/teacher/flashcards/decks",
             summary="Create a flashcard deck",
             description="Creates a published deck owned by the calling teacher. topic_id is optional but must exist in resource_topics when given.",
             tags=["Flashcards"],
             response_model=dict,
             responses={201: {"description": "Deck created"}, 400: {"description": "Invalid title or topic"}})
async def create_deck(data: dict, teacher_user: str = Depends(verify_teacher)):
    """Create a new flashcard deck.

    Args:
        data: Dict with title and optional topic_id.
        teacher_user: Authenticated teacher username.

    Returns:
        Dict with the new deck id.
    """
    title = validate_title(data.get("title"))
    topic_id = (data.get("topic_id") or "").strip()
    found = await db_fetch_one("SELECT id FROM resource_topics WHERE id = ?", (topic_id,))
    if topic_id and not found:
        raise HTTPException(status_code=400, detail="Topic does not exist.")  # i18n: user-facing error message
    deck_id = uuid.uuid4().hex
    await db_exec(
        "INSERT INTO flashcard_decks (id, title, topic_id, created_by, published) VALUES (?, ?, ?, ?, 1)",
        (deck_id, title, topic_id or None, teacher_user))
    return {"id": deck_id}


@router.get("/api/teacher/flashcards/decks",
            summary="List the teacher's flashcard decks",
            description="Returns all decks created by the calling teacher, each with its cards and card count, newest first.",
            tags=["Flashcards"],
            response_model=list,
            responses={200: {"description": "List of decks with cards"}})
async def list_decks(teacher_user: str = Depends(verify_teacher)):
    """List decks owned by the calling teacher.

    Returns:
        List of decks with title, topic_id, created_at, card_count, and cards.
    """
    rows = await db_fetch(
        "SELECT d.id, d.title, d.topic_id, d.created_at, c.front, c.back, c.position "
        "FROM flashcard_decks d LEFT JOIN flashcards c ON c.deck_id = d.id "
        "WHERE d.created_by = ? ORDER BY d.created_at DESC, c.position ASC",
        (teacher_user,))
    decks = _group_decks(rows)
    for d in decks:
        d["card_count"] = len(d["cards"])
    return decks


async def _own_deck(deck_id: str, teacher_user: str):
    """Fetch a deck row, raising 404 if missing or not owned by the teacher.

    Returns:
        The deck row as a dict.
    """
    deck = await db_fetch_one("SELECT * FROM flashcard_decks WHERE id = ?", (deck_id,))
    if not deck:
        raise HTTPException(status_code=404, detail="Deck not found.")  # i18n: user-facing error message
    if deck["created_by"] != teacher_user:
        raise HTTPException(status_code=403, detail="You can only edit your own decks.")  # i18n: user-facing error message
    return deck


@router.put("/api/teacher/flashcards/decks/{deck_id}",
            summary="Rename a flashcard deck",
            description="Updates the title and optional topic of a deck owned by the calling teacher.",
            tags=["Flashcards"],
            response_model=dict,
            responses={200: {"description": "Deck renamed"}, 400: {"description": "Invalid title or topic"}, 403: {"description": "Deck owned by another teacher"}, 404: {"description": "Deck not found"}})
async def update_deck(deck_id: str, data: dict, teacher_user: str = Depends(verify_teacher)):
    """Rename a deck and optionally reassign its topic.

    Raises:
        HTTPException: 404 if missing, 403 if owned by another teacher.
    """
    await _own_deck(deck_id, teacher_user)
    title = validate_title(data.get("title"))
    topic_id = (data.get("topic_id") or "").strip()
    if topic_id:
        found = await db_fetch_one("SELECT id FROM resource_topics WHERE id = ?", (topic_id,))
        if not found:
            raise HTTPException(status_code=400, detail="Topic does not exist.")  # i18n: user-facing error message
    await db_exec("UPDATE flashcard_decks SET title = ?, topic_id = ? WHERE id = ?",
                  (title, topic_id or None, deck_id))
    return {"status": "ok"}


@router.delete("/api/teacher/flashcards/decks/{deck_id}",
               summary="Delete a flashcard deck",
               description="Deletes a deck and all its cards. Only the owning teacher can delete it.",
               tags=["Flashcards"],
               response_model=dict,
               responses={200: {"description": "Deck deleted"}, 403: {"description": "Deck owned by another teacher"}, 404: {"description": "Deck not found"}})
async def delete_deck(deck_id: str, teacher_user: str = Depends(verify_teacher)):
    """Delete a deck and its cards in one transaction.

    Raises:
        HTTPException: 404 if missing, 403 if owned by another teacher.
    """
    await _own_deck(deck_id, teacher_user)
    def _delete_deck(conn):
        """Delete the deck row and all its cards within one transaction."""
        conn.execute("DELETE FROM flashcards WHERE deck_id = ?", (deck_id,))
        conn.execute("DELETE FROM flashcard_decks WHERE id = ?", (deck_id,))
        conn.commit()
    await db_run(_delete_deck)
    return {"status": "ok"}


@router.put("/api/teacher/flashcards/decks/{deck_id}/cards",
            summary="Replace all cards in a deck",
            description="Replaces the full card list of a deck owned by the calling teacher. Cards are validated (1..100, non-empty front/back, max 200 characters each).",
            tags=["Flashcards"],
            response_model=dict,
            responses={200: {"description": "Cards replaced"}, 400: {"description": "Invalid cards"}, 403: {"description": "Deck owned by another teacher"}, 404: {"description": "Deck not found"}})
async def replace_cards(deck_id: str, data: dict, teacher_user: str = Depends(verify_teacher)):
    """Replace all cards of a deck.

    Raises:
        HTTPException: 404 if missing, 403 if owned by another teacher, 400 on invalid cards.
    """
    await _own_deck(deck_id, teacher_user)
    cards = validate_cards(data.get("cards"))
    def _replace_cards(conn):
        """Delete existing cards and insert the new list in one transaction."""
        conn.execute("DELETE FROM flashcards WHERE deck_id = ?", (deck_id,))
        conn.executemany(
            "INSERT INTO flashcards (id, deck_id, front, back, position) VALUES (?, ?, ?, ?, ?)",
            [(uuid.uuid4().hex, deck_id, c["front"], c["back"], i) for i, c in enumerate(cards)])
        conn.commit()
    await db_run(_replace_cards)
    return {"status": "ok", "card_count": len(cards)}


@router.get("/api/flashcards/decks",
            summary="List published flashcard decks",
            description="Returns published decks with their full cards, optionally filtered by topic_id. Used by the app to sync deck content.",
            tags=["Flashcards"],
            response_model=list,
            responses={200: {"description": "List of published decks with cards"}})
async def published_decks(topic_id: str = Query(None, description="Filter by resource topic id"),
                          student_id: str = Depends(verify_student)):
    """List published decks with full cards.

    Returns:
        List of decks with title, topic_id, created_at, and cards.
    """
    sql = ("SELECT d.id, d.title, d.topic_id, d.created_at, c.front, c.back, c.position "
           "FROM flashcard_decks d LEFT JOIN flashcards c ON c.deck_id = d.id "
           "WHERE d.published = 1")
    params: tuple = ()
    if topic_id:
        sql += " AND d.topic_id = ?"
        params = (topic_id,)
    sql += " ORDER BY d.created_at DESC, c.position ASC"
    rows = await db_fetch(sql, params)
    return _group_decks(rows)

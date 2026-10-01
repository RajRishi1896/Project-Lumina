"""Shared validation and fingerprint helpers for flashcard routes."""
import hashlib
import json

from fastapi import HTTPException

MAX_TITLE = 120
MAX_CARD_TEXT = 200
MAX_CARDS = 100


def validate_title(title) -> str:
    """Normalize and validate a deck title, returning a client error for bad types."""
    if not isinstance(title, str):
        raise HTTPException(status_code=400, detail="Title is required.")  # i18n: user-facing error message
    title = title.strip()
    if not title:
        raise HTTPException(status_code=400, detail="Title is required.")  # i18n: user-facing error message
    if len(title) > MAX_TITLE:
        raise HTTPException(status_code=400, detail=f"Title too long (max {MAX_TITLE} characters).")  # i18n: user-facing error message
    return title


def validate_cards(cards) -> list[dict]:
    """Validate a card list and return normalized front/back dictionaries."""
    if not isinstance(cards, list) or not cards:
        raise HTTPException(status_code=400, detail="At least one card is required.")  # i18n: user-facing error message
    if len(cards) > MAX_CARDS:
        raise HTTPException(status_code=400, detail=f"Too many cards (max {MAX_CARDS}).")  # i18n: user-facing error message
    cleaned = []
    for index, card in enumerate(cards):
        if not isinstance(card, dict):
            raise HTTPException(status_code=400, detail=f"Card {index + 1} needs both front and back text.")  # i18n: user-facing error message
        front = card.get("front")
        back = card.get("back")
        if not isinstance(front, str) or not isinstance(back, str):
            raise HTTPException(status_code=400, detail=f"Card {index + 1} needs both front and back text.")  # i18n: user-facing error message
        front = front.strip()
        back = back.strip()
        if not front or not back:
            raise HTTPException(status_code=400, detail=f"Card {index + 1} needs both front and back text.")  # i18n: user-facing error message
        if len(front) > MAX_CARD_TEXT or len(back) > MAX_CARD_TEXT:
            raise HTTPException(status_code=400, detail=f"Card {index + 1} text too long (max {MAX_CARD_TEXT} characters).")  # i18n: user-facing error message
        cleaned.append({"front": front, "back": back})
    return cleaned


def submission_fingerprint(title: str, deck_id: str | None, cards: list[dict]) -> str:
    """Fingerprint normalized request fields used to identify a submission replay."""
    payload = json.dumps(
        {"title": title, "deck_id": deck_id, "cards": cards},
        ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()

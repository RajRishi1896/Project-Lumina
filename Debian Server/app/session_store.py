"""In-memory session cache and database-backed token lifecycle helpers."""
import secrets
import time
from datetime import datetime, timedelta, timezone

from app.async_db import db_run

# ponytail: per-token session cache. Avoids DB hit on every authenticated request.
# TTL 60s, max 2000 entries. Upgrade to Redis-backed if multi-node.
_session_cache: dict[str, tuple[dict, float] | tuple[dict, float, str | float | int | None]] = {}
_SESSION_CACHE_TTL = 60  # seconds
_SESSION_CACHE_MAX = 2000


def _is_expiry_passed(expiry: str | float | int | None, now: float) -> bool:
    """Return True when a session expiry timestamp or ISO string has passed."""
    if expiry is None:
        return False
    if isinstance(expiry, (int, float)):
        return now >= float(expiry)
    try:
        dt = datetime.fromisoformat(str(expiry).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return now >= dt.timestamp()
    except (ValueError, TypeError):
        return True


def _cache_get(token: str) -> dict | None:
    """Return a cached session dict for ``token``, or None if absent/expired."""
    entry = _session_cache.get(token)
    if entry is not None:
        now = time.time()
        user = entry[0]
        cached_at = entry[1]
        expiry = entry[2] if len(entry) > 2 else user.get("expiry")
        if (now - cached_at) < _SESSION_CACHE_TTL and not _is_expiry_passed(expiry, now):
            return user
    _session_cache.pop(token, None)
    return None


def _cache_put(token: str, user: dict, expiry: str | float | int | None = None):
    """Store a session in the cache, evicting stale or oldest entries when over the cap."""
    now = time.time()
    effective_expiry = expiry if expiry is not None else user.get("expiry")
    if _is_expiry_passed(effective_expiry, now):
        _session_cache.pop(token, None)
        return
    _session_cache.pop(token, None)
    _session_cache[token] = (user, now, effective_expiry)
    if len(_session_cache) > _SESSION_CACHE_MAX:
        cutoff = now - _SESSION_CACHE_TTL
        stale = [
            k for k, v in _session_cache.items()
            if v[1] < cutoff or _is_expiry_passed(v[2] if len(v) > 2 else v[0].get("expiry"), now)
        ]
        for k in stale:
            _session_cache.pop(k, None)
        if len(_session_cache) > _SESSION_CACHE_MAX:
            # ponytail: evict oldest quarter (or enough to bring size within cap)
            evict_count = max(len(_session_cache) - _SESSION_CACHE_MAX, _SESSION_CACHE_MAX // 4)
            oldest = sorted(_session_cache.items(), key=lambda item: item[1][1])[:evict_count]
            for k, _ in oldest:
                if k != token or len(_session_cache) > _SESSION_CACHE_MAX:
                    _session_cache.pop(k, None)


def _cache_invalidate_user(username: str):
    """Drop every cached session belonging to ``username``."""
    to_del = [k for k, v in _session_cache.items() if v[0].get("username") == username]
    for k in to_del:
        _session_cache.pop(k, None)


def _is_session_stale(dt_str: str | None, minutes: int = 5) -> bool:
    """Check if a datetime string is older than the given threshold."""
    if dt_str is None:
        return True
    try:
        dt = datetime.strptime(dt_str, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc) - dt > timedelta(minutes=minutes)
    except (ValueError, TypeError):
        return True


async def generate_session_token(username: str, role: str) -> dict:
    """Create a session token, refresh token, and persistent key for a user.

    Invalidates any existing cached sessions for this user, then inserts
    new rows into ``sessions``, ``refresh_tokens``, and ``persistent_keys``.
    Used tokens are removed and each table keeps the newest five rows.

    Args:
        username: The authenticated user's username.
        role: The user's role (``admin``, ``teacher``, or ``student``).

    Returns:
        Dict with ``session_token``, ``refresh_token``, and ``persistent_key``.
    """
    _cache_invalidate_user(username)
    stoken = f"LUMINA_HUB-{secrets.token_urlsafe(32)}"
    rtoken = f"LUMINA_REF-{secrets.token_urlsafe(32)}"
    ptoken = f"LUMINA_PER-{secrets.token_urlsafe(32)}"

    def _create_tokens(conn):
        """Insert new tokens and prune each table to the newest five rows."""
        for table in ("sessions", "refresh_tokens", "persistent_keys"):
            conn.execute(f"DELETE FROM {table} WHERE username = ? AND used = 1", (username,))
        conn.execute("INSERT INTO sessions (token, username, role, used, expiry) VALUES (?, ?, ?, 0, datetime('now', '+1 day'))", (stoken, username, role))
        conn.execute("INSERT INTO refresh_tokens (token, username, role, expires_at) VALUES (?, ?, ?, datetime('now', '+7 days'))", (rtoken, username, role))
        conn.execute("INSERT INTO persistent_keys (token, username, role, expires_at) VALUES (?, ?, ?, datetime('now', '+365 days'))", (ptoken, username, role))
        for table in ("sessions", "refresh_tokens", "persistent_keys"):
            conn.execute(
                f"DELETE FROM {table} WHERE username = ? AND rowid NOT IN "
                f"(SELECT rowid FROM {table} WHERE username = ? ORDER BY rowid DESC LIMIT 5)",
                (username, username),
            )
        conn.commit()
    await db_run(_create_tokens)
    return {"session_token": stoken, "refresh_token": rtoken, "persistent_key": ptoken}


async def invalidate_tokens_for_user(username: str):
    """Clear all session, refresh, and persistent tokens for a user.

    Removes cached entries from the in-memory session cache and deletes
    all token rows from the database, effectively logging the user out.

    Args:
        username: The user whose tokens should be invalidated.
    """
    _cache_invalidate_user(username)
    def _delete_tokens(conn):
        """Delete all session/refresh/persistent rows for the user in one transaction."""
        conn.execute("DELETE FROM sessions WHERE username = ?", (username,))
        conn.execute("DELETE FROM refresh_tokens WHERE username = ?", (username,))
        conn.execute("DELETE FROM persistent_keys WHERE username = ?", (username,))
        conn.commit()
    await db_run(_delete_tokens)
    _cache_invalidate_user(username)

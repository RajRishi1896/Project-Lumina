"""Short-lived pairing codes and per-device HMAC keys.

A pairing code is shown by an admin and typed on the student device. It lives
in memory for five minutes, so a hub restart cancels outstanding codes without
leaving stale rows behind. The redeemed device key is stored in the hub
database; it signs request tokens and is not a password (it never authenticates
a login, and revoking the row disables it).
"""

import secrets
import time

from app.async_db import db_exec, db_fetch, db_fetch_one, db_run

PAIRING_TTL_SECONDS = 300
_CODE_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
_pairings: dict[str, float] = {}
_key_cache: dict[str, str] = {}
_revoked_ids: set[str] = set()


def reset_cache() -> None:
    """Forget cached device keys, revocations, and outstanding pairing codes."""
    _pairings.clear()
    _key_cache.clear()
    _revoked_ids.clear()


def create_pairing_code() -> tuple[str, int]:
    """Create a six-character code and return it with its lifetime in seconds."""
    now = time.time()
    for code, expires in tuple(_pairings.items()):
        if expires <= now:
            _pairings.pop(code, None)
    code = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(6))
    _pairings[code] = now + PAIRING_TTL_SECONDS
    return code, PAIRING_TTL_SECONDS


async def register_device(name: str) -> dict:
    """Create a paired device row and return its credentials."""
    device_id = "DEV-" + secrets.token_hex(8)
    key = secrets.token_urlsafe(32)
    normalized = (name or "").strip()[:80] or "Student device"
    await db_exec(
        "INSERT INTO remote_devices (id, name, device_key) VALUES (?, ?, ?)",
        (device_id, normalized, key),
    )
    _key_cache[device_id] = key
    return {"device_id": device_id, "device_key": key}


async def redeem_pairing_code(code: str, device_name: str) -> dict | None:
    """Consume a valid code and register a device, or return None."""
    normalized = (code or "").strip().upper()
    expires = _pairings.pop(normalized, None)
    if expires is None or expires <= time.time():
        return None

    return await register_device(device_name)


async def device_key(device_id: str) -> str | None:
    """Return the signing key for an active device, or None when revoked."""
    if device_id in _revoked_ids:
        return None
    cached = _key_cache.get(device_id)
    if cached is not None:
        return cached
    row = await db_fetch_one(
        "SELECT device_key FROM remote_devices WHERE id = ? AND revoked = 0",
        (device_id,),
    )
    if row is None or device_id in _revoked_ids:
        return None
    _key_cache[device_id] = row["device_key"]
    return row["device_key"]


async def list_devices() -> list[dict]:
    """Return paired devices without their keys."""
    rows = await db_fetch(
        "SELECT id, name, created_at, revoked FROM remote_devices ORDER BY created_at"
    )
    return [dict(row) for row in rows]


async def revoke_device(device_id: str) -> bool:
    """Revoke one device and drop its cached key after the DB update."""
    _revoked_ids.add(device_id)
    _key_cache.pop(device_id, None)
    await db_exec("UPDATE remote_devices SET revoked = 1 WHERE id = ?", (device_id,))
    _key_cache.pop(device_id, None)
    row = await db_fetch_one("SELECT revoked FROM remote_devices WHERE id = ?", (device_id,))
    return row is not None and bool(row["revoked"])


async def clear_revoked_devices() -> int:
    """Delete every revoked device row and return how many were removed."""
    def _delete(conn):
        cur = conn.execute("DELETE FROM remote_devices WHERE revoked = 1")
        conn.commit()
        return cur.rowcount
    return int(await db_run(_delete))

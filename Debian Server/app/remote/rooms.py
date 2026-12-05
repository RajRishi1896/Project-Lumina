"""Short-lived signaling rooms shared by a student device and the hub.

A room is created over an authenticated HTTP call, carries the device ID that
created it, and is consumed by the first WebSocket that presents a matching
school token. Rooms live in memory: a hub restart cancels signaling, which is
correct because the tunnel URL changes too.
"""

import secrets
import time

ROOM_TTL_SECONDS = 120
_rooms: dict[str, dict] = {}


def create_room(device_id: str) -> tuple[str, int]:
    """Create a one-use room and return its ID and lifetime."""
    now = time.time()
    for room_id, entry in tuple(_rooms.items()):
        if entry["expires"] <= now:
            _rooms.pop(room_id, None)
    room_id = secrets.token_urlsafe(12)
    _rooms[room_id] = {
        "device_id": device_id,
        "expires": now + ROOM_TTL_SECONDS,
    }
    return room_id, ROOM_TTL_SECONDS


def take_room(room_id: str, device_id: str) -> bool:
    """Consume a room when it belongs to this device and has not expired."""
    entry = _rooms.pop(room_id, None)
    if entry is None or entry["expires"] <= time.time():
        return False
    return entry["device_id"] == device_id


def reset() -> None:
    """Drop all rooms (tests and shutdown)."""
    _rooms.clear()

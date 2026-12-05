"""Persisted remote-access state in ``data/tunnel_state.json``.

The hub runs on hardware that loses power without warning, so writes go to a
temporary file and are renamed into place. Nothing secret lives here: the
admin opt-in flag and the currently published public endpoints only.

Module-level caching keeps the request path off the disk. Callers that change
the state use :func:`save`; startup calls :func:`load` once.
"""

import json
import os
import tempfile
import time
from pathlib import Path

_DEFAULT = {
    "enabled": False,
    "tunnel_url": None,
    "wan_url": None,
    "wan_usable": False,
    "updated_at": 0,
}

_cache: dict | None = None


def _path() -> Path:
    """Return the state path relative to the hub working directory."""
    return Path("data") / "tunnel_state.json"


def load(*, refresh: bool = False) -> dict:
    """Return the cached state, reading the file once or on demand."""
    global _cache
    if _cache is not None and not refresh:
        return dict(_cache)
    state = dict(_DEFAULT)
    try:
        with open(_path(), encoding="utf-8") as handle:
            state.update(json.load(handle))
    except (OSError, ValueError):
        pass
    _cache = state
    return dict(state)


def save(**changes) -> dict:
    """Merge ``changes`` into the state and write it atomically."""
    global _cache
    state = load()
    state.update(changes)
    state["updated_at"] = int(time.time())
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(state, stream)
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    except OSError:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise
    _cache = state
    return dict(state)


def reset() -> None:
    """Drop the cache so the next read reflects the current working directory."""
    global _cache
    _cache = None

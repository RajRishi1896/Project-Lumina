"""Stable hub identity for remote access.

Generated once per hub and stored in ``data/remote_identity.json`` with mode
0600. ``school_id`` is the public lookup key; ``publish_secret`` authenticates
the hub to the Cloudflare Worker; ``device_secret`` signs nothing on its own
(per-device keys do that) and exists so the identity file can be rotated as a
unit.

Rotating this file invalidates every paired device and the Worker publisher.
"""

import json
import os
import secrets
from pathlib import Path

_cache: dict | None = None


def _path() -> Path:
    """Return the identity path relative to the hub working directory."""
    return Path("data") / "remote_identity.json"


def _new_identity() -> dict:
    """Generate a fresh identity with an unambiguous public school ID."""
    return {
        "school_id": "LUMINA-" + secrets.token_hex(4).upper(),
        "device_secret": secrets.token_urlsafe(32),
        "publish_secret": secrets.token_urlsafe(32),
    }


def load(*, refresh: bool = False) -> dict:
    """Return the cached identity, creating and persisting it on first use."""
    global _cache
    if _cache is not None and not refresh:
        return dict(_cache)
    path = _path()
    try:
        with open(path, encoding="utf-8") as handle:
            identity = json.load(handle)
        if not identity.get("school_id") or not identity.get("publish_secret"):
            raise ValueError("incomplete identity file")
    except (OSError, ValueError):
        identity = _new_identity()
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump(identity, stream, indent=2)
    _cache = identity
    return dict(identity)


def reset() -> None:
    """Drop the cache so tests can switch working directories."""
    global _cache
    _cache = None

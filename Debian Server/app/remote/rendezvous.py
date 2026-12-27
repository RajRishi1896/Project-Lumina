"""Publish the hub's current remote endpoints to the Cloudflare Worker.

Quick Tunnel URLs change on every restart. The Worker keeps ``resolve/<school
id>`` pointing at the newest URL so a student device can recover without
re-pairing. Publishing is opt-in: with no ``LUMINA_RENDEZVOUS_URL`` set, the
hub stays local-only and reports that in its status.

Uses ``urllib`` on a worker thread: one request per tunnel start does not
justify another HTTP dependency.
"""

import asyncio
import json
import logging
import os
import urllib.error
import urllib.request

from app.remote import identity, state

logger = logging.getLogger("lumina.remote")

REQUEST_TIMEOUT_SECONDS = 8


def configured() -> bool:
    """Whether an operator configured a rendezvous endpoint."""
    return bool(os.environ.get("LUMINA_RENDEZVOUS_URL", "").strip())


def _base_url() -> str:
    """Return the configured Worker origin without a trailing slash."""
    return os.environ.get("LUMINA_RENDEZVOUS_URL", "").strip().rstrip("/")


def _request(method: str, path: str, body: dict | None = None) -> bool:
    """Send one authenticated request to the Worker."""
    identity_data = identity.load()
    payload = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(
        f"{_base_url()}{path}",
        data=payload,
        method=method,
        headers={
            "Authorization": f"Bearer {identity_data['publish_secret']}",
            "Content-Type": "application/json",
            # Cloudflare blocks the default Python-urllib User-Agent (error 1010).
            "User-Agent": "LuminaHub/1.0",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
            return 200 <= response.status < 300
    except (urllib.error.URLError, OSError, ValueError) as error:
        logger.warning("rendezvous %s %s failed: %s", method, path, error)
        return False


async def publish() -> bool:
    """Publish the current endpoints; returns False when unconfigured or unreachable."""
    if not configured():
        return False
    current = state.load()
    if not current["enabled"]:
        return False
    identity_data = identity.load()
    body = {
        "school_id": identity_data["school_id"],
        "tunnel_url": current["tunnel_url"],
        "wan_url": current["wan_url"],
        "wan_usable": bool(current["wan_usable"]),
        "updated_at": current["updated_at"],
    }
    return await asyncio.to_thread(
        _request, "PUT", f"/publish/{identity_data['school_id']}", body
    )


async def unpublish() -> bool:
    """Remove this hub's record from the Worker."""
    if not configured():
        return False
    identity_data = identity.load()
    return await asyncio.to_thread(
        _request, "DELETE", f"/publish/{identity_data['school_id']}"
    )

"""Reject unauthenticated traffic arriving through a public remote entry point.

A request is remote when Cloudflare proxied it (``CF-Ray``), when its Host is a
``*.trycloudflare.com`` name, or when it names the WAN address the hub published
through UPnP. Local hotspot and loopback traffic keeps the existing behaviour.

Every remote request except pairing and public pages must carry
``X-Lumina-School-Token``. The token binds method, path, and query to a paired
device key, so a scanner cannot reach routers or the file tree by guessing a
path. Requests bridged from the WebRTC data channel arrive in-process and are
identified by a scope key instead of a header; a client cannot set that key.
"""

import logging
from urllib.parse import urlsplit

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

from app.remote import identity, state, tokens
from app.remote.devices import device_key

logger = logging.getLogger("lumina.remote")

_LOOPBACK = {"127.0.0.1", "::1"}

# Public pages and probes remain reachable so a new device can pair and the
# captive portal keeps working before it holds a token. Interactive API docs
# are deliberately absent: they map every route and schema, which is a gift to
# a scanner and no use to a student. They stay available on the LAN.
_EXEMPT_PREFIXES = (
    "/ping",
    "/generate_204",
    "/welcome",
    "/static/",
    "/lang/",
    "/tls/",
    "/favicon.ico",
    "/signaling/",
    "/remote/pair/",
)

# Teacher/admin web pages are LAN-only: remote access exists for the paired
# student app, not for administering the hub from the internet. Public welcome
# and error pages plus static assets stay reachable for the tunneled landing
# page and captive portal.
_LAN_ONLY_PATHS = frozenset({"/dashboard", "/index.html"})
_REMOTE_PUBLIC_STATIC_PAGES = frozenset({
    "welcome", "welcome.html", "error", "error.html",
})
_REMOTE_PUBLIC_STATIC_DIRS = ("css/", "js/", "assets/", "lang/", "fonts/")


def is_lan_only_path(path: str) -> bool:
    """Whether the path belongs to the LAN-only teacher/admin web portal."""
    normalized = path.rstrip("/") or "/"
    if normalized in _LAN_ONLY_PATHS:
        return True
    if not normalized.startswith("/static/"):
        return False
    relative = normalized[len("/static/"):]
    if ".." in relative:
        return True
    if relative in _REMOTE_PUBLIC_STATIC_PAGES:
        return False
    return not relative.startswith(_REMOTE_PUBLIC_STATIC_DIRS)


def is_remote(request) -> bool:
    """Whether the request reached the hub through a public entry point.

    Cloudflare headers are trusted only from the local tunnel process: on the
    hotspot any client can send them, and treating that as remote would lock a
    student out of the hub with a header they should not control.
    """
    peer = request.client.host if request.client else ""
    if peer in _LOOPBACK and (
        request.headers.get("CF-Ray")
        or request.headers.get("CF-Connecting-IP")
    ):
        return True
    host = request.url.hostname or ""
    if host.endswith(".trycloudflare.com"):
        return True
    # A Tier 3 request arrives on the plain public address, with no Cloudflare
    # header. Match the exact external address the hub published, so a LAN
    # address on another network is not mistaken for a public one.
    wan_url = state.load().get("wan_url")
    if wan_url:
        return host == (urlsplit(wan_url).hostname or "")
    return False


class RemoteAccessMiddleware(BaseHTTPMiddleware):
    """Enforce the remote opt-in flag and per-device request tokens."""

    async def dispatch(self, request, call_next):
        """Allow local traffic and signed remote traffic, reject the rest."""
        bridged = request.scope.get("lumina_p2p")
        if bridged:
            request.state.remote_device_id = bridged.get("device_id")
            if is_lan_only_path(request.url.path):
                return self._lan_only()
            return await call_next(request)

        if request.method == "OPTIONS" or not is_remote(request):
            return await call_next(request)

        request.state.remote = True
        remote_state = state.load()
        if not remote_state["enabled"]:
            return JSONResponse(
                {"error": "remote_access_disabled",
                 "message": "The hub has remote access turned off."},
                status_code=403,
            )

        path = request.url.path
        if is_lan_only_path(path):
            return self._lan_only()
        if any(path == prefix.rstrip("/") or path.startswith(prefix)
               for prefix in _EXEMPT_PREFIXES):
            return await call_next(request)

        supplied = request.headers.get("X-Lumina-School-Token", "")
        parsed = tokens.parse(supplied)
        if parsed is None:
            return self._reject("missing_token")

        key = await device_key(parsed[0])
        if key is None:
            return self._reject("unknown_device")
        verified = tokens.verify(
            supplied, key, request.method, path, request.url.query
        )
        if verified is None:
            return self._reject("invalid_token")

        request.state.remote_device_id = verified
        return await call_next(request)

    @staticmethod
    def _lan_only() -> JSONResponse:
        """Deny remote access to teacher/admin web pages."""
        return JSONResponse(
            {"error": "remote_admin_unavailable",
             "message": "Teacher and admin pages are available only on the local network."},
            status_code=403,
        )

    @staticmethod
    def _reject(reason: str) -> JSONResponse:
        """Return an opaque 401; the reason stays in the hub log."""
        logger.warning("remote request rejected: %s", reason)
        return JSONResponse(
            {"error": "remote_auth_required",
             "message": "Pair this device with the hub before using remote access."},
            status_code=401,
        )

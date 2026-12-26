"""Request ID, structured logging, and global rate limiting middleware.

Request ID: UUID per HTTP request, attached to response headers and stored
on request.state for audit/logging use.

Structured logging: Every request logged with method, path, status, duration,
request ID, and client IP.

Rate limiting: Per-IP sliding window. Applied globally with per-route overrides.
"""
import re
import time
import uuid
import logging
from collections import defaultdict
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

logger = logging.getLogger("lumina.middleware")

_LOOPBACK = {"127.0.0.1", "::1"}


def request_client_ip(request) -> str:
    """Return the calling address, preferring Cloudflare's original-client header.

    Tunneled requests reach the hub from loopback, so keying limits and logs on
    ``request.client`` would merge every remote student into one bucket. The
    header is trusted only when the TCP peer really is the local tunnel: on the
    LAN any client can send ``CF-Ray``/``CF-Connecting-IP`` and would otherwise
    mint a fresh rate-limit bucket, and exhaust someone else's, per request.
    """
    peer = request.client.host if request.client else ""
    if peer in _LOOPBACK and request.headers.get("CF-Ray"):
        return request.headers.get("CF-Connecting-IP") or "cf-unknown"
    return peer or "unknown"

# Client-supplied X-Request-ID values are only honoured when they are short
# opaque tokens: anything else (newlines, HTML, oversized blobs) would land in
# log output and response headers unfiltered.
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")

# ── Request ID ────────────────────────────────────────────────────────────────

class RequestIDMiddleware(BaseHTTPMiddleware):
    """Attach a UUID4 request ID to every request/response cycle.

    Stores on request.state.request_id for downstream use by audit(), error
    handlers, etc. Sets X-Request-ID response header.
    """
    async def dispatch(self, request, call_next):
        """Attach a request ID to state and response headers for downstream logging."""
        client_rid = request.headers.get("X-Request-ID")
        valid = client_rid is not None and _REQUEST_ID_RE.match(client_rid) is not None
        request_id = client_rid if valid else uuid.uuid4().hex[:12]
        request.state.request_id = request_id
        response = await call_next(request)
        response.headers["X-Request-ID"] = request_id
        return response


# ── Structured Request Logging ────────────────────────────────────────────────

class RequestLoggingMiddleware(BaseHTTPMiddleware):
    """Log every request with method, path, status, duration, IP, and request ID.

    Skips /ping and /generate_204 to reduce noise.
    """
    async def dispatch(self, request, call_next):
        """Time the request and log it with structured fields."""
        path = request.url.path
        if path in ("/ping", "/generate_204"):
            return await call_next(request)

        start = time.monotonic()
        client_ip = request_client_ip(request)
        request_id = getattr(request.state, "request_id", "-")

        try:
            response = await call_next(request)
        except Exception:
            duration_ms = (time.monotonic() - start) * 1000
            logger.error(
                "request_error method=%s path=%s ip=%s rid=%s dur=%.1fms",
                request.method, path, client_ip, request_id, duration_ms,
            )
            raise

        duration_ms = (time.monotonic() - start) * 1000

        level = logging.WARNING if response.status_code >= 400 else logging.INFO
        logger.log(
            level,
            "request method=%s path=%s status=%d ip=%s rid=%s dur=%.1fms",
            request.method, path, response.status_code, client_ip, request_id, duration_ms,
        )
        return response


# ── Global Rate Limiting ──────────────────────────────────────────────────────

# Per-route overrides: path_prefix → (limit, window_seconds)
# Auth routes excluded: auth.py has its own per-IP rate limiting.
ROUTE_RATE_LIMITS: dict[str, tuple[int, int]] = {
    "/api/upload": (20, 60),
    "/teacher/upload-zim": (5, 300),
    "/remote/pair": (10, 60),
    "/remote/pair-device": (10, 60),
    "/remote/enable": (5, 60),
    "/remote/pairing-code": (10, 60),
    # Media reads are a long-lived stream, not a page asset, so they get a
    # generous bucket instead of an exemption. Ten requests a second per
    # client bounds a disk flood without touching normal playback or Range
    # seeking. Byte rate and concurrency are still unbounded.
    "/files": (600, 60),
}


class RateLimitMiddleware(BaseHTTPMiddleware):
    """Per-IP sliding window rate limiter.

    Default: 200 requests/60s. Per-route overrides via ROUTE_RATE_LIMITS dict.
    Each override gets its own hit bucket per IP, so ordinary API traffic
    never counts against a route-specific limit (e.g. a teacher's normal
    catalog use must not exhaust the 5-per-300s ZIM upload budget).
    Returns 429 with Retry-After header when exceeded.

    In-memory only; resets on server restart. Good enough for a single-node hub
    serving 250 concurrent students.
    """

    def __init__(self, app, default_limit: int = 200, default_window: int = 60):
        super().__init__(app)
        self._default_limit = default_limit
        self._default_window = default_window
        # Keyed by (ip, bucket) where bucket is the matched ROUTE_RATE_LIMITS
        # prefix, or "" for the shared default bucket.
        self._hits: dict[tuple[str, str], list[float]] = defaultdict(list)
        self._max_buckets = 1000
        self._last_full_prune = time.time()

    def _bucket_for(self, path: str) -> tuple[int, int, str]:
        """Return (limit, window, bucket_key) for a request path."""
        for prefix, (limit, window) in ROUTE_RATE_LIMITS.items():
            if path == prefix or path.startswith(prefix + "/"):
                return limit, window, prefix
        return self._default_limit, self._default_window, ""

    def _prune_if_needed(self):
        """Periodic full sweep: removes stale buckets and empty lists."""
        now = time.time()
        # Full sweep every 60 seconds
        if now - self._last_full_prune < 60:
            return
        self._last_full_prune = now
        # Keep 2x the largest configured window so slow route buckets
        # (e.g. 300s ZIM uploads) are not pruned while still relevant.
        max_window = max(
            [self._default_window] + [w for (_l, w) in ROUTE_RATE_LIMITS.values()]
        )
        cutoff = now - (max_window * 2)
        stale = [key for key, ts_list in self._hits.items()
                 if not ts_list or ts_list[-1] < cutoff]
        for key in stale:
            del self._hits[key]
        if len(self._hits) > self._max_buckets:
            excess = len(self._hits) - self._max_buckets
            sorted_keys = sorted(self._hits.keys(),
                                 key=lambda k: self._hits[k][-1] if self._hits[k] else 0)
            for key in sorted_keys[:excess]:
                del self._hits[key]

    def _check(self, ip: str, path: str) -> tuple[bool, int]:
        """Check if request is allowed. Returns (allowed, retry_after_seconds)."""
        now = time.time()
        limit, window, bucket = self._bucket_for(path)

        cutoff = now - window
        hits = self._hits[(ip, bucket)]
        self._hits[(ip, bucket)] = hits = [t for t in hits if t > cutoff]

        if len(hits) >= limit:
            retry_after = int(hits[0] - cutoff) + 1
            return False, retry_after

        hits.append(now)
        self._prune_if_needed()
        return True, 0

    async def dispatch(self, request, call_next):
        """Enforce the per-IP rate limit, returning 429 with Retry-After when exceeded."""
        path = request.url.path
        # Static pages and probes stay exempt: they are small, public, and a
        # page load fans out into many of them. Media files are not exempt;
        # they fall through to the /files bucket below.
        if path.startswith("/static/") or path in ("/ping", "/generate_204"):
            return await call_next(request)
        # ZIM read paths are exempt (offline browsing); ZIM uploads are NOT:
        # they fall through to the /teacher/upload-zim (5, 300) override.
        # Search stays limited: it runs an FTS query, unlike an article read.
        if (path.startswith("/zim/") and request.method == "GET"
                and path != "/zim/search"):
            return await call_next(request)

        client_ip = request_client_ip(request)
        if not request.headers.get("CF-Ray") and client_ip in ("127.0.0.1", "::1"):
            return await call_next(request)
        allowed, retry_after = self._check(client_ip, path)

        if not allowed:
            return JSONResponse(
                {"error": "rate_limit_exceeded", "retry_after": retry_after},
                status_code=429,
                headers={
                    "Retry-After": str(retry_after),
                    "X-Content-Type-Options": "nosniff",
                    "X-Frame-Options": "DENY",
                    "Cache-Control": "no-cache, private",
                },
            )

        return await call_next(request)


# ── Request Body Cap ──────────────────────────────────────────────────────────

# An unauthenticated client can otherwise make the hub buffer an arbitrarily
# large JSON payload before Pydantic rejects it. Upload routes stream to disk
# and enforce their own per-file limits, so they are exempt.
MAX_JSON_BODY_BYTES = 2 * 1024 * 1024
_UPLOAD_PREFIXES = ("/teacher/upload", "/api/teacher/courses/")


class BodySizeLimitMiddleware:
    """Refuse request bodies above a cap before a router buffers them."""

    def __init__(self, app, max_bytes: int = MAX_JSON_BODY_BYTES,
                 exempt_prefixes: tuple[str, ...] = _UPLOAD_PREFIXES) -> None:
        self.app = app
        self._max = max_bytes
        self._exempt = exempt_prefixes

    async def __call__(self, scope, receive, send) -> None:
        """Reject an oversized declared length; truncate an undeclared one."""
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        if scope["path"].startswith(self._exempt):
            await self.app(scope, receive, send)
            return
        declared = dict(scope["headers"]).get(b"content-length")
        if declared and declared.isdigit() and int(declared) > self._max:
            response = JSONResponse({"error": "request_too_large"}, status_code=413)
            await response(scope, receive, send)
            return

        total = 0

        async def limited_receive():
            """Stop delivering bytes once the cap is crossed.

            Truncating instead of raising keeps the error path quiet: the
            router sees a short body and answers 4xx, and no oversized buffer
            is ever built. Chunked bodies therefore end as a validation error
            rather than a 413; the memory guarantee is the same.
            """
            nonlocal total
            message = await receive()
            if message["type"] == "http.request":
                total += len(message.get("body", b""))
                if total > self._max:
                    return {"type": "http.request", "body": b"", "more_body": False}
            return message

        await self.app(scope, limited_receive, send)

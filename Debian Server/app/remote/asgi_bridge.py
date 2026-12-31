"""In-process ASGI bridge for the WebRTC data channel.

The channel carries small JSON API calls, never downloads: a data channel is
not a byte-stream substitute for Range requests, and the tunnel handles media.
The bridge builds a normal ASGI scope, marks it as P2P so the remote guard
trusts it, and captures the response with a hard size cap so one student
cannot pin the hub's memory from a single message.
"""

import json

MAX_RESPONSE_BYTES = 256 * 1024
_ALLOWED_METHODS = {"GET", "POST", "PUT", "DELETE"}
_BLOCKED_PREFIXES = (
    "/files/",
    "/static/",
    "/zim/asset",
    "/zim/thumbnail",
)
_FORWARDED_HEADERS = ("authorization", "content-type", "accept")


async def call_app(app, *, method: str, path: str, query: str = "",  # noqa: PLR0913
                   headers: dict | None = None, body: bytes = b"",
                   device_id: str | None = None) -> tuple[int, dict, bytes]:
    """Invoke the FastAPI app in-process and return ``(status, headers, body)``."""
    method = (method or "GET").upper()
    if method not in _ALLOWED_METHODS:
        return 405, {"content-type": "application/json"}, _json_error(
            "method_not_allowed", "This method is not available over P2P."
        )
    if not path.startswith("/") or path.startswith("//"):
        return 400, {"content-type": "application/json"}, _json_error(
            "invalid_path", "The request path is invalid."
        )
    if any(path.startswith(prefix) for prefix in _BLOCKED_PREFIXES):
        return 413, {"content-type": "application/json"}, _json_error(
            "use_tunnel", "Files stream over the tunnel, not the data channel."
        )

    forwarded = {
        key.lower(): str(value)
        for key, value in (headers or {}).items()
        if key.lower() in _FORWARDED_HEADERS
    }
    raw_headers = [
        (key.encode("latin-1"), value.encode("latin-1"))
        for key, value in forwarded.items()
    ]
    consumed = False

    async def receive():
        """Deliver the request body exactly once."""
        nonlocal consumed
        if consumed:
            return {"type": "http.disconnect"}
        consumed = True
        return {"type": "http.request", "body": body, "more_body": False}

    status = 500
    response_headers: dict[str, str] = {}
    chunks: list[bytes] = []
    size = 0

    async def send(message):
        """Capture the response start line, headers, and body chunks."""
        nonlocal status, response_headers, size
        if message["type"] == "http.response.start":
            status = message["status"]
            response_headers = {
                key.decode("latin-1").lower(): value.decode("latin-1")
                for key, value in message.get("headers", [])
            }
        elif message["type"] == "http.response.body":
            chunk = message.get("body", b"")
            size += len(chunk)
            if size > MAX_RESPONSE_BYTES:
                raise _TooLarge()
            chunks.append(chunk)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": method,
        "scheme": "https",
        "path": path,
        "raw_path": path.encode("utf-8"),
        "query_string": (query or "").encode("latin-1"),
        "root_path": "",
        "headers": raw_headers,
        "client": ("127.0.0.1", 0),
        "server": ("hub", 8000),
        "lumina_p2p": {"device_id": device_id or ""},
    }

    try:
        await app(scope, receive, send)
    except _TooLarge:
        return 413, {"content-type": "application/json"}, _json_error(
            "response_too_large", "This response must use the tunnel."
        )
    except Exception:
        return 500, {"content-type": "application/json"}, _json_error(
            "p2p_bridge_failed", "The hub could not handle this request."
        )

    keep = {
        key: value for key, value in response_headers.items()
        if key in ("content-type", "cache-control", "etag", "last-modified")
    }
    return status, keep, b"".join(chunks)


class _TooLarge(Exception):
    """Raised internally when a response exceeds the data channel budget."""


def _json_error(code: str, message: str) -> bytes:
    """Serialize a small error payload the client can display."""
    return json.dumps({"error": code, "message": message}).encode("utf-8")

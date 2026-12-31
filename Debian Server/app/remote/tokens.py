"""Signed request tokens for paired remote devices.

Format: ``v1.<device_id>.<unix_seconds>.<nonce>.<signature>``. The signature
is HMAC-SHA256 over the method, path, query, timestamp, and nonce, keyed by
the device's pairing key. A captured token is useless for another path or
after the five-minute window, and the device key never travels on the wire.
"""

import base64
import hashlib
import hmac
import secrets
import time

TOKEN_TTL_SECONDS = 300

# Media is fetched by players that keep one header for the whole playback, so
# a five-minute token would break a longer video at the next Range request.
# Only read-only media prefixes get the longer window; API calls stay short.
MEDIA_TTL_SECONDS = 6 * 60 * 60
_MEDIA_PREFIXES = ("/files/", "/api/thumbnail/", "/zim/asset", "/zim/thumbnail")
_VERSION = "v1"


def _ttl_for(path: str) -> int:
    """Return the allowed token age for one request path."""
    return MEDIA_TTL_SECONDS if path.startswith(_MEDIA_PREFIXES) else TOKEN_TTL_SECONDS


def _encode(raw: bytes) -> str:
    """Base64url without padding so the token stays header-safe."""
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _signature(key: str, device_id: str, timestamp: str, nonce: str,  # noqa: PLR0913
               method: str, path: str, query: str) -> str:
    """Compute the canonical signature for one request."""
    message = "\n".join(
        (device_id, timestamp, nonce, method.upper(), path, query)
    ).encode("utf-8")
    digest = hmac.new(key.encode("utf-8"), message, hashlib.sha256).digest()
    return _encode(digest)


def issue(device_id: str, key: str, method: str, path: str,
          query: str = "") -> str:
    """Build a token for one request."""
    timestamp = str(int(time.time()))
    nonce = secrets.token_urlsafe(8)
    signature = _signature(key, device_id, timestamp, nonce, method, path, query)
    return f"{_VERSION}.{device_id}.{timestamp}.{nonce}.{signature}"


def parse(token: str) -> tuple[str, str, str, str] | None:
    """Return ``(device_id, timestamp, nonce, signature)`` or None when malformed."""
    if not token:
        return None
    parts = token.split(".")
    if len(parts) != 5 or parts[0] != _VERSION:
        return None
    _, device_id, timestamp, nonce, signature = parts
    if not device_id.startswith("DEV-") or not timestamp.isdigit():
        return None
    return device_id, timestamp, nonce, signature


def verify(token: str, key: str, method: str, path: str,
           query: str = "") -> str | None:
    """Return the device ID when the token matches this request, else None."""
    parsed = parse(token)
    if parsed is None:
        return None
    device_id, timestamp, nonce, signature = parsed
    age = abs(time.time() - int(timestamp))
    if age > _ttl_for(path):
        return None
    expected = _signature(key, device_id, timestamp, nonce, method, path, query)
    if not hmac.compare_digest(expected, signature):
        return None
    return device_id

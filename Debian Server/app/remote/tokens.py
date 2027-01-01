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
_MAX_SEEN_NONCES = 4096
_seen_nonces: dict[tuple[str, str], float] = {}


def reset_cache() -> None:
    """Forget consumed nonces between tests or process resets."""
    _seen_nonces.clear()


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
    """Validate a signed request; API tokens are single-use, media may repeat."""
    parsed = parse(token)
    if parsed is None:
        return None
    device_id, timestamp, nonce, signature = parsed
    now = time.time()
    ttl = _ttl_for(path)
    timestamp_value = int(timestamp)
    if abs(now - timestamp_value) > ttl:
        return None
    expected = _signature(key, device_id, timestamp, nonce, method, path, query)
    if not hmac.compare_digest(expected, signature):
        return None
    # Native media players reuse one header for Range requests, seeking, and
    # retries, so read-only media tokens stay repeatable within their TTL.
    if path.startswith(_MEDIA_PREFIXES):
        return device_id

    nonce_key = (device_id, nonce)
    previous_expiry = _seen_nonces.get(nonce_key)
    if previous_expiry is not None and previous_expiry > now:
        return None
    if len(_seen_nonces) >= _MAX_SEEN_NONCES:
        for seen_key, expires in tuple(_seen_nonces.items()):
            if expires <= now:
                _seen_nonces.pop(seen_key, None)
        if len(_seen_nonces) >= _MAX_SEEN_NONCES:
            # ponytail: bounded replay cache; evicting the oldest lets a
            # paired-device flood reopen a replay window. Raise only if needed.
            _seen_nonces.pop(next(iter(_seen_nonces)), None)
    _seen_nonces[nonce_key] = max(now, float(timestamp_value)) + ttl
    return device_id

"""Tier 2 peer engine: aiortc data channel bridged into the local ASGI app.

The channel carries request/response JSON only. Media and downloads stay on
the tunnel because a data channel cannot express HTTP Range streaming, and a
large binary response would have to be buffered whole in memory. Payloads are
capped at 128 KiB in each direction.

aiortc is optional at import time: a hub installed without it still boots and
serves Tiers 1, 3, and 4. Signaling reports the capability honestly.
"""

import asyncio
import json
import logging
import time
from collections import deque

from app.remote.asgi_bridge import call_app

try:  # pragma: no cover - exercised only where aiortc is installed
    from aiortc import (
        RTCConfiguration,
        RTCIceServer,
        RTCPeerConnection,
        RTCSessionDescription,
    )
    AIORTC_AVAILABLE = True
except ImportError:  # pragma: no cover - default on development machines
    AIORTC_AVAILABLE = False

logger = logging.getLogger("lumina.remote")

MAX_MESSAGE_BYTES = 128 * 1024
RATE_LIMIT_REQUESTS = 200
RATE_LIMIT_WINDOW_SECONDS = 60
# One bridge call can wait on the DB or a router. The rate limit alone allows a
# burst of 200 tasks per session, so a paired device could pin memory before
# any of them finishes. This bounds the queue instead.
MAX_INFLIGHT_REQUESTS = 8

STUN_SERVERS = (
    "stun:stun.l.google.com:19302",
    "stun:stun.mozilla.org:3478",
)

# Every peer connection holds sockets plus an ICE/DTLS state machine. Without
# a cap one paired device could open hundreds and exhaust a 2 GB hub. A refused
# device falls back to the tunnel, so this degrades rather than fails. Raise
# the limit only after measuring RSS on the target hardware.
MAX_PEER_SESSIONS = 16
MAX_PEER_SESSIONS_PER_DEVICE = 2

_active: dict[str, int] = {}
_active_total = 0


def reserve(device_id: str) -> bool:
    """Claim a peer-session slot, or report that the hub is at capacity."""
    global _active_total
    if _active_total >= MAX_PEER_SESSIONS:
        return False
    if _active.get(device_id, 0) >= MAX_PEER_SESSIONS_PER_DEVICE:
        return False
    _active[device_id] = _active.get(device_id, 0) + 1
    _active_total += 1
    return True


def release(device_id: str) -> None:
    """Return a slot claimed by :func:`reserve`."""
    global _active_total
    count = _active.get(device_id, 0)
    if count <= 0:
        return
    if count == 1:
        _active.pop(device_id, None)
    else:
        _active[device_id] = count - 1
    _active_total -= 1


def active_sessions() -> int:
    """Number of peer sessions currently holding a slot."""
    return _active_total


def reset_slots() -> None:
    """Drop every session slot (tests and shutdown)."""
    global _active_total
    _active.clear()
    _active_total = 0


def available() -> bool:
    """Whether this hub can terminate a WebRTC peer connection."""
    return AIORTC_AVAILABLE


class PeerSession:
    """One student device's reliable, ordered data channel."""

    def __init__(self, app, device_id: str) -> None:
        if not AIORTC_AVAILABLE:
            raise RuntimeError("aiortc is not installed")
        self._app = app
        self._device_id = device_id
        self._channel = None
        self._tasks: set[asyncio.Task] = set()
        self._hits: deque[float] = deque()
        self._closed = False
        configuration = RTCConfiguration(
            iceServers=[RTCIceServer(urls=list(STUN_SERVERS))]
        )
        self._pc = RTCPeerConnection(configuration)
        self._pc.on("datachannel")(self._on_datachannel)
        self._pc.on("connectionstatechange")(self._on_connection_state)

    @property
    def connected(self) -> bool:
        """Whether the peer transport reached the connected state."""
        return self._channel is not None and not self._closed

    @property
    def connection_state(self) -> str:
        """The aiortc connection state, or ``closed`` after teardown."""
        if self._closed:
            return "closed"
        return self._pc.connectionState

    def _on_datachannel(self, channel) -> None:
        """Accept the client-created channel and process its messages in order."""
        self._channel = channel
        channel.on("message")(self._on_message)
        logger.info("P2P data channel opened for %s", self._device_id)

    def _on_connection_state(self) -> None:
        """Log state changes and release resources on terminal states."""
        state = self._pc.connectionState
        logger.info("P2P connection %s: %s", self._device_id, state)
        if state in ("failed", "closed"):
            task = asyncio.create_task(self.close())
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    async def handle_offer(self, sdp: str) -> str:
        """Apply the student offer and return the hub answer SDP."""
        await self._pc.setRemoteDescription(
            RTCSessionDescription(sdp=sdp, type="offer")
        )
        answer = await self._pc.createAnswer()
        await self._pc.setLocalDescription(answer)
        return self._pc.localDescription.sdp

    def _on_message(self, message) -> None:
        """Rate-limit, then dispatch one channel message without blocking.

        The check happens here, not inside the task: aiortc delivers messages
        synchronously on the event loop, so a burst would otherwise create one
        task per message before any task could run and enforce its limit.
        """
        if self._closed or self._channel is None:
            return
        if not self._allow():
            self._reply({"id": None, "status": 429,
                         "error": "rate_limit_exceeded"})
            return
        if len(self._tasks) >= MAX_INFLIGHT_REQUESTS:
            self._reply({"id": None, "status": 429,
                         "error": "too_many_in_flight"})
            return
        task = asyncio.create_task(self._handle_message(message))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _handle_message(self, message) -> None:
        """Validate, rate limit, bridge through ASGI, and answer."""
        if self._closed or self._channel is None:
            return
        if isinstance(message, bytes):
            if len(message) > MAX_MESSAGE_BYTES:
                self._reply({"id": None, "status": 413,
                             "error": "request_too_large"})
                return
            message = message.decode("utf-8", "replace")
        if len(message) > MAX_MESSAGE_BYTES:
            self._reply({"id": None, "status": 413, "error": "request_too_large"})
            return

        try:
            payload = json.loads(message)
        except ValueError:
            self._reply({"id": None, "status": 400, "error": "invalid_json"})
            return
        if not isinstance(payload, dict):
            self._reply({"id": None, "status": 400, "error": "invalid_payload"})
            return

        request_id = payload.get("id")

        method = str(payload.get("method", "GET"))
        path = str(payload.get("path", ""))
        query = str(payload.get("query", ""))
        headers = payload.get("headers") or {}
        body = payload.get("body") or ""
        if not isinstance(headers, dict) or not isinstance(body, str):
            self._reply({"id": request_id, "status": 400,
                         "error": "invalid_payload"})
            return
        if len(body.encode("utf-8")) > MAX_MESSAGE_BYTES:
            self._reply({"id": request_id, "status": 413,
                         "error": "request_too_large"})
            return

        status, response_headers, response_body = await call_app(
            self._app,
            method=method,
            path=path,
            query=query,
            headers=headers,
            body=body.encode("utf-8"),
            device_id=self._device_id,
        )
        if len(response_body) > MAX_MESSAGE_BYTES:
            self._reply({"id": request_id, "status": 413,
                         "error": "response_too_large"})
            return
        self._reply({
            "id": request_id,
            "status": status,
            "headers": response_headers,
            "body": response_body.decode("utf-8", "replace"),
        })

    def _allow(self) -> bool:
        """Enforce 200 requests per minute per peer session."""
        now = time.monotonic()
        cutoff = now - RATE_LIMIT_WINDOW_SECONDS
        while self._hits and self._hits[0] < cutoff:
            self._hits.popleft()
        if len(self._hits) >= RATE_LIMIT_REQUESTS:
            return False
        self._hits.append(now)
        return True

    def _reply(self, payload: dict) -> None:
        """Send a JSON response when the channel is still open."""
        if self._channel is None or self._closed:
            return
        try:
            self._channel.send(json.dumps(payload))
        except Exception as error:
            logger.info("P2P send failed for %s: %s", self._device_id, error)

    async def close(self) -> None:
        """Close the peer connection and cancel in-flight bridge calls."""
        if self._closed:
            return
        self._closed = True
        for task in tuple(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        try:
            await self._pc.close()
        except Exception:
            pass

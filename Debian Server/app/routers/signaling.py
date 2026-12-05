"""Tier 2 signaling: one-use room that exchanges SDP and then goes away.

The student opens the WebSocket with its school token and sends one offer.
The hub answers with its own SDP (aiortc gathers ICE candidates into the
description, so no separate trickle exchange is required) and waits for the
peer connection to report ``connected``. The socket closes as soon as the data
channel is live: signaling is not a second control channel.
"""

import asyncio
import logging
import time

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.remote import devices, rooms, state, tokens, webrtc

logger = logging.getLogger("lumina.remote")

router = APIRouter()

CONNECT_TIMEOUT_SECONDS = 30
CONNECT_POLL_SECONDS = 0.2


@router.websocket("/signaling/{room_id}")
async def signaling(websocket: WebSocket, room_id: str) -> None:
    """Terminate the student's WebRTC offer and close once connected."""
    await websocket.accept()
    if not state.load()["enabled"]:
        await websocket.close(code=1008, reason="remote access is disabled")
        return
    if not webrtc.available():
        await websocket.close(code=1013, reason="peer transport unavailable")
        return

    token = websocket.query_params.get("token", "")
    parsed = tokens.parse(token)
    if parsed is None:
        await websocket.close(code=1008, reason="missing token")
        return
    device_id = parsed[0]
    key = await devices.device_key(device_id)
    if key is None or tokens.verify(
        token, key, "GET", f"/signaling/{room_id}"
    ) is None:
        await websocket.close(code=1008, reason="invalid token")
        return
    if not rooms.take_room(room_id, device_id):
        await websocket.close(code=1008, reason="room expired")
        return
    if not webrtc.reserve(device_id):
        logger.warning("P2P session refused for %s: at capacity", device_id)
        await websocket.close(code=1013, reason="peer sessions at capacity")
        return

    session = None
    try:
        session = webrtc.PeerSession(websocket.app, device_id)
        offer = await asyncio.wait_for(websocket.receive_json(), 15)
        if offer.get("type") != "offer" or not offer.get("sdp"):
            await websocket.close(code=1008, reason="offer required")
            return
        answer = await session.handle_offer(str(offer["sdp"]))
        await websocket.send_json({"type": "answer", "sdp": answer})

        deadline = time.monotonic() + CONNECT_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            if session.connection_state == "connected":
                await websocket.send_json({"type": "connected"})
                logger.info("P2P connected for %s; signaling closed", device_id)
                await websocket.close(code=1000)
                return
            if session.connection_state in ("failed", "closed"):
                break
            await asyncio.sleep(CONNECT_POLL_SECONDS)

        await websocket.close(code=1013, reason="peer connection did not establish")
    except (WebSocketDisconnect, asyncio.TimeoutError):
        logger.info("P2P signaling ended before connection for %s", device_id)
    except Exception as error:
        logger.info("P2P signaling failed for %s: %s", device_id, error)
        try:
            await websocket.close(code=1011)
        except Exception:
            pass
    finally:
        if session is not None:
            await session.close()
        webrtc.release(device_id)

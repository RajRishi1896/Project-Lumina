"""Remote access administration and pairing routes.

Enabling remote access is an explicit admin action: it starts the Quick Tunnel,
attempts a UPnP mapping, and publishes the endpoints to the rendezvous Worker.
Disabling reverses all three. Pairing exchanges a short code for a per-device
signing key; the key never expires on its own and is revoked per device.
"""

import asyncio
import logging
import os

from fastapi import APIRouter, Depends, HTTPException, Request

from app.audit import Action, audit
from app.dependencies import verify_admin, verify_user
from app.models_remote import (
    ClearRevokedDevicesResponse,
    PairDeviceRequest,
    PairingCodeResponse,
    PairRequest,
    PairResponse,
    RemoteActionResponse,
    RemoteStatus,
    SignalRoomResponse,
)
from app.remote import devices, heartbeat, identity, rendezvous, rooms, state, tunnel, webrtc
from app.remote.guard import is_remote
from app.remote.upnp import direct_wan_allowed, map_port, remove_port

logger = logging.getLogger("lumina.remote")

router = APIRouter()


def _status() -> RemoteStatus:
    """Build the public status payload; no secrets are included."""
    current = state.load()
    return RemoteStatus(
        school_id=identity.load()["school_id"],
        enabled=bool(current["enabled"]),
        tunnel_url=current.get("tunnel_url"),
        wan_url=current.get("wan_url"),
        wan_usable=bool(current.get("wan_usable")),
        rendezvous_configured=rendezvous.configured(),
        p2p_available=webrtc.available(),
    )


@router.get("/remote/status", response_model=RemoteStatus,
            summary="Read remote-access status",
            description="Returns the public remote endpoints and which tiers this hub can offer. Secrets are never included.",
            tags=["Remote"])
async def remote_status() -> RemoteStatus:
    """Return the current remote-access state."""
    return _status()


@router.post("/remote/enable", response_model=RemoteActionResponse,
             summary="Enable remote access",
             description="Starts the Cloudflare Quick Tunnel and publishes the endpoint to the rendezvous Worker. A UPnP mapping is added only where a public certificate can name the WAN address.",
             tags=["Remote"],
             responses={503: {"description": "cloudflared is missing or did not publish a URL"}})
async def enable_remote(request: Request,
                        admin: str = Depends(verify_admin)) -> RemoteActionResponse:
    """Turn on every remote tier that this network allows."""
    async with tunnel.lifecycle_lock:
        if tunnel.tunnel.alive() is False:
            # Tier 3 is offered only where a public certificate can name the WAN
            # address; otherwise the mapping would expose a plaintext port.
            wan = (
                await asyncio.to_thread(map_port) if direct_wan_allowed() else None
            )
            wan_url = (
                f"https://{wan['external_ip']}:{wan['external_port']}" if wan else None
            )

            try:
                public_url = await tunnel.tunnel.start()
            except tunnel.TunnelError as error:
                # The mapping was opened for a tunnel that never came up; close it.
                if wan:
                    await asyncio.to_thread(remove_port)
                state.save(enabled=False, tunnel_url=None, wan_url=None, wan_usable=False)
                raise HTTPException(status_code=503, detail=str(error)) from error

            state.save(
                enabled=True,
                wan_url=wan_url,
                wan_usable=wan is not None,
            )
            logger.info("Remote access enabled at %s", public_url)

        published = await rendezvous.publish()
    heartbeat.wake_event.set()
    await audit(
        Action.CHANGE_SETTINGS,
        username=admin,
        severity="notice",
        resource_type="remote_access",
        context={"enabled": True, "published": published},
    )
    return RemoteActionResponse(status=_status(), published=published)


@router.post("/remote/disable", response_model=RemoteActionResponse,
             summary="Disable remote access",
             description="Stops the tunnel, removes the UPnP mapping, and unpublishes the hub from the rendezvous Worker.",
             tags=["Remote"])
async def disable_remote(admin: str = Depends(verify_admin)) -> RemoteActionResponse:
    """Turn off every public entry point."""
    async with tunnel.lifecycle_lock:
        # Mark disabled first so a waiter that acquires the lock next sees the
        # new state instead of starting the tunnel again.
        state.save(enabled=False, wan_url=None, wan_usable=False)
        await tunnel.tunnel.stop()
        await rendezvous.unpublish()
        await asyncio.to_thread(remove_port)
    heartbeat.wake_event.set()
    await audit(
        Action.CHANGE_SETTINGS,
        username=admin,
        severity="notice",
        resource_type="remote_access",
        context={"enabled": False},
    )
    return RemoteActionResponse(status=_status(), published=False)


@router.post("/remote/publish", response_model=RemoteActionResponse,
             summary="Re-publish remote endpoints",
             description="Sends the current tunnel and WAN endpoints to the rendezvous Worker again, for example after a Worker outage.",
             tags=["Remote"])
async def publish_remote(admin: str = Depends(verify_admin)) -> RemoteActionResponse:
    """Refresh the Worker record without restarting the tunnel."""
    async with tunnel.lifecycle_lock:
        published = await rendezvous.publish()
    await audit(
        Action.CHANGE_SETTINGS,
        username=admin,
        resource_type="remote_access",
        context={"republished": published},
    )
    return RemoteActionResponse(status=_status(), published=published)


@router.post("/remote/pairing-code", response_model=PairingCodeResponse,
             summary="Create a pairing code",
             description="Generates a six-character code that expires in five minutes. Requires an admin session and a configured rendezvous URL.",
             tags=["Remote"],
             responses={409: {"description": "LUMINA_RENDEZVOUS_URL is not configured"}})
async def create_pairing_code(admin: str = Depends(verify_admin)) -> PairingCodeResponse:
    """Issue a one-time code for a student device."""
    if not rendezvous.configured():
        raise HTTPException(
            status_code=409,
            detail=(
                "Set LUMINA_RENDEZVOUS_URL before pairing devices: without it "
                "a phone cannot find the hub once the hotspot is gone."
            ),
        )
    code, ttl = devices.create_pairing_code()
    await audit(
        Action.CHANGE_SETTINGS,
        username=admin,
        resource_type="remote_device",
        context={"action": "pairing_code_created"},
    )
    return PairingCodeResponse(
        school_id=identity.load()["school_id"],
        code=code,
        expires_in=ttl,
        enabled=bool(state.load()["enabled"]),
    )


@router.post("/remote/pair", response_model=PairResponse,
             summary="Pair a student device",
             description="Exchanges a valid pairing code for a per-device HMAC key. This route is reachable before the device holds a token.",
             tags=["Remote"],
             responses={400: {"description": "Invalid or expired pairing code"}})
async def pair_device(payload: PairRequest) -> PairResponse:
    """Redeem a pairing code and return the device credentials."""
    redeemed = await devices.redeem_pairing_code(payload.code, payload.device_name)
    if redeemed is None:
        raise HTTPException(status_code=400, detail="That pairing code is invalid or expired.")
    return PairResponse(
        school_id=identity.load()["school_id"],
        device_id=redeemed["device_id"],
        device_key=redeemed["device_key"],
        rendezvous_url=os.environ.get("LUMINA_RENDEZVOUS_URL", "").strip() or None,
    )


@router.post("/remote/pair-device", response_model=PairResponse,
             summary="Auto-pair a device on the school network",
             description="Registers a logged-in device on the hub LAN and returns its per-device HMAC key. Refused for remote entry points and when remote access or its rendezvous URL is not enabled.",
             tags=["Remote"],
             responses={
                 401: {"description": "A valid hub session is required"},
                 403: {"description": "Auto-pairing is only available on the local hub network"},
                 409: {"description": "Remote access or its rendezvous URL is not enabled"},
             })
async def pair_device_on_lan(
    request: Request,
    payload: PairDeviceRequest,
    username: str = Depends(verify_user),
) -> PairResponse:
    """Pair a logged-in LAN device and return the device credentials."""
    if getattr(request.state, "remote", False) or is_remote(request):
        raise HTTPException(
            status_code=403,
            detail="Auto-pairing is only available on the local hub network.",
        )
    if not rendezvous.configured() or not state.load()["enabled"]:
        raise HTTPException(
            status_code=409,
            detail="Remote access is not enabled on this hub.",
        )
    device = await devices.register_device(payload.device_name)
    return PairResponse(
        school_id=identity.load()["school_id"],
        device_id=device["device_id"],
        device_key=device["device_key"],
        rendezvous_url=os.environ.get("LUMINA_RENDEZVOUS_URL", "").strip() or None,
    )


@router.post("/remote/signal-room", response_model=SignalRoomResponse,
             summary="Create a WebRTC signaling room",
             description="Creates a one-use room for the offer/answer exchange. Remote callers must present a valid school token; local callers use the LAN.",
             tags=["Remote"],
             responses={503: {"description": "aiortc is not installed on this hub"}})
async def create_signal_room(request: Request) -> SignalRoomResponse:
    """Reserve a signaling room for this device."""
    if not webrtc.available():
        raise HTTPException(status_code=503, detail="Peer-to-peer transport is not available on this hub.")
    device_id = getattr(request.state, "remote_device_id", None) or "DEV-LOCAL"
    room_id, ttl = rooms.create_room(device_id)
    return SignalRoomResponse(
        room=room_id,
        path=f"/signaling/{room_id}",
        expires_in=ttl,
    )


@router.get("/remote/devices", summary="List paired devices",
            description="Lists paired remote devices without their signing keys.",
            tags=["Remote"])
async def list_remote_devices(admin: str = Depends(verify_admin)) -> list[dict]:
    """Return every paired device so an admin can revoke one."""
    return await devices.list_devices()


@router.delete("/remote/devices/revoked",
               response_model=ClearRevokedDevicesResponse,
               summary="Clear revoked devices",
               description="Permanently removes every revoked device row from the paired list. Active devices are kept.",
               tags=["Remote"],
               responses={
                   200: {"description": "Revoked rows cleared"},
                   401: {"description": "Unauthorized"},
                   403: {"description": "Forbidden"},
               })
async def clear_revoked_remote_devices(
    admin: str = Depends(verify_admin),
) -> ClearRevokedDevicesResponse:
    """Delete revoked device rows and report how many were removed."""
    removed = await devices.clear_revoked_devices()
    await audit(
        Action.CHANGE_SETTINGS,
        username=admin,
        severity="notice",
        resource_type="remote_device",
        context={"action": "revoked_devices_cleared", "removed": removed},
    )
    return ClearRevokedDevicesResponse(status="cleared", removed=removed)


@router.delete("/remote/devices/{device_id}", summary="Revoke a paired device",
               description="Revokes one device's signing key. Its next request is rejected.",
               tags=["Remote"],
               responses={404: {"description": "Device not found"}})
async def revoke_remote_device(device_id: str,
                               admin: str = Depends(verify_admin)) -> dict:
    """Revoke a device and drop its cached key."""
    if not await devices.revoke_device(device_id):
        raise HTTPException(status_code=404, detail="Device not found.")
    await audit(
        Action.CHANGE_SETTINGS,
        username=admin,
        severity="notice",
        resource_type="remote_device",
        resource_id=device_id,
        context={"action": "device_revoked"},
    )
    return {"status": "revoked", "device_id": device_id}

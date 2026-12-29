"""Admin routes for viewing and switching the hub's WiFi uplink network."""
import asyncio
import logging

from fastapi import APIRouter, Depends, HTTPException, Request

from app import wifi_uplink_ops as uplink_ops
from app.audit import Action, audit
from app.dependencies import verify_admin

router = APIRouter()


@router.get("/system/wifi-status", response_model=dict,
            summary="Get WiFi uplink status",
            description="Returns the saved uplink mode, active WiFi network name, reachable hub IP, hotspot state, and whether a switch is in progress. Admin-only.",
            tags=["System"],
            responses={401: {"description": "Unauthorized"}, 403: {"description": "Forbidden"}})
async def get_wifi_status(_admin_user: str = Depends(verify_admin)):
    """Return the hub's current uplink mode, WiFi SSID, IP, and switch state."""
    return await uplink_ops._read_network_snapshot()


@router.get("/system/wifi-networks", response_model=dict,
            summary="Scan nearby WiFi networks",
            description="Scans visible WiFi networks and returns SSID, signal strength, security, and connected state sorted by signal strength. Admin-only.",
            tags=["System"],
            responses={401: {"description": "Unauthorized"}, 403: {"description": "Forbidden"},
                      503: {"description": "WiFi scan unavailable"}})
async def scan_wifi_networks(_admin_user: str = Depends(verify_admin)):
    """Scan nearby WiFi networks for the admin WiFi switcher."""
    code, output = await uplink_ops._run_command(
        ["nmcli", "-t", "-f", "SSID,SIGNAL,SECURITY", "device", "wifi", "list", "--rescan", "yes"],
        timeout=20,
    )
    if code != 0 or not output.strip():
        code, output = await uplink_ops._run_command(
            ["nmcli", "-t", "-f", "SSID,SIGNAL,SECURITY", "device", "wifi", "list"],
            timeout=10,
        )
    if code != 0:
        raise HTTPException(status_code=503, detail="Could not scan WiFi networks.")
    connected = await uplink_ops._connected_wifi_ssid()
    return {"networks": uplink_ops.parse_wifi_networks(output, connected)}


@router.post("/system/wifi-switch", response_model=dict,
             summary="Switch hub WiFi network",
             description="Schedules a detached switch to a base WiFi network (mode 'wifi' with ssid and optional password) or back to hotspot mode (mode 'hotspot'). Returns before the radio changes because switching drops the connection. setup_uplink.sh restores the hotspot automatically if the new WiFi fails. Admin-only.",
             tags=["System"],
             responses={400: {"description": "Invalid mode, SSID, or password"},
                        401: {"description": "Unauthorized"},
                        403: {"description": "Forbidden"},
                        409: {"description": "A WiFi switch is already in progress"},
                        500: {"description": "Could not schedule the switch"}})
async def switch_wifi_network(request: Request, admin_user: str = Depends(verify_admin)):
    """Schedule a detached WiFi switch and audit it without the password.

    Body: {"mode": "wifi", "ssid": "...", "password": "..."} to join a
    network, or {"mode": "hotspot"} to restore the Lumina Hub hotspot.
    """
    try:
        body = await request.json()
    except Exception as error:
        raise HTTPException(status_code=400, detail="Invalid JSON body.") from error
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Invalid request body.")
    mode = body.get("mode")
    if mode not in ("wifi", "hotspot"):
        raise HTTPException(status_code=400, detail="Mode must be 'wifi' or 'hotspot'.")
    ssid = ""
    password = ""
    if mode == "wifi":
        ssid = uplink_ops._clean_ssid(body.get("ssid"))
        password = uplink_ops._clean_password(body.get("password"))

    try:
        await asyncio.to_thread(uplink_ops._start_switch, mode, ssid, password)
    except uplink_ops.SwitchInProgress as error:
        raise HTTPException(status_code=409, detail="A WiFi switch is already in progress.") from error
    except Exception as error:
        logging.error("Could not start WiFi switch: %s", error)
        raise HTTPException(status_code=500, detail="Could not start the WiFi switch.") from error

    changes = {"mode": mode}
    if mode == "wifi":
        changes["ssid"] = ssid
    await audit(
        Action.WIFI_UPLINK_CHANGE,
        admin_user,
        severity="notice",
        resource_type="network",
        resource_name=ssid or uplink_ops.HOTSPOT_SSID,
        changes=changes,
        request=request,
    )
    logging.info(
        "WiFi switch requested by %s: mode=%s ssid=%s",
        admin_user, mode, ssid or uplink_ops.HOTSPOT_SSID,
    )
    if mode == "wifi":
        message = f"Switching hub to WiFi \"{ssid}\". Reconnect to that network to reach the hub."
    else:
        message = "Returning to the Lumina Hub hotspot. Connect to \"Lumina Hub\" to reach the hub."
    return {"status": "success", "mode": mode, "ssid": ssid, "message": message}

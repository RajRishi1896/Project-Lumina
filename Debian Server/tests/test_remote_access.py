"""Remote access: token signing, pairing, and the P2P ASGI bridge.

The WebRTC peer itself needs aiortc and a live ICE exchange, so that path is
deliberately not faked here. These tests cover the security boundary every
remote request crosses and the in-process bridge the data channel uses.
"""

import json

import pytest

from app.remote import devices, rooms, state, tokens


@pytest.fixture(autouse=True)
def remote_isolation(setup_db):
    """Keep identity, device, room, and replay caches inside the per-test workspace."""
    state.reset()
    devices.reset_cache()
    rooms.reset()
    tokens.reset_cache()
    yield
    state.reset()
    devices.reset_cache()
    rooms.reset()
    tokens.reset_cache()


def test_token_binds_method_path_and_query():
    token = tokens.issue("DEV-abc", "secret", "GET", "/remote/status", "a=1")
    assert tokens.verify(token, "secret", "GET", "/remote/status", "a=2") is None
    assert tokens.verify(token, "secret", "POST", "/remote/status", "a=1") is None
    assert tokens.verify(token, "wrong", "GET", "/remote/status", "a=1") is None
    assert tokens.verify(token, "secret", "GET", "/remote/status", "a=1") == "DEV-abc"
    assert tokens.verify(token, "secret", "GET", "/remote/status", "a=1") is None

    # Native players reuse one media header across Range requests and seeks.
    media_token = tokens.issue("DEV-abc", "secret", "GET", "/files/lesson.mp4")
    assert tokens.verify(media_token, "secret", "GET", "/files/lesson.mp4") == "DEV-abc"
    assert tokens.verify(media_token, "secret", "GET", "/files/lesson.mp4") == "DEV-abc"






async def test_pairing_issues_working_device_token(client, admin_client, monkeypatch):
    monkeypatch.setenv("LUMINA_RENDEZVOUS_URL", "https://worker.test")
    state.save(enabled=True)
    created = await admin_client.post("/remote/pairing-code")
    assert created.status_code == 200, created.text
    code = created.json()["code"]

    paired = await client.post(
        "/remote/pair",
        json={"code": code, "device_name": "Test phone"},
        headers={"CF-Ray": "test", "CF-Connecting-IP": "203.0.113.9"},
    )
    assert paired.status_code == 200, paired.text
    credentials = paired.json()
    assert credentials["school_id"].startswith("LUMINA-")
    assert credentials["device_id"].startswith("DEV-")
    assert credentials["rendezvous_url"] == "https://worker.test"

    signed = tokens.issue(
        credentials["device_id"], credentials["device_key"], "GET", "/remote/status"
    )
    remote_headers = {
        "CF-Ray": "test",
        "CF-Connecting-IP": "203.0.113.9",
        "X-Lumina-School-Token": signed,
    }
    allowed = await client.get("/remote/status", headers=remote_headers)
    assert allowed.status_code == 200, allowed.text

    rejected = await client.get(
        "/remote/status",
        headers={"CF-Ray": "test", "CF-Connecting-IP": "203.0.113.9"},
    )
    assert rejected.status_code == 401




























async def test_clear_revoked_devices_removes_only_revoked(client, admin_client, monkeypatch):
    """Clearing revoked rows keeps active paired devices working."""
    monkeypatch.setenv("LUMINA_RENDEZVOUS_URL", "https://worker.test")
    state.save(enabled=True)

    async def pair(name):
        code = (await admin_client.post("/remote/pairing-code")).json()["code"]
        response = await client.post(
            "/remote/pair",
            json={"code": code, "device_name": name},
            headers={"CF-Ray": "test", "CF-Connecting-IP": "203.0.113.9"},
        )
        assert response.status_code == 200, response.text
        return response.json()

    keep = await pair("Keep phone")
    drop = await pair("Drop phone")
    assert (await admin_client.delete(f"/remote/devices/{drop['device_id']}")).status_code == 200

    cleared = await admin_client.delete("/remote/devices/revoked")
    assert cleared.status_code == 200, cleared.text
    assert cleared.json() == {"status": "cleared", "removed": 1}

    listed = await admin_client.get("/remote/devices")
    assert [device["id"] for device in listed.json()] == [keep["device_id"]]

    signed = tokens.issue(keep["device_id"], keep["device_key"], "GET", "/remote/status")
    allowed = await client.get(
        "/remote/status",
        headers={
            "CF-Ray": "test",
            "CF-Connecting-IP": "203.0.113.9",
            "X-Lumina-School-Token": signed,
        },
    )
    assert allowed.status_code == 200, allowed.text

    again = await admin_client.delete("/remote/devices/revoked")
    assert again.json()["removed"] == 0


async def test_teacher_portal_pages_are_lan_only(client, admin_client, monkeypatch):
    """Paired remote devices cannot open teacher/admin web pages; LAN still can."""
    from app.api import app as api_app
    from app.remote.asgi_bridge import call_app

    monkeypatch.setenv("LUMINA_RENDEZVOUS_URL", "https://worker.test")
    state.save(enabled=True)
    code = (await admin_client.post("/remote/pairing-code")).json()["code"]
    paired = (
        await client.post(
            "/remote/pair",
            json={"code": code, "device_name": "Phone"},
            headers={"CF-Ray": "test", "CF-Connecting-IP": "203.0.113.9"},
        )
    ).json()
    tunnel = {"CF-Ray": "test", "CF-Connecting-IP": "203.0.113.9"}

    for path in (
        "/dashboard",
        "/index.html",
        "/static/index",
        "/static/courses",
        "/static/students",
        "/static/manage-settings",
        "/static/manage-content",
    ):
        signed = tokens.issue(paired["device_id"], paired["device_key"], "GET", path)
        response = await client.get(
            path,
            headers={**tunnel, "X-Lumina-School-Token": signed},
            follow_redirects=False,
        )
        assert response.status_code == 403, path
        assert response.json()["error"] == "remote_admin_unavailable"

    status, _, body = await call_app(
        api_app, method="GET", path="/dashboard", device_id=paired["device_id"]
    )
    assert status == 403
    assert json.loads(body)["error"] == "remote_admin_unavailable"

    # Public pages and static assets stay reachable for remote browsers.
    assert (await client.get("/welcome", headers=tunnel)).status_code == 200
    assert (await client.get("/static/css/lumina.css", headers=tunnel)).status_code == 200
    assert (await client.get("/static/lang/en.json", headers=tunnel)).status_code == 200

    # The same dashboard path stays reachable on the LAN.
    lan = await client.get("/dashboard", follow_redirects=False)
    assert lan.status_code in (302, 307)

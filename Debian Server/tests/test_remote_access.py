"""Remote access: token signing, pairing, and the P2P ASGI bridge.

The WebRTC peer itself needs aiortc and a live ICE exchange, so that path is
deliberately not faked here. These tests cover the security boundary every
remote request crosses and the in-process bridge the data channel uses.
"""

import json
import time

import pytest

from app.remote import devices, rooms, state, tokens
from app.remote.asgi_bridge import call_app
from app.remote.tunnel import URL_PATTERN


@pytest.fixture(autouse=True)
def remote_isolation(setup_db):
    """Keep identity, device, and room caches inside the per-test workspace."""
    state.reset()
    devices.reset_cache()
    rooms.reset()
    yield
    state.reset()
    devices.reset_cache()
    rooms.reset()


def test_token_binds_method_path_and_query():
    token = tokens.issue("DEV-abc", "secret", "GET", "/remote/status", "a=1")
    assert tokens.verify(token, "secret", "GET", "/remote/status", "a=1") == "DEV-abc"
    assert tokens.verify(token, "secret", "GET", "/remote/status", "a=2") is None
    assert tokens.verify(token, "secret", "POST", "/remote/status", "a=1") is None
    assert tokens.verify(token, "wrong", "GET", "/remote/status", "a=1") is None


def test_tunnel_url_pattern_only_matches_quick_tunnels():
    assert URL_PATTERN.search("https://calm-river-1234.trycloudflare.com")
    assert not URL_PATTERN.search("https://example.com")
    assert not URL_PATTERN.search("https://api.trycloudflare.com")


def test_media_paths_accept_older_tokens_than_api_paths():
    """A player keeps one header for a whole video; API calls stay short-lived."""
    parsed = tokens.parse(
        tokens.issue("DEV-abc", "secret", "GET", "/files/a.pdf")
    )
    assert parsed is not None
    device_id, _, nonce, _ = parsed
    old = str(int(time.time()) - tokens.TOKEN_TTL_SECONDS - 10)
    aged = (
        f"v1.{device_id}.{old}.{nonce}."
        f"{tokens._signature('secret', device_id, old, nonce, 'GET', '/files/a.pdf', '')}"
    )
    assert tokens.verify(aged, "secret", "GET", "/files/a.pdf") == device_id

    api_token = (
        f"v1.{device_id}.{old}.{nonce}."
        f"{tokens._signature('secret', device_id, old, nonce, 'GET', '/remote/status', '')}"
    )
    assert tokens.verify(api_token, "secret", "GET", "/remote/status") is None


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


async def test_pairing_rejects_unknown_code(client):
    state.save(enabled=True)
    response = await client.post("/remote/pair", json={"code": "ZZZZZZ"})
    assert response.status_code == 400


async def test_auto_pair_issues_working_device_token_from_lan(client, monkeypatch):
    monkeypatch.setenv("LUMINA_RENDEZVOUS_URL", "https://worker.test")
    state.save(enabled=True)
    registered = await client.post("/register", json={
        "username": "autopair_student", "password": "StudentPass456"})
    assert registered.status_code == 200, registered.text
    token = registered.json()["token"]

    paired = await client.post(
        "/remote/pair-device",
        json={"device_name": "Aarav's phone"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert paired.status_code == 200, paired.text
    credentials = paired.json()
    assert credentials["school_id"].startswith("LUMINA-")
    assert credentials["device_id"].startswith("DEV-")
    assert credentials["rendezvous_url"] == "https://worker.test"

    signed = tokens.issue(
        credentials["device_id"], credentials["device_key"], "GET", "/remote/status"
    )
    allowed = await client.get("/remote/status", headers={
        "CF-Ray": "test",
        "CF-Connecting-IP": "203.0.113.9",
        "X-Lumina-School-Token": signed,
    })
    assert allowed.status_code == 200, allowed.text


async def test_auto_pair_requires_a_local_session(client, monkeypatch):
    monkeypatch.setenv("LUMINA_RENDEZVOUS_URL", "https://worker.test")
    state.save(enabled=True)
    response = await client.post("/remote/pair-device", json={"device_name": "x"})
    assert response.status_code == 401


async def test_auto_pair_rejects_remote_origin(client, monkeypatch):
    """A tunneled request cannot mint extra device keys even with valid creds."""
    monkeypatch.setenv("LUMINA_RENDEZVOUS_URL", "https://worker.test")
    state.save(enabled=True)
    registered = await client.post("/register", json={
        "username": "autopair_remote", "password": "StudentPass456"})
    assert registered.status_code == 200, registered.text
    token = registered.json()["token"]
    local = await client.post(
        "/remote/pair-device",
        json={"device_name": "Local phone"},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert local.status_code == 200, local.text
    credentials = local.json()

    tunnel_headers = {"CF-Ray": "test", "CF-Connecting-IP": "203.0.113.9"}
    blocked = await client.post(
        "/remote/pair-device",
        json={"device_name": "Extra phone"},
        headers={
            **tunnel_headers,
            "Authorization": f"Bearer {token}",
            "X-Lumina-School-Token": tokens.issue(
                credentials["device_id"], credentials["device_key"],
                "POST", "/remote/pair-device",
            ),
        },
    )
    assert blocked.status_code == 403

    unauthenticated = await client.post(
        "/remote/pair-device", json={"device_name": "Bot"},
        headers=tunnel_headers,
    )
    assert unauthenticated.status_code == 401


async def test_auto_pair_requires_enabled_remote_and_rendezvous(client, monkeypatch):
    registered = await client.post("/register", json={
        "username": "autopair_disabled", "password": "StudentPass456"})
    assert registered.status_code == 200, registered.text
    headers = {"Authorization": f"Bearer {registered.json()['token']}"}

    monkeypatch.setenv("LUMINA_RENDEZVOUS_URL", "https://worker.test")
    state.save(enabled=False)
    disabled = await client.post("/remote/pair-device", json={}, headers=headers)
    assert disabled.status_code == 409

    state.save(enabled=True)
    monkeypatch.delenv("LUMINA_RENDEZVOUS_URL", raising=False)
    unconfigured = await client.post("/remote/pair-device", json={}, headers=headers)
    assert unconfigured.status_code == 409


async def test_pairing_code_requires_a_rendezvous_url(admin_client, monkeypatch):
    """A code that cannot be used from home is not issued and is not burned."""
    monkeypatch.delenv("LUMINA_RENDEZVOUS_URL", raising=False)
    response = await admin_client.post("/remote/pairing-code")
    assert response.status_code == 409


async def test_direct_wan_host_requires_a_token(client):
    """Tier 3 carries no Cloudflare header, so the published WAN host is matched."""
    state.save(enabled=True, wan_url="https://203.0.113.9:8000")
    rejected = await client.get(
        "/remote/status", headers={"host": "203.0.113.9:8000"}
    )
    assert rejected.status_code == 401
    # The same hub reached on a LAN name stays local and unguarded.
    assert (await client.get("/remote/status")).status_code == 200


def test_tunnel_start_fails_fast_when_process_exits_without_url(monkeypatch):
    """A cloudflared crash fails start() at once instead of after 25 seconds."""
    import asyncio
    from app.remote import tunnel as tunnel_module

    class _ExitedProcess:
        def __init__(self):
            self.returncode = None
            self.stdout = asyncio.StreamReader()
            self.stderr = asyncio.StreamReader()
            self.stdout.feed_eof()
            self.stderr.feed_eof()

        def terminate(self):
            self.returncode = 0

        async def wait(self):
            return 0

    async def fake_exec(*args, **kwargs):
        return _ExitedProcess()

    monkeypatch.setattr(tunnel_module.shutil, "which", lambda name: "cloudflared")
    monkeypatch.setattr(tunnel_module.asyncio, "create_subprocess_exec", fake_exec)
    quick = tunnel_module.QuickTunnel()
    started = time.monotonic()
    with pytest.raises(tunnel_module.TunnelError, match="exited"):
        asyncio.run(quick.start())
    assert time.monotonic() - started < 5


async def test_tunnel_failure_closes_the_wan_mapping(admin_client, monkeypatch):
    """A mapping opened for a tunnel that never starts is not left public."""
    from app.remote import tunnel
    from app.routers import remote as remote_router

    removed: list[str] = []
    monkeypatch.setattr(remote_router, "direct_wan_allowed", lambda: True)
    monkeypatch.setattr(
        remote_router,
        "map_port",
        lambda: {"external_ip": "203.0.113.9", "external_port": 8000,
                 "internal_host": "10.42.0.1"},
    )
    monkeypatch.setattr(remote_router, "remove_port", lambda: removed.append("called"))

    async def failing_start():
        raise tunnel.TunnelError("cloudflared missing")

    monkeypatch.setattr(tunnel.tunnel, "start", failing_start)
    response = await admin_client.post("/remote/enable")
    assert response.status_code == 503
    assert removed == ["called"]
    assert state.load()["enabled"] is False


async def test_enable_keeps_the_wan_port_closed_without_public_tls(
    admin_client, monkeypatch
):
    """Tier 3 would be plaintext, so no UPnP mapping is opened at all."""
    from app.remote import tunnel
    from app.routers import remote as remote_router

    mapped: list[str] = []
    monkeypatch.setattr(remote_router, "direct_wan_allowed", lambda: False)
    monkeypatch.setattr(
        remote_router,
        "map_port",
        lambda: mapped.append("mapped") or {
            "external_ip": "203.0.113.9", "external_port": 8000,
            "internal_host": "10.42.0.1",
        },
    )

    async def failing_start():
        raise tunnel.TunnelError("cloudflared missing")

    monkeypatch.setattr(tunnel.tunnel, "start", failing_start)
    response = await admin_client.post("/remote/enable")
    assert response.status_code == 503
    assert mapped == []
    assert state.load()["wan_usable"] is False


def test_rendezvous_request_sets_a_user_agent(monkeypatch):
    """Cloudflare rejects Python-urllib's default User-Agent with HTTP 403."""
    from app.remote import rendezvous

    captured = {}

    class _Response:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_urlopen(request, timeout):
        captured["request"] = request
        return _Response()

    monkeypatch.setenv("LUMINA_RENDEZVOUS_URL", "https://worker.test")
    monkeypatch.setattr(
        rendezvous.identity,
        "load",
        lambda: {"school_id": "LUMINA-AAAAAAAA", "publish_secret": "secret"},
    )
    monkeypatch.setattr(rendezvous.urllib.request, "urlopen", fake_urlopen)

    assert rendezvous._request("PUT", "/publish/LUMINA-AAAAAAAA", {}) is True
    assert captured["request"].get_header("User-agent") == "LuminaHub/1.0"


async def test_p2p_bridge_reaches_routes_without_a_header_token(client):
    state.save(enabled=True)
    from app.api import app

    status, headers, body = await call_app(
        app, method="GET", path="/remote/status", device_id="DEV-bridge"
    )
    assert status == 200, body
    assert headers["content-type"].startswith("application/json")
    assert json.loads(body)["school_id"].startswith("LUMINA-")


async def test_p2p_bridge_refuses_file_paths():
    from app.api import app

    status, _, body = await call_app(
        app, method="GET", path="/files/secret.pdf", device_id="DEV-bridge"
    )
    assert status == 413
    assert "tunnel" in body.decode()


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

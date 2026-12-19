"""Denial-of-service guards: rate-limit identity, body caps, peer slots.

Each test names the failure it catches. The rate-limit tests send slightly
more than the 200-request default window, so they take about a second each.
"""

import asyncio
import json
import time
from collections import deque

import pytest
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient

from app.api import app as api_app
from app.middleware import request_client_ip
from app.remote import state, webrtc
from app.routers import auth as auth_router


@pytest.fixture(autouse=True)
def guard_isolation(setup_db):
    """Keep limiter, remote state, and peer slots inside one test."""
    from app.routers import media

    state.reset()
    webrtc.reset_slots()
    auth_router._login_attempts.clear()
    media._failed_thumbs.clear()
    yield
    state.reset()
    state.save(enabled=False, tunnel_url=None, wan_url=None, wan_usable=False)
    webrtc.reset_slots()
    auth_router._login_attempts.clear()
    media._failed_thumbs.clear()


async def test_spoofed_cloudflare_headers_cannot_mint_fresh_limit_buckets():
    """A LAN client rotating CF-Connecting-IP must still hit one bucket."""
    transport = ASGITransport(app=api_app, client=("10.42.0.50", 5000))
    async with AsyncClient(transport=transport, base_url="http://test") as lan:
        statuses = [
            (await lan.get(
                "/whoami",
                headers={
                    "CF-Ray": "spoofed",
                    "CF-Connecting-IP": f"198.51.100.{n % 250}",
                },
            )).status_code
            for n in range(205)
        ]
    assert 429 in statuses, "rotating a spoofed client IP bypassed the limiter"


async def test_remote_flood_is_limited_before_the_token_check():
    """Unauthenticated tunnel traffic must not reach the HMAC/DB path freely."""
    state.save(enabled=True)
    transport = ASGITransport(app=api_app, client=("127.0.0.1", 5000))
    async with AsyncClient(transport=transport, base_url="http://test") as local:
        statuses = [
            (await local.get(
                "/whoami",
                headers={"CF-Ray": "real", "CF-Connecting-IP": "203.0.113.7"},
            )).status_code
            for _ in range(205)
        ]
    assert 429 in statuses, "the remote guard answered every request without a limit"


def test_lan_cloudflare_headers_do_not_make_a_request_remote():
    """Spoofed headers must not push a hotspot client into the remote guard."""
    from starlette.requests import Request

    from app.remote.guard import is_remote

    request = Request({
        "type": "http", "method": "GET", "path": "/whoami",
        "query_string": b"", "scheme": "http", "server": ("hub", 8000),
        "client": ("10.42.0.88", 1234),
        "headers": [(b"cf-ray", b"1"), (b"cf-connecting-ip", b"203.0.113.5")],
    })
    assert is_remote(request) is False


async def test_api_docs_are_not_public_over_the_tunnel():
    """A scanner must not get the full route map from the public endpoint."""
    state.save(enabled=True)
    transport = ASGITransport(app=api_app, client=("127.0.0.1", 5000))
    async with AsyncClient(transport=transport, base_url="http://test") as local:
        tunnel_headers = {"CF-Ray": "real", "CF-Connecting-IP": "203.0.113.9"}
        for path in ("/docs", "/redoc", "/openapi.json"):
            response = await local.get(path, headers=tunnel_headers)
            assert response.status_code == 401, path
        assert (await local.get("/openapi.json")).status_code == 200


def test_login_limit_is_per_tunneled_client_not_shared():
    """One remote client's failures must not lock every other client out."""
    from starlette.requests import Request

    def request_from(ip: str, cf_ip: str | None = None) -> Request:
        headers = [(b"cf-ray", b"1")] if cf_ip else []
        if cf_ip:
            headers.append((b"cf-connecting-ip", cf_ip.encode()))
        return Request({
            "type": "http", "method": "POST", "path": "/student/token",
            "query_string": b"", "scheme": "https", "server": ("hub", 8000),
            "client": (ip, 1234), "headers": headers,
        })

    noisy = request_from("127.0.0.1", "198.51.100.7")
    assert request_client_ip(noisy) == "198.51.100.7"
    for _ in range(auth_router._MAX_LOGIN_ATTEMPTS):
        auth_router._record_failed_login(noisy)

    with pytest.raises(HTTPException) as blocked:
        auth_router._check_rate_limit(noisy)
    assert blocked.value.status_code == 429

    auth_router._check_rate_limit(request_from("127.0.0.1", "198.51.100.8"))


def test_lan_client_cannot_spoof_a_victims_login_bucket():
    """Spoofed CF headers must be ignored when the peer is not the tunnel."""
    from starlette.requests import Request

    lan = Request({
        "type": "http", "method": "POST", "path": "/student/token",
        "query_string": b"", "scheme": "http", "server": ("hub", 8000),
        "client": ("10.42.0.77", 1234),
        "headers": [(b"cf-ray", b"1"),
                    (b"cf-connecting-ip", b"198.51.100.9")],
    })
    assert request_client_ip(lan) == "10.42.0.77"


def test_login_limit_also_tracks_username_across_ips():
    """Rotating client IPs cannot give one account unlimited password guesses."""
    from starlette.requests import Request

    def request_from(cf_ip):
        return Request({
            "type": "http", "method": "POST", "path": "/student/token",
            "query_string": b"", "scheme": "https", "server": ("hub", 8000),
            "client": ("127.0.0.1", 1234),
            "headers": [(b"cf-ray", b"1"), (b"cf-connecting-ip", cf_ip.encode())],
        })

    for n in range(auth_router._MAX_ACCOUNT_ATTEMPTS):
        auth_router._record_failed_login(request_from(f"198.51.100.{n + 1}"), "TargetUser")

    with pytest.raises(HTTPException) as blocked:
        auth_router._check_rate_limit(request_from("203.0.113.9"), "targetuser")
    assert blocked.value.status_code == 429
    assert "Retry-After" in blocked.value.headers

    auth_router._clear_account_failures("targetuser")
    auth_router._check_rate_limit(request_from("203.0.113.10"), "targetuser")


async def test_oversized_json_body_is_refused_before_parsing(client):
    """A huge JSON payload must not be buffered whole; uploads stay exempt."""
    response = await client.post(
        "/student/token",
        content=b'{"username":"' + b"a" * (3 * 1024 * 1024) + b'"}',
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 413, response.text

    # Upload routes stream to disk with their own per-file limits.
    upload = await client.post(
        "/teacher/upload",
        content=b"x" * (3 * 1024 * 1024),
        headers={"Content-Type": "application/octet-stream"},
    )
    assert upload.status_code != 413


def test_peer_sessions_are_capped_per_device_and_globally():
    """One paired device must not open unlimited aiortc connections."""
    for _ in range(webrtc.MAX_PEER_SESSIONS_PER_DEVICE):
        assert webrtc.reserve("DEV-greedy")
    assert not webrtc.reserve("DEV-greedy")

    for n in range(webrtc.MAX_PEER_SESSIONS - webrtc.MAX_PEER_SESSIONS_PER_DEVICE):
        assert webrtc.reserve(f"DEV-{n}")
    assert webrtc.active_sessions() == webrtc.MAX_PEER_SESSIONS
    assert not webrtc.reserve("DEV-onemore")

    for _ in range(webrtc.MAX_PEER_SESSIONS_PER_DEVICE):
        webrtc.release("DEV-greedy")
    assert webrtc.reserve("DEV-greedy")


async def test_peer_message_burst_is_refused_before_a_task_is_spawned():
    """A paired device must not turn a burst into unbounded bridge tasks."""
    from app.remote import webrtc as peer

    sent: list[dict] = []

    class FakeChannel:
        def send(self, payload):
            sent.append(json.loads(payload))

    session = object.__new__(peer.PeerSession)
    session._closed = False
    session._channel = FakeChannel()
    session._device_id = "DEV-burst"
    session._tasks = set()
    session._hits = deque(
        time.monotonic() for _ in range(peer.RATE_LIMIT_REQUESTS)
    )

    session._on_message("{}")
    assert sent[-1]["error"] == "rate_limit_exceeded"
    assert not session._tasks, "a task was spawned after the rate limit"

    session._hits.clear()
    blockers = {
        asyncio.create_task(asyncio.sleep(0.5))
        for _ in range(peer.MAX_INFLIGHT_REQUESTS)
    }
    session._tasks = blockers
    session._on_message("{}")
    assert sent[-1]["error"] == "too_many_in_flight"
    assert len(session._tasks) == peer.MAX_INFLIGHT_REQUESTS

    for task in blockers:
        task.cancel()
    await asyncio.gather(*blockers, return_exceptions=True)


async def test_zim_search_is_limited_while_article_reads_stay_exempt():
    """Browsing assets is exempt for offline pages; FTS search is not."""

    async def flood(ip: str, path: str) -> list[int]:
        transport = ASGITransport(app=api_app, client=(ip, 5000))
        async with AsyncClient(transport=transport, base_url="http://test") as lan:
            return [(await lan.get(path)).status_code for _ in range(205)]

    search = await flood("10.42.0.60", "/zim/search?query=abc")
    reads = await flood("10.42.0.61", "/zim/asset")
    assert 429 in search, "unbounded FTS queries"
    assert 429 not in reads, "article/asset reads must stay exempt for offline pages"


async def test_media_reads_are_bucketed_not_exempt():
    """An authenticated media flood must hit a limit instead of the disk."""
    transport = ASGITransport(app=api_app, client=("10.42.0.70", 5000))
    async with AsyncClient(transport=transport, base_url="http://test") as lan:
        statuses = [
            (await lan.get("/files/not-a-real-file.pdf")).status_code
            for _ in range(605)
        ]
    assert 429 in statuses, "media reads bypassed the rate limiter"


async def test_failed_thumbnail_generation_is_not_retried(monkeypatch, tmp_path):
    """A corrupt video must not re-run ffmpeg on every request."""
    from app.routers import media

    broken = tmp_path / "broken.mp4"
    broken.write_bytes(b"not a video")
    probes: list[str] = []

    async def fake_resolve(resource_id):
        return {"resource_type": "videos"}, "resources", str(broken)

    def failing_probe(path):
        probes.append(path)
        raise RuntimeError("ffmpeg exploded")

    monkeypatch.setattr(media, "_resolve_resource", fake_resolve)
    monkeypatch.setattr(media, "_find_video_thumb_time", failing_probe)

    with pytest.raises(HTTPException) as first:
        await media.resource_thumbnail("RES-broken-video")
    assert first.value.status_code == 500

    with pytest.raises(HTTPException) as second:
        await media.resource_thumbnail("RES-broken-video")
    assert second.value.status_code == 404
    assert len(probes) == 1, "the failure was not cached"

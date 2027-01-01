"""Denial-of-service guards: rate-limit identity, body caps, peer slots.

Each test names the failure it catches. The rate-limit tests send slightly
more than the 200-request default window, so they take about a second each.
"""


import pytest
from httpx import ASGITransport, AsyncClient

from app.api import app as api_app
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

        # Registration attempts are recorded and throttled; weak-password
        # failures still consume the bucket, so the 11th attempt is refused.
        for index in range(10):
            weak = await local.post(
                "/register",
                json={"username": f"reg-limit-{index}", "password": "weakpass"},
            )
            assert weak.status_code == 400, weak.text
        blocked = await local.post(
            "/register",
            json={"username": "reg-limit-final", "password": "weakpass"},
        )
        assert blocked.status_code == 429, blocked.text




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

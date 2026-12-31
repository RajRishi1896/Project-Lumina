"""UDP LAN discovery beacon tests: probe reply, payload validation, port binding."""
import asyncio
import json
import socket

import pytest

from app.discovery_beacon import DiscoveryBeacon, PROBE, REPLY


@pytest.mark.asyncio
async def test_discovery_beacon_replies_only_to_valid_probes():
    """Answer the app's probe and ignore unrelated datagrams."""
    beacon = DiscoveryBeacon()
    assert await beacon.start(port=0) is True
    client = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    client.setblocking(False)
    try:
        loop = asyncio.get_running_loop()
        client.sendto(PROBE, ("127.0.0.1", beacon.port))
        data, _ = await asyncio.wait_for(loop.sock_recvfrom(client, 256), 2)
        assert data == REPLY
        assert json.loads(data) == {"lumina_hub": 1, "https_port": 8000}

        client.sendto(b"not-a-lumina-probe", ("127.0.0.1", beacon.port))
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(loop.sock_recvfrom(client, 256), 0.25)
    finally:
        client.close()
        await beacon.stop()


@pytest.mark.asyncio
async def test_discovery_beacon_reports_bind_failure_without_raising():
    """An occupied port returns False instead of breaking hub startup."""
    first = DiscoveryBeacon()
    second = DiscoveryBeacon()
    assert await first.start(port=0) is True
    try:
        assert await second.start(port=first.port) is False
    finally:
        await second.stop()
        await first.stop()

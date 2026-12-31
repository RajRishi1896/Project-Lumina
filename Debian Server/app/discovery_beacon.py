"""UDP LAN discovery responder for the Android app.

mDNS multicast is filtered on some campus/AP networks, and scanning only the
phone's /24 misses hubs on larger subnets (the college WiFi is a /18). The app
broadcasts a short probe to its local broadcast domain; the hub replies with
its identity and HTTPS port. This reveals only the hub address; clients still
pin the hub CA before any HTTPS traffic.
"""

import asyncio
import logging
import socket

DISCOVERY_PORT = 5354
PROBE = b"LUMINA_DISCOVER_V1"
REPLY = b'{"lumina_hub":1,"https_port":8000}'


class HubDiscoveryProtocol(asyncio.DatagramProtocol):
    """Answer valid discovery probes with the hub's public port."""

    def __init__(self) -> None:
        self.transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if data.strip() == PROBE and self.transport is not None:
            self.transport.sendto(REPLY, addr)


class DiscoveryBeacon:
    """Owns the UDP discovery listener; failures never stop the hub."""

    def __init__(self) -> None:
        self._transport: asyncio.DatagramTransport | None = None
        self.port: int = 0

    async def start(self, port: int = DISCOVERY_PORT) -> bool:
        """Bind [port] (0 picks a free port) and start answering probes."""
        loop = asyncio.get_running_loop()
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        try:
            sock.bind(("0.0.0.0", port))
            sock.setblocking(False)
            transport, _ = await loop.create_datagram_endpoint(
                HubDiscoveryProtocol, sock=sock
            )
        except OSError:
            sock.close()
            logging.getLogger("lumina.api").warning(
                "UDP discovery beacon could not bind port %s", port, exc_info=True
            )
            return False
        self._transport = transport
        self.port = transport.get_extra_info("socket").getsockname()[1]
        return True

    async def stop(self) -> None:
        """Close the discovery listener if it is running."""
        if self._transport is not None:
            self._transport.close()
            self._transport = None

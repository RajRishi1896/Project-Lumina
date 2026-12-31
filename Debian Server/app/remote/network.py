"""Connectivity probe for remote-access retries.

The heartbeat and boot restore consult this before starting cloudflared or
publishing to the rendezvous Worker. When the hub has no usable network path
to Cloudflare, retries are paused instead of looping failures, and resume
automatically when connectivity returns.
"""

from __future__ import annotations

import socket

TUNNEL_API_HOST = "api.trycloudflare.com"
TUNNEL_API_PORT = 443
DEFAULT_TIMEOUT_SECONDS = 4.0


def network_online(timeout: float = DEFAULT_TIMEOUT_SECONDS) -> bool:
    """Whether DNS and a TCP path to Cloudflare's tunnel API are available."""
    try:
        addresses = socket.getaddrinfo(
            TUNNEL_API_HOST,
            TUNNEL_API_PORT,
            type=socket.SOCK_STREAM,
        )
    except OSError:
        return False
    for family, socktype, protocol, _, sockaddr in addresses[:2]:
        probe = socket.socket(family, socktype, protocol)
        probe.settimeout(timeout)
        try:
            probe.connect(sockaddr)
            return True
        except OSError:
            continue
        finally:
            probe.close()
    return False

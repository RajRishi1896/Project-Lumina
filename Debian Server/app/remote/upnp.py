"""Best-effort UPnP port mapping for Tier 3.

Routers at schools frequently ship UPnP disabled or broken. Nothing here may
raise into startup: a failed mapping only means Tier 3 is unavailable and the
tunnel remains the fallback. The mapping is renewed by the router's own
lease handling; the hub re-runs this on every boot.
"""

import logging

logger = logging.getLogger("lumina.remote")

MAPPING_DESCRIPTION = "Lumina Hub"


def _is_public(address: str) -> bool:
    """Whether a reported external address is globally routable."""
    if not address or address == "0.0.0.0":
        return False
    if address.startswith(("10.", "192.168.", "127.", "169.254.")):
        return False
    if address.startswith("172."):
        try:
            second = int(address.split(".")[1])
        except (IndexError, ValueError):
            return False
        if 16 <= second <= 31:
            return False
    return True


def direct_wan_allowed() -> bool:
    """Whether a direct WAN route can be offered without leaking credentials.

    Tier 3 serves the hub on its public address. Until the hub holds a
    certificate that names that address (for example a DDNS name), the only
    reachable scheme is plain HTTP, which would put passwords and session
    cookies on the public internet in cleartext. The tunnel stays the only
    remote path until then.
    """
    return False


def map_port(local_port: int = 8000, external_port: int = 8000) -> dict | None:
    """Ask the gateway to forward a public TCP port, returning details or None."""
    try:
        import miniupnpc
    except ImportError:
        logger.info("UPnP unavailable: miniupnpc is not installed")
        return None

    try:
        upnp = miniupnpc.UPnP()
        upnp.discoverdelay = 2000
        if upnp.discover() < 1:
            logger.info("UPnP unavailable: no gateway answered discovery")
            return None
        if not upnp.selectigd():
            logger.info("UPnP unavailable: no internet gateway device selected")
            return None

        external_ip = upnp.externalipaddress()
        if not _is_public(external_ip):
            logger.info("UPnP skipped: gateway reports non-public address %s", external_ip)
            return None

        internal_host = upnp.lanaddr
        try:
            upnp.addportmapping(
                external_port, "TCP", internal_host, local_port,
                MAPPING_DESCRIPTION, "", 0,
            )
        except TypeError:
            # miniupnpc < 2.1 has no lease argument.
            upnp.addportmapping(
                external_port, "TCP", internal_host, local_port,
                MAPPING_DESCRIPTION, "",
            )

        mapping = upnp.getspecificportmapping(external_port, "TCP")
        if not mapping:
            logger.info("UPnP mapping was not confirmed by the gateway")
            return None
        logger.info(
            "UPnP mapped %s:%s to %s:%s", external_ip, external_port,
            internal_host, local_port,
        )
        return {
            "external_ip": external_ip,
            "external_port": external_port,
            "internal_host": internal_host,
        }
    except Exception as error:
        logger.info("UPnP mapping failed: %s", error)
        return None


def remove_port(external_port: int = 8000) -> None:
    """Remove the mapping on shutdown; failures are irrelevant to the hub."""
    try:
        import miniupnpc
        upnp = miniupnpc.UPnP()
        upnp.discoverdelay = 1000
        if upnp.discover() < 1 or not upnp.selectigd():
            return
        upnp.deleteportmapping(external_port, "TCP")
    except Exception:
        pass

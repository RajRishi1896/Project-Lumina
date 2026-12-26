"""Keep the Cloudflare Quick Tunnel and Worker record alive.

The Worker record expires after ten minutes, so a healthy hub republishes
every four minutes. A failed tunnel start or publish happens most often at
boot, before the network is up, and should recover in seconds instead of
waiting a whole healthy interval: failures back off from 15 seconds up to
four minutes. While remote access is disabled the loop only rechecks cheap
in-memory state every 15 seconds.
"""

import asyncio
import logging

HEALTHY_INTERVAL_SECONDS = 240
INITIAL_RETRY_SECONDS = 15
MAX_RETRY_SECONDS = 240


async def run(state, tunnel, rendezvous, *, sleep=asyncio.sleep,
              max_iterations=None, lock=None):
    """Publish periodically, restarting a dead tunnel and backing off on failure.

    The first check runs soon after boot so a failed startup restore recovers
    in seconds; healthy runs then settle into the four-minute interval.
    ``lock`` serializes start, stop and publish with the admin routes.
    ``max_iterations`` bounds the loop for tests; production leaves it unset.
    """
    if lock is None:
        lock = asyncio.Lock()
    delay = INITIAL_RETRY_SECONDS
    retrying = False
    iterations = 0
    while max_iterations is None or iterations < max_iterations:
        await sleep(delay)
        iterations += 1
        async with lock:
            if not state.load()["enabled"]:
                delay = INITIAL_RETRY_SECONDS
                retrying = False
                continue
            try:
                if not tunnel.alive():
                    await tunnel.start()
                if not tunnel.url:
                    raise RuntimeError("tunnel URL is not ready")
                published = await rendezvous.publish()
                if published is False:
                    raise RuntimeError("rendezvous publish failed")
            except Exception:
                next_delay = (
                    INITIAL_RETRY_SECONDS
                    if not retrying
                    else min(delay * 2, MAX_RETRY_SECONDS)
                )
                logging.getLogger("lumina.remote").exception(
                    "Remote heartbeat failed; retrying in %s seconds",
                    next_delay,
                )
                retrying = True
                delay = next_delay
                continue
            retrying = False
            delay = HEALTHY_INTERVAL_SECONDS

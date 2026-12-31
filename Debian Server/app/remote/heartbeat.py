"""Keep the Cloudflare Quick Tunnel and Worker record alive.

The Worker record expires after ten minutes, so a healthy hub republishes
every four minutes. A failed tunnel start or publish happens most often at
boot, before the network is up, and should recover in seconds instead of
waiting a whole healthy interval: failures back off from 15 seconds up to
four minutes. While remote access is disabled the loop sleeps on a wake event
instead of polling; enabling or disabling remote access wakes it immediately.
"""

import asyncio
import inspect
import logging
import time

HEALTHY_INTERVAL_SECONDS = 240
INITIAL_RETRY_SECONDS = 15
MAX_RETRY_SECONDS = 240
# How often to recheck connectivity while the hub has no network path.
OFFLINE_POLL_SECONDS = 30
# Cloudflare quick-tunnel hostnames take minutes to publish in DNS; do not
# restart a fresh tunnel until it has had time to become reachable.
HEALTH_GRACE_SECONDS = 900

# Set by the remote admin routes after enable/disable so the heartbeat stops
# its idle wait or healthy sleep and re-reads state at once. The app lifespan
# installs a fresh Event bound to its own loop before starting the task.
wake_event = asyncio.Event()


async def run(state, tunnel, rendezvous, *, sleep=asyncio.sleep,  # noqa: PLR0913
              max_iterations=None, lock=None, wake=None, network_probe=None):
    """Publish periodically, restarting a dead tunnel and backing off on failure.

    The first check runs soon after boot so a failed startup restore recovers
    in seconds; healthy runs then settle into the four-minute interval.
    ``lock`` serializes start, stop and publish with the admin routes.
    ``wake`` (normally :data:`wake_event`) replaces timer polling while
    disabled and lets enable/disable interrupt a waiting interval.
    ``max_iterations`` bounds the loop for tests; production leaves it unset.
    """
    if lock is None:
        lock = asyncio.Lock()
    delay = INITIAL_RETRY_SECONDS
    retrying = False
    offline_paused = False
    iterations = 0

    async def _event(summary: str, severity: str, **kwargs) -> None:
        try:
            from app import hub_events

            await hub_events.notify(summary, category="remote", severity=severity, **kwargs)
        except Exception:
            logging.getLogger("lumina.remote").exception("Could not record remote event")
    while max_iterations is None or iterations < max_iterations:
        if wake is None:
            await sleep(delay)
        elif not state.load()["enabled"]:
            await wake.wait()
            wake.clear()
            delay = INITIAL_RETRY_SECONDS
            retrying = False
        else:
            try:
                await asyncio.wait_for(wake.wait(), timeout=delay)
                wake.clear()
                delay = INITIAL_RETRY_SECONDS
                retrying = False
            except asyncio.TimeoutError:
                pass
        iterations += 1
        async with lock:
            if not state.load()["enabled"]:
                delay = INITIAL_RETRY_SECONDS
                retrying = False
                offline_paused = False
                continue
            try:
                if network_probe is not None:
                    if inspect.iscoroutinefunction(network_probe):
                        online = await network_probe()
                    else:
                        result = await asyncio.to_thread(network_probe)
                        online = (
                            await result if asyncio.iscoroutine(result) else result
                        )
                    if not online:
                        if not offline_paused:
                            logging.getLogger("lumina.remote").info(
                                "Network unavailable; pausing remote access retries"
                            )
                            await _event(
                                "Network unavailable; remote access paused until connectivity returns",
                                "warning",
                            )
                            offline_paused = True
                        delay = OFFLINE_POLL_SECONDS
                        retrying = False
                        continue
                    if offline_paused:
                        logging.getLogger("lumina.remote").info(
                            "Network is back; resuming remote access"
                        )
                        await _event("Network restored; remote access resumed", "notice")
                        offline_paused = False
                        delay = INITIAL_RETRY_SECONDS
                        retrying = False
                if not tunnel.alive():
                    await tunnel.start()
                if not tunnel.url:
                    raise RuntimeError("tunnel URL is not ready")
                probe = getattr(tunnel, "probe", None)
                started_at = getattr(tunnel, "started_at", 0.0)
                if (
                    callable(probe)
                    and started_at
                    and time.monotonic() - started_at >= HEALTH_GRACE_SECONDS
                    and not await probe()
                ):
                    logging.getLogger("lumina.remote").warning(
                        "Quick Tunnel health check failed; restarting cloudflared"
                    )
                    await _event(
                        "Cloudflare tunnel health check failed; restarting tunnel",
                        "warning",
                    )
                    await tunnel.stop()
                    await tunnel.start()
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

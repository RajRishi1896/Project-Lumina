"""Cloudflare Quick Tunnel lifecycle for Tier 4.

The hub listens on HTTPS with a private CA, so the tunnel must target
``https://127.0.0.1:8000`` and skip origin verification (the certificate is
self-signed and its hostname is the LAN address, which cloudflared cannot
know). Cloudflare terminates public TLS with a trusted ``trycloudflare.com``
certificate, so the Android client uses the platform trust store for this tier
instead of its pinned hub CA.

State is written only to the gitignored ``data/`` directory, and the child
process is terminated on shutdown so no orphan keeps a public URL alive.
"""

import asyncio
import json
import logging
import re
import shutil
import time
import urllib.error
import urllib.request

from app.remote import state

logger = logging.getLogger("lumina.remote")

# Exclude Cloudflare's API hostname printed in startup logs (not a tunnel).
URL_PATTERN = re.compile(
    r"https://(?!api\.|www\.)[a-z0-9-]+\.trycloudflare\.com"
)
START_TIMEOUT_SECONDS = 25
STOP_TIMEOUT_SECONDS = 8
HEALTH_PROBE_TIMEOUT_SECONDS = 10


class TunnelError(RuntimeError):
    """Raised when cloudflared is missing or never prints a public URL."""


def origin_url() -> str:
    """Return the origin cloudflared should proxy."""
    from app.tls_config import is_configured
    scheme = "https" if is_configured() else "http"
    return f"{scheme}://127.0.0.1:8000"


class QuickTunnel:
    """Owns one cloudflared child process and its public URL."""

    def __init__(self) -> None:
        self._process: asyncio.subprocess.Process | None = None
        self._readers: list[asyncio.Task] = []
        self._started_at = 0.0

    @property
    def url(self) -> str | None:
        """The current public URL, or None while stopped."""
        return state.load()["tunnel_url"]

    @property
    def started_at(self) -> float:
        """Monotonic time when the current tunnel URL became ready."""
        return self._started_at

    async def probe(self) -> bool:
        """Check that the public tunnel URL currently proxies the hub /ping."""
        url = self.url
        if not url:
            return False

        def _fetch() -> bool:
            request = urllib.request.Request(
                f"{url}/ping", headers={"User-Agent": "LuminaHub/1.0"}
            )
            try:
                with urllib.request.urlopen(
                    request, timeout=HEALTH_PROBE_TIMEOUT_SECONDS
                ) as response:
                    return 200 <= response.status < 300
            except (urllib.error.URLError, OSError, ValueError):
                return False

        return await asyncio.to_thread(_fetch)

    async def start(self) -> str:
        """Spawn cloudflared and return the printed public URL."""
        if self._process is not None and self._process.returncode is None:
            if self.url:
                return self.url
            raise TunnelError("cloudflared is still starting")

        binary = shutil.which("cloudflared")
        if binary is None:
            raise TunnelError(
                "cloudflared is not installed. Run setup_hub.sh or install the "
                "cloudflared package to use remote access."
            )

        origin = origin_url()
        arguments = [
            binary, "tunnel", "--url", origin, "--no-autoupdate",
        ]
        if origin.startswith("https://"):
            arguments.append("--no-tls-verify")

        self._process = await asyncio.create_subprocess_exec(
            *arguments,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        # A URL left by a previous run is dead: drop it until this process
        # prints its own URL so the heartbeat cannot republish a stale one.
        state.save(tunnel_url=None)
        found: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        tail: list[str] = []
        reads = [
            asyncio.create_task(self._read(self._process.stdout, found, tail)),
            asyncio.create_task(self._read(self._process.stderr, found, tail)),
        ]
        # Keep reading after the URL is found so cloudflared's log pipe never
        # fills and blocks its connection goroutines.
        self._readers = reads
        fail_task = asyncio.create_task(self._fail_if_exited(reads, found))
        try:
            url = await asyncio.wait_for(found, START_TIMEOUT_SECONDS)
        except asyncio.TimeoutError:
            fail_task.cancel()
            await asyncio.gather(fail_task, return_exceptions=True)
            await self.stop()
            detail = tail[-1] if tail else "no output"
            raise TunnelError(f"cloudflared did not publish a URL: {detail}") from None
        except TunnelError:
            fail_task.cancel()
            await asyncio.gather(fail_task, return_exceptions=True)
            await self.stop()
            raise
        fail_task.cancel()
        await asyncio.gather(fail_task, return_exceptions=True)

        self._started_at = time.monotonic()
        state.save(tunnel_url=url)
        logger.info("Quick Tunnel ready: %s", url)
        try:
            from app import hub_events

            await hub_events.notify(
                f"New Cloudflare tunnel URL: {url}",
                category="remote",
                severity="notice",
                resource_name=url,
            )
        except Exception:
            logger.exception("Could not record tunnel change event")
        return url

    @staticmethod
    async def _read(stream, found: asyncio.Future, tail: list[str]) -> None:
        """Scan one output stream for the public URL."""
        while True:
            line = await stream.readline()
            if not line:
                return
            text = line.decode("utf-8", "replace").strip()
            if text:
                tail.append(text)
                del tail[:-20]
            match = URL_PATTERN.search(text)
            if match and not found.done():
                found.set_result(match.group(0))

    @staticmethod
    async def _fail_if_exited(reads, found: asyncio.Future) -> None:
        """Fail the URL wait when cloudflared exits without printing one."""
        await asyncio.gather(*reads, return_exceptions=True)
        if not found.done():
            found.set_exception(
                TunnelError("cloudflared exited before publishing a URL")
            )

    async def _cancel_readers(self) -> None:
        readers = self._readers
        self._readers = []
        for task in readers:
            task.cancel()
        if readers:
            await asyncio.gather(*readers, return_exceptions=True)

    async def stop(self) -> None:
        """Terminate cloudflared and clear the published URL."""
        process = self._process
        self._process = None
        self._started_at = 0.0
        if process is not None and process.returncode is None:
            process.terminate()
            try:
                await asyncio.wait_for(process.wait(), STOP_TIMEOUT_SECONDS)
            except asyncio.TimeoutError:
                process.kill()
                await process.wait()
        await self._cancel_readers()
        state.save(tunnel_url=None)

    def alive(self) -> bool:
        """Whether the child process is still running."""
        return self._process is not None and self._process.returncode is None


tunnel = QuickTunnel()
# Serializes tunnel start/stop and rendezvous publish/unpublish across the
# admin routes and the background heartbeat, so disabling cannot race a late
# publish or a tunnel start that was already in flight.
lifecycle_lock = asyncio.Lock()


def read_state_file() -> dict:
    """Expose the on-disk tunnel state for the status route."""
    try:
        with open("data/tunnel_state.json", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}

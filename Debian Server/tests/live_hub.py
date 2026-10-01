"""Start an isolated copy of the hub behind a real loopback HTTP server."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

import httpx
import pytest


ADMIN_USERNAME = "admin"
ADMIN_PASSWORD = "lumina2026"
DEFAULT_STARTUP_TIMEOUT = 45.0


@dataclass(frozen=True)
class LiveHub:
    """Addresses and process handle for one disposable hub instance."""

    url: str
    root: Path
    database: Path
    process: subprocess.Popen[bytes]


class HubStartupError(RuntimeError):
    """Raised when an isolated hub process fails to become ready."""


def _copy_server(source: Path, destination: Path) -> None:
    """Stage only application code and static assets in the isolated root."""
    ignored = shutil.ignore_patterns("__pycache__", "*.pyc")
    shutil.copytree(source / "app", destination / "app", ignore=ignored)
    shutil.copytree(source / "static", destination / "static", ignore=ignored)
    shutil.copy2(source / "zim_handler.py", destination / "zim_handler.py")
    (destination / "data").mkdir()


_CHILD_LAUNCHER = r'''import asyncio
import os
from pathlib import Path
import socket

import app.api as api
import app.routers.system_stats as system_stats
import uvicorn


def _skip_host_hotspot_changes():
    return None


async def _skip_host_wifi_detection():
    # Preserve the module's legitimate default capability state. Only the
    # probe which inspects or configures the host is replaced in this child.
    return None


api._restore_hotspot = _skip_host_hotspot_changes
system_stats.detect_wifi_caps = _skip_host_wifi_detection

listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
listener.bind(("127.0.0.1", 0))
listener.listen(socket.SOMAXCONN)
listener.setblocking(False)

port_path = Path(os.environ["LUMINA_LISTENER_PORT_PATH"])
pending_path = port_path.with_suffix(".tmp")
pending_path.write_text(str(listener.getsockname()[1]), encoding="ascii")
pending_path.replace(port_path)

server = uvicorn.Server(uvicorn.Config(api.app, host="127.0.0.1", lifespan="on", log_level="warning"))
asyncio.run(server.serve(sockets=[listener]))
'''


@contextmanager
def start_hub(
    root: Path | None = None,
    *,
    seed: Callable[[LiveHub], None] | None = None,
    startup_timeout: float = DEFAULT_STARTUP_TIMEOUT,
) -> Iterator[LiveHub]:
    """Run a fresh, real Uvicorn app on an ephemeral loopback port.

    ``root`` optionally selects the parent directory for temporary state;
    otherwise the operating system's temporary directory is used. ``seed``
    runs after production lifespan startup and ``/ping`` readiness, with the
    isolated database path exposed through ``LiveHub``. The child stubs only
    host-facing WiFi/hotspot probes. The child binds the listener itself and
    reports its port before handing that same socket to Uvicorn.
    """
    if startup_timeout <= 0:
        raise ValueError("startup_timeout must be positive")

    parent = Path(root).resolve() if root is not None else None
    if parent is not None:
        parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="lumina-hub-", dir=parent) as scratch:
        hub_root = Path(scratch)
        source = Path(__file__).resolve().parents[1]
        _copy_server(source, hub_root)

        port_path = hub_root / ".listener-port"
        log_path = hub_root / "server.log"
        environment = os.environ.copy()
        environment["PYTHONPATH"] = str(hub_root)
        environment["LUMINA_LISTENER_PORT_PATH"] = str(port_path)

        process: subprocess.Popen[bytes] | None = None
        log_stream = log_path.open("wb", buffering=0)
        try:
            creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
            process = subprocess.Popen(
                [sys.executable, "-c", _CHILD_LAUNCHER],
                cwd=hub_root,
                env=environment,
                stdout=log_stream,
                stderr=subprocess.STDOUT,
                creationflags=creation_flags,
            )
            deadline = time.monotonic() + startup_timeout
            port: int | None = None
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    break
                try:
                    port = int(port_path.read_text(encoding="ascii").strip())
                    if 0 < port < 65536:
                        break
                    port = None
                except (FileNotFoundError, OSError, ValueError):
                    pass
                time.sleep(0.05)

            log_stream.flush()
            if port is None:
                details = log_path.read_text(encoding="utf-8", errors="replace")
                if process.poll() is not None:
                    raise HubStartupError(
                        f"Temporary hub exited with status {process.returncode} before binding.\n{details}"
                    )
                raise HubStartupError(
                    f"Temporary hub did not bind within {startup_timeout:g} seconds.\n{details}"
                )

            url = f"http://127.0.0.1:{port}"
            ready = False
            last_status: int | None = None
            with httpx.Client(trust_env=False, timeout=0.75) as client:
                while time.monotonic() < deadline:
                    if process.poll() is not None:
                        break
                    try:
                        response = client.get(url + "/ping")
                    except httpx.TransportError:
                        time.sleep(0.1)
                        continue
                    last_status = response.status_code
                    if last_status == 200:
                        ready = True
                        break
                    time.sleep(0.1)

            if not ready:
                log_stream.flush()
                details = log_path.read_text(encoding="utf-8", errors="replace")
                status_note = f" Last /ping status: {last_status}." if last_status is not None else ""
                if process.poll() is not None:
                    raise HubStartupError(
                        f"Temporary hub exited with status {process.returncode} before readiness.{status_note}\n{details}"
                    )
                raise HubStartupError(
                    f"Temporary hub did not become ready within {startup_timeout:g} seconds.{status_note}\n{details}"
                )

            hub = LiveHub(
                url=url,
                root=hub_root,
                database=hub_root / "data" / "hub.db",
                process=process,
            )
            if seed is not None:
                seed(hub)
            yield hub
        finally:
            if process is not None and process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=10)
            log_stream.close()


@pytest.fixture
def live_hub() -> Iterator[LiveHub]:
    """Provide one fresh live HTTP server for an integration test."""
    with start_hub() as hub:
        yield hub

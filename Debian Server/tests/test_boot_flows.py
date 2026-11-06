"""Boot-path flows: the production entry point and its static/ requirement.

The pytest workspace always copies static/ into the temp cwd, and the browser
journeys boot the TLS launcher. These tests cover the other real boots: the
plaintext fallback of ``python main.py`` that a fresh provision takes before a
certificate exists, and the import error when the hub is started outside its
install directory.
"""

import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import closing

import httpx

from tests.live_hub import _copy_server

_PING = {"status": "pong"}


def _free_ephemeral_port() -> int:
    with closing(socket.socket(socket.AF_INET, socket.SOCK_STREAM)) as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def test_plaintext_entry_point_boots_and_serves_ping() -> None:
    """Without TLS material, python main.py must boot the full app and docs."""
    with tempfile.TemporaryDirectory(prefix="lumina-entry-") as scratch:
        hub = Path(scratch)
        _copy_server(Path(__file__).resolve().parents[1], hub)
        port = _free_ephemeral_port()
        entry = hub / "main.py"
        entry.write_text(
            entry.read_text(encoding="utf-8").replace("PORT = 8000", f"PORT = {port}"),
            encoding="utf-8",
        )
        log_path = hub / "entry.log"
        creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        process = subprocess.Popen(
            [sys.executable, "main.py"],
            cwd=hub,
            stdout=log_path.open("wb"),
            stderr=subprocess.STDOUT,
            creationflags=creation_flags,
        )
        try:
            deadline = time.time() + 45
            response = None
            docs = None
            schema = None
            last_error = ""
            while response is None and time.time() < deadline:
                try:
                    with httpx.Client(
                        base_url=f"http://127.0.0.1:{port}", timeout=2, trust_env=False
                    ) as client:
                        candidate = client.get("/ping")
                        if candidate.status_code == 200:
                            response = candidate
                            docs = client.get("/docs")
                            schema = client.get("/openapi.json")
                        else:
                            last_error = f"/ping answered HTTP {candidate.status_code}"
                except httpx.HTTPError as error:
                    last_error = f"{type(error).__name__}: {error}"
                if response is None:
                    time.sleep(0.4)
            assert response is not None, (
                f"/ping never became ready: {last_error}\nlog tail:\n"
                + "\n".join(
                    log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-20:]
                )
            )
            assert response.json() == _PING
            assert docs.status_code == 200
            assert schema.status_code == 200
        finally:
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=15)


def test_boot_without_static_names_the_fix() -> None:
    """A hub launched outside its install directory must say where to start."""
    with tempfile.TemporaryDirectory(prefix="lumina-no-static-") as scratch:
        environment = os.environ.copy()
        environment["PYTHONPATH"] = str(Path(__file__).resolve().parents[1])
        result = subprocess.run(
            [sys.executable, "-c", "import app.api"],
            cwd=scratch,
            env=environment,
            capture_output=True,
            text=True,
            timeout=120,
        )
        assert result.returncode != 0, "importing app.api outside its install must fail"
        report = (result.stderr or "").strip()
        assert "static/ not found" in report
        assert "install directory" in report

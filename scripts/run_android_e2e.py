"""Run Android journeys against a disposable HTTPS hub and test database."""

import argparse
import base64
from contextlib import closing
import json
import os
from pathlib import Path
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlparse

import fitz
import httpx


REPO_ROOT = Path(__file__).resolve().parents[1]
FLASHCARD_JOURNEY = "flashcard submission survives hub outage and database reopen then replays"
sys.path.insert(0, str(REPO_ROOT / "Debian Server"))
from tests.live_hub import LiveHub, start_hub


def _hub_ca(hub: LiveHub) -> str:
    """Return the hub's CA path; the Android journeys only run over HTTPS."""
    if hub.ca_path is None:
        raise SystemExit("The E2E hub must be served over HTTPS (tls=True).")
    return str(hub.ca_path)


def seed_students_and_lesson(hub: LiveHub) -> str:
    """Create only the accounts and PDF needed by the Android journeys."""
    with httpx.Client(
        base_url=hub.url, timeout=15, trust_env=False, verify=_hub_ca(hub)
    ) as client:
        for username, name in (("e2e_student_a", "Student A"), ("e2e_student_b", "Student B")):
            response = client.post("/register", json={
                "username": username, "name": name, "password": "E2ePass123", "grade": "9",
            })
            response.raise_for_status()
        response = client.post("/token", data={"username": "admin", "password": "lumina2026"})
        response.raise_for_status()
        with fitz.open() as document:
            document.new_page().insert_text((72, 72), "Offline learning persists.")
            pdf = document.tobytes()
        response = client.post("/teacher/upload", params={
            "title": "E2E offline lesson", "type": "textbook", "subject": "General", "grade": "9",
        }, files={"file": ("lesson.pdf", pdf, "application/pdf")})
        response.raise_for_status()
        response = client.get("/resources")
        response.raise_for_status()
        lesson = next(item for item in response.json() if item["title"] == "E2E offline lesson")
        return lesson["id"]


def stop_test_process(process: subprocess.Popen) -> None:
    """Stop the runner's Flutter process tree on failure or interruption."""
    if process.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
            timeout=15, check=False, capture_output=True,
        )
    else:
        os.killpg(process.pid, signal.SIGTERM)
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
    process.wait(timeout=15)


def verify_submission(hub: LiveHub, *, expect_submission: bool) -> None:
    """Check the received payload without adding a test-only application API."""
    with closing(sqlite3.connect(hub.database)) as database:
        rows = database.execute(
            "SELECT s.cards_json, u.username FROM flashcard_submissions s "
            "JOIN scholars u ON u.id = s.student_id WHERE s.title = ?",
            ("E2E offline replay deck",),
        ).fetchall()
    if not expect_submission and not rows:
        return
    assert len(rows) == 1, "Offline replay must create exactly one submission."
    assert rows[0][1] == "e2e_student_a"
    assert json.loads(rows[0][0]) == [{
        "front": "What must survive reconnect?", "back": "The saved answer.",
    }]


def prepare_emulator_network(adb_command: list[str]) -> None:
    """Require a default route, connecting the visible open test AP if needed."""
    deadline = time.monotonic() + 30

    def read(*arguments: str) -> str:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        return subprocess.run(
            [*adb_command, "shell", *arguments], capture_output=True, text=True,
            timeout=min(5, remaining), check=True,
        ).stdout

    def connected() -> bool:
        network = re.search(r"Active default network:\s+(\S+)", read("dumpsys", "connectivity"))
        return bool(network and network.group(1) != "none")

    try:
        if connected():
            return
        read("cmd", "wifi", "start-scan")
        connecting = False
        while time.monotonic() < deadline:
            if not connecting:
                scan = read("cmd", "wifi", "list-scan-results")
                if re.search(r"\bAndroidWifi\s+\[ESS\]\s*$", scan, re.MULTILINE):
                    read("cmd", "wifi", "connect-network", "AndroidWifi", "open")
                    connecting = True
            if connected():
                return
            time.sleep(min(0.25, max(0, deadline - time.monotonic())))
    except (TimeoutError, subprocess.TimeoutExpired, subprocess.CalledProcessError):
        pass
    raise SystemExit("Connect the disposable emulator to AndroidWifi; network setup did not finish.")


def main() -> None:
    """Start isolated fixtures, forward loopback, run tests, and clean up."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--device", required=True, help="Disposable Android emulator serial")
    parser.add_argument("--adb", default="adb")
    parser.add_argument("--flutter", default="flutter")
    parser.add_argument("--timeout", type=int, default=900, help="Flutter command deadline in seconds")
    parser.add_argument("--plain-name", help="Run one journey independently")
    arguments = parser.parse_args()
    if not re.fullmatch(r"emulator-\d+", arguments.device):
        parser.error("Use a disposable emulator, not a physical device.")
    if not 1 <= arguments.timeout <= 1800:
        parser.error("--timeout must be between 1 and 1800 seconds.")
    adb = shutil.which(arguments.adb)
    flutter = shutil.which(arguments.flutter)
    if not adb or not flutter:
        parser.error("adb and flutter must be available; pass their executable paths if necessary.")
    adb_command = [adb, "-s", arguments.device]
    emulator = subprocess.run(
        [*adb_command, "shell", "getprop", "ro.kernel.qemu"],
        capture_output=True, text=True, timeout=15, check=True,
    )
    if emulator.stdout.strip() != "1":
        parser.error("The selected device is not an Android emulator.")
    prepare_emulator_network(adb_command)
    with tempfile.TemporaryDirectory(prefix="lumina-android-e2e-") as temporary:
        with start_hub(Path(temporary) / "hub", tls=True) as hub:
            resource_id = seed_students_and_lesson(hub)
            port = urlparse(hub.url).port
            forward = f"tcp:{port}"
            try:
                subprocess.run([*adb_command, "reverse", forward, forward], timeout=15, check=True)
                defines = {
                    "LUMINA_E2E_HUB_URL": hub.url,
                    "LUMINA_E2E_HUB_CA": base64.b64encode(
                        Path(_hub_ca(hub)).read_bytes()
                    ).decode("ascii"),
                    "LUMINA_E2E_USERNAME": "e2e_student_a",
                    "LUMINA_E2E_SECOND_USERNAME": "e2e_student_b",
                    "LUMINA_E2E_PASSWORD": "E2ePass123",
                    "LUMINA_E2E_RESOURCE_ID": resource_id,
                    "LUMINA_E2E_RESOURCE_TITLE": "E2E offline lesson",
                }
                command = [
                    flutter, "test", "integration_test/profile_offline_workflow_test.dart",
                    "-d", arguments.device, "--reporter", "expanded",
                    *[f"--dart-define={key}={value}" for key, value in defines.items()],
                ]
                if arguments.plain_name:
                    command.extend(["--plain-name", arguments.plain_name])
                if os.name == "nt":
                    command = (
                        f'"{os.environ.get("COMSPEC", "cmd.exe")}" /d /s /c '
                        f'"{subprocess.list2cmdline(command)}"'
                    )
                process = subprocess.Popen(
                    command, cwd=REPO_ROOT / "EduMesh-Android",
                    start_new_session=os.name != "nt",
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
                    stdout=sys.stdout, stderr=sys.stderr,
                )
                try:
                    result = process.wait(timeout=arguments.timeout)
                finally:
                    stop_test_process(process)
                if result:
                    raise SystemExit(f"Flutter integration tests exited with status {result}.")
                # Match Flutter's plain-name substring filter for the backend check.
                verify_submission(hub, expect_submission=(
                    arguments.plain_name is None or arguments.plain_name in FLASHCARD_JOURNEY
                ))
            finally:
                subprocess.run(
                    [*adb_command, "reverse", "--remove", forward],
                    timeout=15, check=False, capture_output=True,
                )


if __name__ == "__main__":
    main()

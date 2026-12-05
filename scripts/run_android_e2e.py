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

import pymupdf
import httpx


REPO_ROOT = Path(__file__).resolve().parents[1]
FLASHCARD_JOURNEY = "flashcard submission survives hub outage and database reopen then replays"
QUIZ_JOURNEY = "downloaded quiz keeps graded attempts online and replays offline answers"
PROFILE_JOURNEY_NAMES = (
    "profile switch keeps a real downloaded lesson isolated and available offline",
    FLASHCARD_JOURNEY,
    QUIZ_JOURNEY,
    "completed course can be left offline without returning after reconnect",
    "Android SQLite keeps ZIM identity and cached local service mappings",
)
VIDEO_COURSE_JOURNEY = (
    "hub video uses pinned native TLS and course completion survives mini-player handoffs"
)
sys.path.insert(0, str(REPO_ROOT / "Debian Server"))
from tests.live_hub import ADMIN_PASSWORD, LiveHub, start_hub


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
        response = client.post("/token", data={"username": "admin", "password": ADMIN_PASSWORD})
        response.raise_for_status()
        with pymupdf.open() as document:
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


def seed_video_course(hub: LiveHub, video_path: Path) -> tuple[str, str, str]:
    """Publish and enroll a sequential two-video course on the HTTPS hub."""
    title = "E2E native TLS course"
    topic_title = "E2E sequential topic"
    video_titles = ("E2E TLS lesson", "E2E unlocked lesson")
    with httpx.Client(
        base_url=hub.url, timeout=15, trust_env=False, verify=_hub_ca(hub)
    ) as client:
        response = client.post("/token", data={"username": "admin", "password": ADMIN_PASSWORD})
        response.raise_for_status()
        response = client.post("/api/teacher/courses", json={
            "title": title, "description": "Native playback E2E fixture",
            "subject": "General", "grade": 9, "language": "en",
        })
        response.raise_for_status()
        course_id = response.json()["id"]
        response = client.post(
            f"/api/teacher/courses/{course_id}/topics",
            json={"title": topic_title, "unlock_mode": "sequential"},
        )
        response.raise_for_status()
        topic_id = response.json()["id"]
        resource_ids = []
        for video_title in video_titles:
            response = client.post(
                f"/api/teacher/courses/{course_id}/upload-resource",
                params={
                    "resource_type": "videos",
                    "title": video_title,
                    "topic_id": topic_id,
                },
                files={"file": ("native-video.mp4", video_path.read_bytes(), "video/mp4")},
            )
            response.raise_for_status()
            resource_ids.append(response.json()["id"])
        response = client.post(f"/api/teacher/courses/{course_id}/publish")
        response.raise_for_status()

        response = client.post(
            "/student/token",
            json={"username": "e2e_student_a", "password": "E2ePass123"},
        )
        response.raise_for_status()
        client.headers["Authorization"] = f"Bearer {response.json()['token']}"
        response = client.post(f"/api/courses/{course_id}/enroll")
        response.raise_for_status()

    return course_id, resource_ids[0], resource_ids[1]


def seed_quiz(hub: LiveHub) -> str:
    """Publish a quiz through the real teacher API."""
    with httpx.Client(
        base_url=hub.url, timeout=15, trust_env=False, verify=_hub_ca(hub)
    ) as client:
        client.post("/token", data={
            "username": "admin", "password": ADMIN_PASSWORD,
        }).raise_for_status()
        response = client.post("/api/teacher/quiz-resource", json={
            "title": "E2E quiz", "subject": "General", "grade": "9",
            "pass_threshold": 0.5, "shuffle_mode": "none",
            "questions": [{
                "id": "next-number", "type": "mcq",
                "question": "Which number comes after 3?",
                "options": ["4", "14"], "correct_answer": 0,
            }],
        })
        response.raise_for_status()
        return response.json()["id"]


def make_video_fixture(ffmpeg: str, destination: Path) -> None:
    """Generate a small standards-compatible H.264 MP4 for native playback."""
    subprocess.run(
        [
            ffmpeg, "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
            "testsrc=size=160x90:rate=15", "-t", "60", "-an", "-c:v", "libx264",
            "-preset", "ultrafast", "-tune", "zerolatency", "-pix_fmt", "yuv420p",
            "-movflags", "+faststart", str(destination),
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )
    if not destination.is_file() or destination.stat().st_size == 0:
        raise SystemExit("ffmpeg did not produce the Android video fixture.")


def verify_video_course(hub: LiveHub, *, course_id: str) -> None:
    """Verify completed progress reached the live hub for the video fixture."""
    with closing(sqlite3.connect(hub.database)) as database:
        row = database.execute(
            "SELECT completed, completed_count, total_resources, current_position "
            "FROM course_progress p JOIN scholars s ON s.id = p.student_id "
            "WHERE p.course_id = ? AND s.username = ?",
            (course_id, "e2e_student_a"),
        ).fetchone()
    assert row == (1, 2, 2, 2), f"Unexpected completed course progress: {row!r}"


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
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--timeout", type=int, default=900, help="Flutter command deadline in seconds")
    parser.add_argument("--plain-name", help="Run one journey independently")
    arguments = parser.parse_args()
    if not re.fullmatch(r"emulator-\d+", arguments.device):
        parser.error("Use a disposable emulator, not a physical device.")
    if not 1 <= arguments.timeout <= 1800:
        parser.error("--timeout must be between 1 and 1800 seconds.")
    journey_files = [
        "integration_test/profile_offline_workflow_test.dart",
        "integration_test/video_course_workflow_test.dart",
    ]
    if arguments.plain_name:
        journey_files = [
            test_file
            for test_file in journey_files
            if any(
                arguments.plain_name in name
                for name in (
                    PROFILE_JOURNEY_NAMES
                    if "profile_offline" in test_file
                    else (VIDEO_COURSE_JOURNEY,)
                )
            )
        ]
    if not journey_files:
        parser.error("--plain-name did not match an Android journey.")
    video_selected = (
        "integration_test/video_course_workflow_test.dart" in journey_files
    )
    adb = shutil.which(arguments.adb)
    flutter = shutil.which(arguments.flutter)
    ffmpeg = shutil.which(arguments.ffmpeg) if video_selected else None
    if not adb or not flutter or (video_selected and not ffmpeg):
        parser.error(
            "adb and flutter must be available; the video journey also requires ffmpeg. "
            "Pass executable paths if necessary."
        )
    adb_command = [adb, "-s", arguments.device]
    emulator = subprocess.run(
        [*adb_command, "shell", "getprop", "ro.kernel.qemu"],
        capture_output=True, text=True, timeout=15, check=True,
    )
    if emulator.stdout.strip() != "1":
        parser.error("The selected device is not an Android emulator.")
    prepare_emulator_network(adb_command)
    task_temp = Path(tempfile.gettempdir()) / "lumina-android-e2e"
    task_temp.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
        prefix="run-", dir=task_temp
    ) as temporary:
        with start_hub(Path(temporary) / "hub", tls=True) as hub:
            resource_id = seed_students_and_lesson(hub)
            course_id = video_resource_id = next_video_resource_id = None
            if video_selected:
                if ffmpeg is None:
                    raise RuntimeError("The video journey requires ffmpeg.")
                video_path = Path(temporary) / "native-video.mp4"
                make_video_fixture(ffmpeg, video_path)
                course_id, video_resource_id, next_video_resource_id = seed_video_course(
                    hub, video_path
                )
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
                    "LUMINA_ADMIN_PASSWORD": ADMIN_PASSWORD,
                    "LUMINA_E2E_RESOURCE_ID": resource_id,
                    "LUMINA_E2E_RESOURCE_TITLE": "E2E offline lesson",
                }
                if arguments.plain_name is None or arguments.plain_name in QUIZ_JOURNEY:
                    defines["LUMINA_E2E_QUIZ_ID"] = seed_quiz(hub)
                journeys = []
                if "integration_test/profile_offline_workflow_test.dart" in journey_files:
                    journeys.append(
                        ("integration_test/profile_offline_workflow_test.dart", defines)
                    )
                if video_selected:
                    if (
                        course_id is None
                        or video_resource_id is None
                        or next_video_resource_id is None
                    ):
                        raise RuntimeError("The video fixture was not seeded.")
                    journeys.append(
                        (
                            "integration_test/video_course_workflow_test.dart",
                            {
                                **defines,
                                "LUMINA_E2E_VIDEO_COURSE_ID": course_id,
                                "LUMINA_E2E_VIDEO_RESOURCE_ID": video_resource_id,
                                "LUMINA_E2E_NEXT_VIDEO_RESOURCE_ID": next_video_resource_id,
                                "LUMINA_E2E_VIDEO_COURSE_TITLE": "E2E native TLS course",
                                "LUMINA_E2E_VIDEO_TITLE": "E2E TLS lesson",
                                "LUMINA_E2E_NEXT_VIDEO_TITLE": "E2E unlocked lesson",
                            },
                        )
                    )
                for test_file, test_defines in journeys:
                    command = [
                        flutter, "test", test_file, "-d", arguments.device,
                        "--reporter", "expanded",
                        *[
                            f"--dart-define={key}={value}"
                            for key, value in test_defines.items()
                        ],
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
                        raise SystemExit(
                            f"Flutter integration tests exited with status {result}."
                        )
                    if "profile_offline" in test_file:
                        verify_submission(hub, expect_submission=(
                            arguments.plain_name is None
                            or arguments.plain_name in FLASHCARD_JOURNEY
                        ))
                    else:
                        if course_id is None:
                            raise RuntimeError("The video fixture was not seeded.")
                        verify_video_course(hub, course_id=course_id)
            finally:
                subprocess.run(
                    [*adb_command, "reverse", "--remove", forward],
                    timeout=15, check=False, capture_output=True,
                )


if __name__ == "__main__":
    main()

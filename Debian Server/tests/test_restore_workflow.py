"""End-to-end restore_hub.sh checks with temporary data and a stub service."""

from __future__ import annotations

import io
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tarfile
import time

import pytest


SERVER_ROOT = Path(__file__).resolve().parents[1]
BASH = shutil.which("bash")
pytestmark = pytest.mark.skipif(
    os.name != "posix" or BASH is None,
    reason="The end-to-end restore workflow exercises Linux Bash and system commands.",
)


SYSTEMCTL_STUB = r'''#!/usr/bin/env python3
import os
from pathlib import Path
import sys
import signal

state_path = Path(os.environ["LUMINA_STUB_STATE"])
count_path = Path(os.environ["LUMINA_STUB_STARTS"])
stop_count_path = Path(os.environ["LUMINA_STUB_STOPS"])
state = state_path.read_text().strip()
arguments = sys.argv[1:]
if arguments == ["show", "--property=ActiveState", "--value", "lumina-hub.service"]:
    print(state)
elif arguments == ["stop", "lumina-hub.service"]:
    stop_count = int(stop_count_path.read_text()) + 1
    stop_count_path.write_text(str(stop_count))
    icon_root = Path(os.environ["LUMINA_STUB_ICON_ROOT"])
    snapshot = ",".join(sorted(path.name for path in icon_root.iterdir())) if icon_root.is_dir() else ""
    with Path(os.environ["LUMINA_STUB_STOP_ICON_SNAPSHOTS"]).open("a") as snapshots:
        snapshots.write(snapshot + "\n")
    if stop_count == 2 and os.environ.get("LUMINA_FAIL_SECOND_STOP") == "1":
        state_path.write_text("active\n")
        raise SystemExit(1)
    state_path.write_text("inactive\n")
elif arguments == ["start", "lumina-hub.service"]:
    count = int(count_path.read_text()) + 1
    count_path.write_text(str(count))
    icon_root = Path(os.environ["LUMINA_STUB_ICON_ROOT"])
    snapshot = ",".join(sorted(path.name for path in icon_root.iterdir())) if icon_root.is_dir() else ""
    with Path(os.environ["LUMINA_STUB_START_ICON_SNAPSHOTS"]).open("a") as snapshots:
        snapshots.write(snapshot + "\n")
    if count == 1 and os.environ.get("LUMINA_FAIL_FIRST_START") == "1":
        state_path.write_text("inactive\n")
        raise SystemExit(1)
    state_path.write_text("active\n")
    if count == 1 and os.environ.get("LUMINA_INTERRUPT_FIRST_START") == "1":
        os.kill(os.getppid(), signal.SIGINT)
else:
    print(f"unexpected systemctl arguments: {arguments!r}", file=sys.stderr)
    raise SystemExit(2)
'''


def _database(path: Path, value: str) -> None:
    with sqlite3.connect(path) as connection:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("CREATE TABLE state (value TEXT NOT NULL)")
        connection.execute("INSERT INTO state VALUES (?)", (value,))


def _value(path: Path) -> str:
    with sqlite3.connect(path) as connection:
        row = connection.execute("SELECT value FROM state").fetchone()
    assert row is not None
    return row[0]


def _archive(path: Path, entries: list[tuple[str, bytes | None, bytes]]) -> None:
    with tarfile.open(path, mode="w:gz") as archive:
        for name, kind, content in entries:
            member = tarfile.TarInfo(name)
            if kind == b"symlink":
                member.type = tarfile.SYMTYPE
                member.linkname = "../../outside"
                archive.addfile(member)
            elif kind == b"hardlink":
                member.type = tarfile.LNKTYPE
                member.linkname = "profile_icons/real.png"
                archive.addfile(member)
            elif kind is None:
                member.type = tarfile.DIRTYPE
                archive.addfile(member)
            else:
                member.size = len(content)
                archive.addfile(member, io.BytesIO(content))


def _workflow(
    tmp_path: Path,
    *,
    fail_first_start: bool = False,
    fail_second_stop: bool = False,
    interrupt_first_start: bool = False,
    initial_state: str = "active",
) -> tuple[Path, Path, Path, dict[str, str]]:
    install = tmp_path / "Lumina install"
    backup = install / "backups" / "test"
    scripts = ("restore_hub.sh", "restore_database.py", "restore_profile_icons.py")
    install.mkdir(parents=True)
    backup.mkdir(parents=True)
    for filename in scripts:
        shutil.copy2(SERVER_ROOT / filename, install / filename)

    stub_dir = tmp_path / "stub-bin"
    stub_dir.mkdir()
    systemctl = stub_dir / "systemctl"
    systemctl.write_text(SYSTEMCTL_STUB, encoding="utf-8")
    systemctl.chmod(0o755)
    state = tmp_path / "service-state"
    state.write_text(f"{initial_state}\n", encoding="utf-8")
    starts = tmp_path / "service-starts"
    starts.write_text("0", encoding="utf-8")
    stops = tmp_path / "service-stops"
    stops.write_text("0", encoding="utf-8")
    env = {
        **os.environ,
        "PATH": f"{stub_dir}{os.pathsep}{os.environ.get('PATH', '')}",
        "LUMINA_STUB_STATE": str(state),
        "LUMINA_STUB_STARTS": str(starts),
        "LUMINA_STUB_STOPS": str(stops),
        "LUMINA_STUB_ICON_ROOT": str(install / "profile_icons"),
        "LUMINA_STUB_START_ICON_SNAPSHOTS": str(tmp_path / "start-icon-snapshots"),
        "LUMINA_STUB_STOP_ICON_SNAPSHOTS": str(tmp_path / "stop-icon-snapshots"),
        "TEMP": str(tmp_path),
        "TMP": str(tmp_path),
    }
    if fail_first_start:
        env["LUMINA_FAIL_FIRST_START"] = "1"
    if fail_second_stop:
        env["LUMINA_FAIL_SECOND_STOP"] = "1"
    if interrupt_first_start:
        env["LUMINA_INTERRUPT_FIRST_START"] = "1"
    return install, backup, starts, env


def _run_restore(install: Path, backup: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    assert BASH is not None
    return subprocess.run(
        [BASH, str(install / "restore_hub.sh"), str(backup)],
        input="RESTORE\n",
        capture_output=True,
        text=True,
        timeout=20,
        cwd=install,
        env=env,
        check=False,
    )


def test_restore_workflow_updates_temp_database_and_icon_tree(tmp_path: Path) -> None:
    install, backup, starts, env = _workflow(tmp_path)
    (install / "data").mkdir()
    _database(backup / "hub.db", "restored")
    _database(install / "data" / "hub.db", "current")
    icons = install / "profile_icons"
    icons.mkdir()
    (icons / "old.png").write_bytes(b"old")
    _archive(
        backup / "profile_icons.tar.gz",
        [
            ("profile_icons/", None, b""),
            ("profile_icons/student/", None, b""),
            ("profile_icons/student/new.png", b"file", b"new icon"),
        ],
    )

    result = _run_restore(install, backup, env)

    assert result.returncode == 0, result.stderr
    assert _value(install / "data" / "hub.db") == "restored"
    assert (icons / "student" / "new.png").read_bytes() == b"new icon"
    assert not (icons / "old.png").exists()
    assert starts.read_text() == "1"
    assert (tmp_path / "service-stops").read_text() == "1"
    assert (tmp_path / "service-state").read_text().strip() == "active"
    assert not list(install.glob(".*.restore*"))


@pytest.mark.parametrize(
    ("name", "kind", "content", "message"),
    [
        ("../profile_icons/escape.png", b"file", b"unsafe", "Unsafe archive path"),
        ("/profile_icons/escape.png", b"file", b"unsafe", "Unsafe archive path"),
        ("profile_icons/link.png", b"symlink", b"", "Unsupported archive member type"),
        ("profile_icons/link.png", b"hardlink", b"", "Unsupported archive member type"),
    ],
)
def test_unsafe_archive_is_rejected_before_database_or_icons_change(
    tmp_path: Path,
    name: str,
    kind: bytes,
    content: bytes,
    message: str,
) -> None:
    install, backup, starts, env = _workflow(tmp_path)
    (install / "data").mkdir()
    _database(backup / "hub.db", "restored")
    _database(install / "data" / "hub.db", "current")
    icons = install / "profile_icons"
    icons.mkdir()
    (icons / "keep.png").write_bytes(b"keep")
    _archive(
        backup / "profile_icons.tar.gz",
        [(name, kind, content)],
    )

    result = _run_restore(install, backup, env)

    assert result.returncode != 0
    assert message in result.stderr
    assert _value(install / "data" / "hub.db") == "current"
    assert (icons / "keep.png").read_bytes() == b"keep"
    assert not (install.parent / "profile_icons" / "escape.png").exists()
    assert starts.read_text() == "0"
    assert (tmp_path / "service-stops").read_text() == "0"


def test_symlinked_live_directory_is_rejected_before_service_stop(tmp_path: Path) -> None:
    install, backup, starts, env = _workflow(tmp_path)
    _database(backup / "hub.db", "restored")
    outside = tmp_path / "outside"
    outside.mkdir()
    _database(outside / "hub.db", "current")
    (install / "data").symlink_to(outside, target_is_directory=True)

    result = _run_restore(install, backup, env)

    assert result.returncode != 0
    assert "live directory paths must not be symbolic links" in result.stderr
    assert _value(outside / "hub.db") == "current"
    assert starts.read_text() == "0"
    assert (tmp_path / "service-stops").read_text() == "0"


def test_failed_new_service_start_restores_old_database_before_restart(tmp_path: Path) -> None:
    install, backup, starts, env = _workflow(tmp_path, fail_first_start=True)
    (install / "data").mkdir()
    _database(backup / "hub.db", "restored")
    _database(install / "data" / "hub.db", "current")

    result = _run_restore(install, backup, env)

    assert result.returncode != 0
    assert "Restore failed" in result.stderr
    assert "returned non-zero exit status 1" in result.stderr
    assert _value(install / "data" / "hub.db") == "current"
    assert starts.read_text() == "2"
    assert (tmp_path / "service-stops").read_text() == "1"
    assert (tmp_path / "service-state").read_text().strip() == "active"
    assert not list((install / "data").glob(".*.recovery.db"))


def test_busy_wal_reader_refuses_full_restore_and_restarts_service(tmp_path: Path) -> None:
    install, backup, starts, env = _workflow(tmp_path)
    (install / "data").mkdir()
    _database(backup / "hub.db", "restored")
    live = install / "data" / "hub.db"
    writer = sqlite3.connect(live)
    writer.execute("PRAGMA journal_mode=WAL")
    writer.execute("CREATE TABLE state (value TEXT NOT NULL)")
    writer.execute("INSERT INTO state VALUES ('current')")
    writer.commit()
    reader = sqlite3.connect(live)
    reader.execute("BEGIN")
    assert reader.execute("SELECT value FROM state").fetchone() == ("current",)
    writer.execute("UPDATE state SET value='later'")
    writer.commit()

    try:
        started = time.monotonic()
        result = _run_restore(install, backup, env)
        elapsed = time.monotonic() - started
        assert result.returncode != 0, result.stderr
        assert "checkpoint remained busy" in result.stderr
        assert elapsed < 10
        assert _value(live) == "later"
        assert starts.read_text() == "1"
        assert (tmp_path / "service-stops").read_text() == "1"
        assert (tmp_path / "service-state").read_text().strip() == "active"
    finally:
        reader.close()
        writer.close()


def _write_icon_archive(backup: Path, filename: str, content: bytes) -> None:
    _archive(
        backup / "profile_icons.tar.gz",
        [
            ("profile_icons/", None, b""),
            (f"profile_icons/{filename}", b"file", content),
        ],
    )


def test_icon_only_restore_stops_and_restarts_service_once(tmp_path: Path) -> None:
    install, backup, starts, env = _workflow(tmp_path)
    icons = install / "profile_icons"
    icons.mkdir()
    (icons / "old.png").write_bytes(b"old")
    _write_icon_archive(backup, "new.png", b"new")

    result = _run_restore(install, backup, env)

    assert result.returncode == 0, result.stderr
    assert not (icons / "old.png").exists()
    assert (icons / "new.png").read_bytes() == b"new"
    assert (tmp_path / "service-stops").read_text() == "1"
    assert starts.read_text() == "1"
    assert (tmp_path / "service-state").read_text().strip() == "active"
    assert (tmp_path / "start-icon-snapshots").read_text().splitlines() == ["new.png"]
    assert not list(install.glob(".*.restore*"))


def test_icon_only_start_failure_restores_previous_tree_before_restart(tmp_path: Path) -> None:
    install, backup, starts, env = _workflow(tmp_path, fail_first_start=True)
    icons = install / "profile_icons"
    icons.mkdir()
    (icons / "old.png").write_bytes(b"old")
    _write_icon_archive(backup, "new.png", b"new")

    result = _run_restore(install, backup, env)

    assert result.returncode != 0
    assert "Restore failed" in result.stderr
    assert (icons / "old.png").read_bytes() == b"old"
    assert not (icons / "new.png").exists()
    assert (tmp_path / "service-stops").read_text() == "1"
    assert starts.read_text() == "2"
    assert (tmp_path / "service-state").read_text().strip() == "active"
    assert (tmp_path / "start-icon-snapshots").read_text().splitlines() == [
        "new.png",
        "old.png",
    ]
    assert not list(install.glob(".*.restore*"))


def test_icon_only_restore_preserves_initially_stopped_service(tmp_path: Path) -> None:
    install, backup, starts, env = _workflow(tmp_path, initial_state="inactive")
    icons = install / "profile_icons"
    icons.mkdir()
    (icons / "old.png").write_bytes(b"old")
    _write_icon_archive(backup, "new.png", b"new")

    result = _run_restore(install, backup, env)

    assert result.returncode == 0, result.stderr
    assert (icons / "new.png").read_bytes() == b"new"
    assert (tmp_path / "service-stops").read_text() == "1"
    assert starts.read_text() == "0"
    assert (tmp_path / "service-state").read_text().strip() == "inactive"


def test_interrupt_after_start_rolls_back_both_trees_before_restarting(tmp_path: Path) -> None:
    install, backup, starts, env = _workflow(tmp_path, interrupt_first_start=True)
    data = install / "data"
    data.mkdir()
    live_database = data / "hub.db"
    _database(backup / "hub.db", "restored")
    _database(live_database, "current")
    icons = install / "profile_icons"
    icons.mkdir()
    (icons / "old.png").write_bytes(b"old")
    _write_icon_archive(backup, "new.png", b"new")

    result = _run_restore(install, backup, env)

    assert result.returncode == 130, result.stderr
    assert "Restore interrupted; the hub is in a consistent restored or recovered state." in result.stderr
    assert _value(live_database) == "current"
    assert (icons / "old.png").read_bytes() == b"old"
    assert not (icons / "new.png").exists()
    assert (tmp_path / "service-stops").read_text() == "2"
    assert starts.read_text() == "2"
    assert (tmp_path / "start-icon-snapshots").read_text().splitlines() == [
        "new.png",
        "old.png",
    ]
    assert (tmp_path / "stop-icon-snapshots").read_text().splitlines() == [
        "old.png",
        "new.png",
    ]
    assert (tmp_path / "service-state").read_text().strip() == "active"
    assert not list(data.glob(".*.recovery.db"))
    assert not list(install.glob(".*.restore*"))


def test_unquiesceable_service_retains_icon_and_database_recovery_copies(tmp_path: Path) -> None:
    install, backup, starts, env = _workflow(
        tmp_path,
        fail_second_stop=True,
        interrupt_first_start=True,
    )
    data = install / "data"
    data.mkdir()
    live_database = data / "hub.db"
    _database(backup / "hub.db", "restored")
    _database(live_database, "current")
    icons = install / "profile_icons"
    icons.mkdir()
    (icons / "old.png").write_bytes(b"old")
    _write_icon_archive(backup, "new.png", b"new")

    result = _run_restore(install, backup, env)

    assert result.returncode != 0
    assert "Could not confirm service lumina-hub.service inactive" in result.stderr
    assert "Prior profile icons were retained at" in result.stderr
    assert "Database recovery copy retained at" in result.stderr
    assert _value(live_database) == "restored"
    assert (icons / "new.png").read_bytes() == b"new"
    assert not (icons / "old.png").exists()
    retained_icon_tree = list(install.glob(".profile_icons.restore-*/previous"))
    assert len(retained_icon_tree) == 1
    assert (retained_icon_tree[0] / "old.png").read_bytes() == b"old"
    recovery_copies = list(data.glob(".*.recovery.db"))
    assert len(recovery_copies) == 1
    assert _value(recovery_copies[0]) == "current"
    assert starts.read_text() == "1"
    assert (tmp_path / "service-stops").read_text() == "2"
    assert (tmp_path / "service-state").read_text().strip() == "active"

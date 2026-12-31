"""Boot-time self-repair for a Lumina Hub installation.

Runs before ``lumina-hub.service`` on every boot. It recreates missing data
directories, quarantines a corrupt SQLite database and recovers it via
``sqlite3 .recover`` or the newest valid backup under ``backups/``, and
regenerates missing/invalid TLS material while preserving a healthy CA.
Every repair is appended to ``data/self_repair.log``; a healthy boot writes
nothing so eMMC wear stays low.
"""

from __future__ import annotations

import argparse
import datetime
import os
import shutil
import sqlite3
import ssl
import subprocess
import sys
from pathlib import Path

REQUIRED_DIRS = ("data", "uploads", "zim_pages", "thumbnails", "profile_icons", "backups")
DB_REL = Path("data/hub.db")


def _now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%d_%H%M%S")


def _integrity_ok(path: Path) -> bool:
    try:
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        try:
            rows = connection.execute("PRAGMA integrity_check").fetchall()
            return len(rows) == 1 and rows[0][0] == "ok"
        finally:
            connection.close()
    except sqlite3.Error:
        return False


def _has_schema(path: Path) -> bool:
    try:
        connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=5)
        try:
            row = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='users'"
            ).fetchone()
            return row is not None
        finally:
            connection.close()
    except sqlite3.Error:
        return False


def _copy_metadata(source: Path, target: Path) -> None:
    """Keep the live database ownership and permissions on the replacement."""
    try:
        stat = source.stat()
    except OSError:
        return
    try:
        os.chmod(target, stat.st_mode & 0o777)
        if hasattr(os, "chown"):
            os.chown(target, stat.st_uid, stat.st_gid)
    except OSError:
        pass


def _try_sqlite_recover(source: Path, destination: Path) -> bool:
    """Rebuild from a corrupt database with sqlite3 .recover when available."""
    binary = shutil.which("sqlite3")
    if not binary:
        return False
    try:
        dump = subprocess.run(
            [binary, str(source), ".recover"],
            capture_output=True,
            timeout=120,
            check=True,
        ).stdout
        if not dump.strip():
            return False
        subprocess.run(
            [binary, str(destination)],
            input=dump,
            capture_output=True,
            timeout=120,
            check=True,
        )
    except (OSError, subprocess.SubprocessError):
        destination.unlink(missing_ok=True)
        return False
    return _integrity_ok(destination) and _has_schema(destination)


def _quarantine_database(db: Path, stamp: str) -> Path:
    quarantined = db.with_name(f"{db.name}.corrupt.{stamp}")
    os.replace(db, quarantined)
    for suffix in ("-wal", "-shm"):
        sidecar = db.with_name(db.name + suffix)
        if sidecar.exists():
            try:
                os.replace(sidecar, db.with_name(f"{db.name}.corrupt.{stamp}{suffix}"))
            except OSError:
                pass
    return quarantined


def _latest_valid_backup(root: Path) -> Path | None:
    candidates = sorted(
        (path for path in (root / "backups").glob("*/hub.db") if path.is_file()),
        key=lambda path: path.stat().st_mtime,
        reverse=True,
    )
    for candidate in candidates:
        if _integrity_ok(candidate) and _has_schema(candidate):
            return candidate
    return None


def _repair_database(root: Path, notes: list[str]) -> None:
    db = root / DB_REL
    if not db.exists():
        return
    if _integrity_ok(db) and _has_schema(db):
        return
    stamp = _now()
    quarantined = _quarantine_database(db, stamp)
    notes.append(f"quarantined corrupt database as {quarantined.name}")

    temporary = db.with_name(f".{db.name}.recovered.{os.getpid()}")
    try:
        if _try_sqlite_recover(quarantined, temporary):
            _copy_metadata(quarantined, temporary)
            os.replace(temporary, db)
            notes.append("recovered database with sqlite3 .recover")
            return
    finally:
        temporary.unlink(missing_ok=True)

    backup = _latest_valid_backup(root)
    if backup is not None:
        temporary = db.with_name(f".{db.name}.restore.{os.getpid()}")
        try:
            shutil.copy2(backup, temporary)
            _copy_metadata(quarantined, temporary)
            os.replace(temporary, db)
            notes.append(f"restored database from backup {backup.parent.name}")
            return
        except OSError:
            temporary.unlink(missing_ok=True)

    notes.append("no valid backup found; hub will initialize a fresh database")


def _leaf_cert_valid(cert: Path, key: Path) -> bool:
    if not cert.is_file() or not key.is_file():
        return False
    try:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(certfile=str(cert), keyfile=str(key))
        return True
    except (OSError, ssl.SSLError):
        return False


def _ca_valid(cert: Path, key: Path) -> bool:
    if not cert.is_file() or not key.is_file() or key.stat().st_size == 0:
        return False
    try:
        return "-----BEGIN CERTIFICATE-----" in cert.read_text(encoding="ascii", errors="ignore")
    except OSError:
        return False


def _repair_tls(root: Path, notes: list[str]) -> None:
    tls = root / "data" / "tls"
    ca_cert, ca_key = tls / "hub-ca.crt", tls / "hub-ca.key"
    leaf_cert, leaf_key = tls / "hub.crt", tls / "hub.key"
    if _leaf_cert_valid(leaf_cert, leaf_key) and _ca_valid(ca_cert, ca_key):
        return
    script = root / "scripts" / "make_hub_cert.py"
    if not script.is_file():
        notes.append("TLS material invalid and make_hub_cert.py is missing")
        return
    stamp = _now()
    for path in (leaf_cert, leaf_key) if _ca_valid(ca_cert, ca_key) else (ca_cert, ca_key, leaf_cert, leaf_key):
        if path.exists():
            try:
                os.replace(path, path.with_name(f"{path.name}.corrupt.{stamp}"))
            except OSError:
                pass
    python = root / "venv" / "bin" / "python"
    interpreter = str(python) if python.is_file() else sys.executable
    try:
        result = subprocess.run(
            [interpreter, str(script)],
            cwd=root,
            capture_output=True,
            timeout=120,
        )
    except (OSError, subprocess.SubprocessError) as error:
        notes.append(f"TLS regeneration failed: {error}")
        return
    if result.returncode == 0 and _leaf_cert_valid(leaf_cert, leaf_key):
        notes.append("regenerated missing or invalid TLS material")
    else:
        notes.append("TLS regeneration failed; check scripts/make_hub_cert.py")


def repair_hub(root: Path) -> list[str]:
    """Run all self-repair checks; return the list of repairs performed."""
    root = root.resolve()
    notes: list[str] = []
    for name in REQUIRED_DIRS:
        path = root / name
        if not path.exists():
            try:
                path.mkdir(parents=True, exist_ok=True)
                notes.append(f"created missing directory {name}/")
            except OSError as error:
                notes.append(f"could not create {name}/: {error}")
    for required in ("app", "static", "main.py"):
        if not (root / required).exists():
            notes.append(f"missing critical path {required} (cannot self-repair code)")
    try:
        _repair_database(root, notes)
    except Exception as error:  # keep boot path alive even on unexpected DB issues
        notes.append(f"database repair error: {error}")
    try:
        _repair_tls(root, notes)
    except Exception as error:
        notes.append(f"TLS repair error: {error}")
    return notes


def _append_log(root: Path, notes: list[str]) -> None:
    if not notes:
        return
    try:
        path = root / "data" / "self_repair.log"
        path.parent.mkdir(parents=True, exist_ok=True)
        stamp = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
        with path.open("a", encoding="utf-8") as handle:
            handle.write(f"{stamp} " + "; ".join(notes) + "\n")
    except OSError:
        pass


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.cwd())
    args = parser.parse_args()
    notes = repair_hub(args.root)
    if notes:
        for note in notes:
            print(f"[self-repair] {note}")  # noqa: T201
        root = args.root.resolve()
        _append_log(root, notes)
        try:
            from app import hub_events

            hub_events.record_hub_event(
                "Hub self-repair: " + "; ".join(notes),
                category="self_repair",
                severity="warning",
                resource_name="self-repair",
            )
        except Exception:
            pass
    else:
        print("[self-repair] Hub health check passed; no repairs needed.")  # noqa: T201
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

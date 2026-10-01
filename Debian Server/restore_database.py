"""Restore hub state with bounded database and profile icon operations."""

from __future__ import annotations

import argparse
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import closing, nullcontext
from pathlib import Path

from restore_profile_icons import (
    IconRestoreError,
    IconRestoreRollbackError,
    staged_profile_icon_restore,
    validate_profile_icon_restore,
)


class RestoreError(RuntimeError):
    """A restore could not complete without risking live hub state."""


class RestoreQuiescenceError(RestoreError):
    """The service could not be confirmed inactive for a safe rollback."""


class SQLiteDatabase:
    """Bounded integrity, checkpoint, and online-backup operations."""

    operation_timeout_seconds = 120
    busy_timeout_ms = 5000

    def validate(self, path: Path) -> None:
        if not path.is_file():
            raise RestoreError(f"SQLite database does not exist: {path}")

        uri = f"{path.resolve().as_uri()}?mode=ro"
        deadline = time.monotonic() + 30
        try:
            with closing(sqlite3.connect(uri, uri=True, timeout=5)) as connection:
                connection.set_progress_handler(
                    lambda: 1 if time.monotonic() >= deadline else 0,
                    1000,
                )
                result = connection.execute("PRAGMA integrity_check").fetchone()
        except sqlite3.Error as error:
            raise RestoreError(f"Could not verify SQLite database {path}: {error}") from error
        if result != ("ok",):
            raise RestoreError(f"SQLite integrity check failed for {path}: {result!r}")

    def checkpoint(self, path: Path) -> None:
        if not path.exists():
            return
        try:
            with closing(sqlite3.connect(path, timeout=self.busy_timeout_ms / 1000)) as connection:
                connection.execute(f"PRAGMA busy_timeout={self.busy_timeout_ms}")
                result = connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        except sqlite3.Error as error:
            raise RestoreError(f"Could not checkpoint live SQLite database {path}: {error}") from error

        if result is None or result[0] != 0:
            raise RestoreError(f"SQLite checkpoint remained busy for {path}: {result!r}")

    def backup(self, source: Path, destination: Path) -> None:
        """Copy a consistent SQLite snapshot without replacing the database inode."""
        deadline = time.monotonic() + self.operation_timeout_seconds
        try:
            with closing(sqlite3.connect(
                f"{source.resolve().as_uri()}?mode=ro",
                uri=True,
                timeout=self.busy_timeout_ms / 1000,
            )) as source_connection:
                with closing(sqlite3.connect(
                    destination,
                    timeout=self.busy_timeout_ms / 1000,
                )) as destination_connection:
                    source_connection.execute(f"PRAGMA busy_timeout={self.busy_timeout_ms}")
                    destination_connection.execute(f"PRAGMA busy_timeout={self.busy_timeout_ms}")

                    def check_progress(status: int, _remaining: int, _total: int) -> None:
                        if time.monotonic() >= deadline:
                            raise RestoreError(
                                f"SQLite backup from {source} to {destination} exceeded its time limit."
                            )
                        if status not in (sqlite3.SQLITE_OK, sqlite3.SQLITE_DONE,
                                          sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                            raise RestoreError(
                                f"SQLite backup from {source} to {destination} failed with status {status}."
                            )

                    source_connection.backup(
                        destination_connection,
                        pages=128,
                        progress=check_progress,
                        sleep=0.05,
                    )
        except RestoreError:
            raise
        except sqlite3.Error as error:
            raise RestoreError(
                f"Could not copy SQLite database from {source} to {destination}: {error}"
            ) from error


class SystemctlService:
    """Bounded systemctl operations for the production CLI."""

    @staticmethod
    def stop(unit: str) -> None:
        _systemctl_action("stop", unit)

    @staticmethod
    def state(unit: str) -> str:
        return _systemctl_state(unit)

    @staticmethod
    def start(unit: str) -> None:
        _systemctl_action("start", unit)


def _temporary_sibling(target: Path, label: str) -> Path:
    handle, name = tempfile.mkstemp(
        prefix=f".{target.name}.",
        suffix=f".{label}",
        dir=target.parent,
    )
    os.close(handle)
    return Path(name)


def _systemctl_action(action: str, unit: str) -> None:
    subprocess.run(
        ["systemctl", action, unit],
        check=True,
        capture_output=True,
        text=True,
        timeout=30,
    )


def _systemctl_state(unit: str) -> str:
    result = subprocess.run(
        ["systemctl", "show", "--property=ActiveState", "--value", unit],
        check=True,
        capture_output=True,
        text=True,
        timeout=10,
    )
    state = result.stdout.strip()
    if state not in {"active", "inactive"}:
        raise RestoreError(f"Service {unit} is in unsafe state {state!r}.")
    return state


def _ensure_service_inactive(service: SystemctlService, unit: str) -> None:
    try:
        if service.state(unit) == "inactive":
            return
    except BaseException:
        pass

    stop_error: BaseException | None = None
    try:
        service.stop(unit)
    except BaseException as error:
        stop_error = error

    try:
        state = service.state(unit)
    except BaseException as error:
        raise RestoreError(f"Could not confirm service {unit} is inactive: {error}") from error
    if state != "inactive":
        detail = f"Service {unit} remained {state!r} after a stop attempt."
        if stop_error is not None:
            detail += f" Stop command failed: {stop_error}."
        raise RestoreError(detail) from stop_error


def restore_database(
    backup_database: Path | None,
    live_database: Path | None,
    service_unit: str,
    *,
    profile_icons_archive: Path | None = None,
    hub_root: Path | None = None,
) -> None:
    """Restore database and/or icons while the managed service is quiescent."""
    if (backup_database is None) != (live_database is None):
        raise RestoreError("Backup and live database paths must be provided together.")
    if (profile_icons_archive is None) != (hub_root is None):
        raise RestoreError("The profile icon archive and hub root must be provided together.")
    if backup_database is None and profile_icons_archive is None:
        raise RestoreError("At least one database or profile icon restore is required.")

    database = SQLiteDatabase()
    if backup_database is not None and live_database is not None:
        backup_database = Path(backup_database)
        live_database = Path(live_database)
        if (
            backup_database.is_symlink()
            or live_database.is_symlink()
            or live_database.parent.is_symlink()
        ):
            raise RestoreError(
                "Backup, live database, and live directory paths must not be symbolic links."
            )
        database.validate(backup_database)
        if not live_database.parent.is_dir():
            raise RestoreError(f"Database directory does not exist: {live_database.parent}")

    if profile_icons_archive is not None and hub_root is not None:
        profile_icons_archive = Path(profile_icons_archive)
        hub_root = Path(hub_root)
        try:
            validate_profile_icon_restore(profile_icons_archive, hub_root)
        except IconRestoreError as error:
            raise RestoreError(str(error)) from error

    service = SystemctlService()
    original_state = service.state(service_unit)
    if original_state not in {"active", "inactive"}:
        raise RestoreError(f"Service {service_unit} is in unsafe state {original_state!r}.")

    live_existed = live_database.exists() if live_database is not None else False
    staged_database: Path | None = None
    recovery_database: Path | None = None
    restore_started = False
    preserve_recovery = False
    recovery_ready = False
    transaction_committed = False
    try:
        icon_restore = (
            staged_profile_icon_restore(profile_icons_archive, hub_root)
            if profile_icons_archive is not None and hub_root is not None
            else nullcontext(None)
        )
        with icon_restore as icon_transaction:
            try:
                service.stop(service_unit)
                if service.state(service_unit) != "inactive":
                    raise RestoreError(
                        f"Service {service_unit} did not stop; live data was left unchanged."
                    )

                if backup_database is not None and live_database is not None:
                    if live_existed:
                        database.checkpoint(live_database)
                        recovery_database = _temporary_sibling(live_database, "recovery.db")
                        database.backup(live_database, recovery_database)
                        database.validate(recovery_database)
                        recovery_ready = True

                    staged_database = _temporary_sibling(live_database, "restore.db")
                    database.backup(backup_database, staged_database)
                    database.validate(staged_database)

                    restore_started = True
                    database.backup(staged_database, live_database)
                    database.checkpoint(live_database)
                    database.validate(live_database)

                if icon_transaction is not None:
                    if service.state(service_unit) != "inactive":
                        raise RestoreError(
                            f"Service {service_unit} became active before profile icons were replaced."
                        )
                    icon_transaction.install()

                if service.state(service_unit) != "inactive":
                    raise RestoreError(
                        f"Service {service_unit} became active during the restore transaction."
                    )

                if original_state == "active":
                    service.start(service_unit)
                    if service.state(service_unit) != "active":
                        raise RestoreError(
                            f"Service {service_unit} did not become active after restore."
                        )
                transaction_committed = True
            except BaseException as operation_error:
                try:
                    _ensure_service_inactive(service, service_unit)
                except BaseException as quiescence_error:
                    retained_icons = (
                        icon_transaction.retain()
                        if icon_transaction is not None
                        else None
                    )
                    preserve_recovery = recovery_ready
                    message = (
                        f"Could not confirm service {service_unit} inactive after "
                        f"{operation_error}: {quiescence_error}."
                    )
                    if retained_icons is not None:
                        message += f" Prior profile icons were retained at {retained_icons}."
                    if recovery_ready and recovery_database is not None:
                        message += f" Database recovery copy retained at {recovery_database}."
                    elif restore_started:
                        message += " No valid pre-restore database copy is available."
                    raise RestoreQuiescenceError(message) from operation_error
                raise
    except BaseException as error:
        if transaction_committed:
            if not isinstance(error, Exception):
                raise
            raise RestoreError(f"Restore committed but cleanup failed: {error}") from error

        icon_rollback_failed = isinstance(error, IconRestoreRollbackError)
        quiescence_failed = isinstance(error, RestoreQuiescenceError)
        recovery_error: BaseException | None = error if quiescence_failed else None
        if quiescence_failed:
            preserve_recovery = recovery_ready
        elif restore_started or icon_rollback_failed:
            try:
                _ensure_service_inactive(service, service_unit)
                if restore_started:
                    if recovery_database is None or live_database is None:
                        raise RestoreError(
                            "No prior database snapshot exists; the service was left stopped."
                        )
                    database.checkpoint(live_database)
                    database.backup(recovery_database, live_database)
                    database.checkpoint(live_database)
                    database.validate(live_database)
            except BaseException as failure:
                recovery_error = failure
                preserve_recovery = restore_started and recovery_ready

        if (
            original_state == "inactive"
            and not restore_started
            and not icon_rollback_failed
            and not quiescence_failed
            and recovery_error is None
        ):
            try:
                if service.state(service_unit) != "inactive":
                    service.stop(service_unit)
                    if service.state(service_unit) != "inactive":
                        raise RestoreError(
                            f"Service {service_unit} could not be returned to inactive state."
                        )
            except BaseException as failure:
                recovery_error = failure

        service_error: BaseException | None = None
        if original_state == "active":
            if recovery_error is not None or icon_rollback_failed:
                service_error = RestoreError(
                    f"Service {service_unit} was not restarted because safe rollback could not be confirmed."
                )
            else:
                try:
                    if service.state(service_unit) != "active":
                        service.start(service_unit)
                    if service.state(service_unit) != "active":
                        raise RestoreError(f"Service {service_unit} did not restart during recovery.")
                except BaseException as service_recovery_error:
                    service_error = service_recovery_error

        details = [f"Restore failed: {error}"]
        if recovery_error and not quiescence_failed:
            details.append(f"Restore recovery failed: {recovery_error}")
        if preserve_recovery and recovery_database is not None and not quiescence_failed:
            details.append(f"The recovery copy was retained at {recovery_database}.")
        if service_error:
            details.append(f"Service recovery failed: {service_error}")
        if not isinstance(error, Exception) and recovery_error is None and service_error is None:
            raise
        raise RestoreError(" ".join(details)) from error
    finally:
        if staged_database is not None:
            staged_database.unlink(missing_ok=True)
        if recovery_database is not None and not preserve_recovery:
            recovery_database.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("backup_database", type=Path, nargs="?")
    parser.add_argument("live_database", type=Path, nargs="?")
    parser.add_argument("legacy_service_unit", nargs="?")
    parser.add_argument("--service-unit")
    parser.add_argument("--profile-icons-archive", type=Path)
    parser.add_argument("--hub-root", type=Path)
    args = parser.parse_args(argv)
    if (args.backup_database is None) != (args.live_database is None):
        parser.error("backup_database and live_database must be provided together")
    if args.service_unit and args.legacy_service_unit:
        parser.error("provide service unit either positionally or with --service-unit")
    service_unit = args.service_unit or args.legacy_service_unit
    if not service_unit:
        parser.error("service unit is required")
    if (args.profile_icons_archive is None) != (args.hub_root is None):
        parser.error("--profile-icons-archive and --hub-root must be provided together")
    if args.backup_database is None and args.profile_icons_archive is None:
        parser.error("at least one database or profile icon restore is required")

    try:
        restore_database(
            args.backup_database,
            args.live_database,
            service_unit,
            profile_icons_archive=args.profile_icons_archive,
            hub_root=args.hub_root,
        )
    except KeyboardInterrupt:
        sys.stderr.write(
            "[ERROR] Restore interrupted; the hub is in a consistent restored or recovered state.\n"
        )
        return 130
    except (RestoreError, OSError, subprocess.SubprocessError) as error:
        sys.stderr.write(f"[ERROR] {error}\n")
        return 1
    if args.backup_database is not None:
        sys.stdout.write(f"[INFO] Database restored from {args.backup_database}\n")
    if args.profile_icons_archive is not None:
        sys.stdout.write(f"[INFO] Profile icons restored from {args.profile_icons_archive}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

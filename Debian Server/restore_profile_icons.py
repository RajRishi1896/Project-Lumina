"""Safely replace profile_icons from a restricted gzip tar archive."""

from __future__ import annotations

import argparse
import os
import shutil
import sqlite3
import sys
import tarfile
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path, PurePosixPath


class RestoreError(RuntimeError):
    """A restore could not complete without risking live hub state."""


class RestoreQuiescenceError(RestoreError):
    """The service could not be confirmed inactive for a safe rollback."""


class SQLiteDatabase:
    """Bounded integrity, checkpoint, and online-backup operations."""

    operation_timeout_seconds = 120
    busy_timeout_ms = 5000

    def validate(self, path: Path) -> None:
        """Verify that path is a readable SQLite database passing PRAGMA integrity_check."""
        if not path.is_file():
            raise RestoreError(f"SQLite database does not exist: {path}")
        uri = f"{path.resolve().as_uri()}?mode=ro"
        deadline = time.monotonic() + 30
        try:
            with closing(sqlite3.connect(uri, uri=True, timeout=5)) as connection:
                # Returning non-zero from the progress callback aborts a hung check after deadline.
                connection.set_progress_handler(
                    lambda: 1 if time.monotonic() >= deadline else 0, 1000
                )
                result = connection.execute("PRAGMA integrity_check").fetchone()
        except sqlite3.Error as error:
            raise RestoreError(f"Could not verify SQLite database {path}: {error}") from error
        if result != ("ok",):
            raise RestoreError(f"SQLite integrity check failed for {path}: {result!r}")

    def checkpoint(self, path: Path) -> None:
        """Run a truncating WAL checkpoint on an existing SQLite database."""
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
                f"{source.resolve().as_uri()}?mode=ro", uri=True, timeout=self.busy_timeout_ms / 1000
            )) as src_conn, closing(sqlite3.connect(
                destination, timeout=self.busy_timeout_ms / 1000
            )) as dst_conn:
                src_conn.execute(f"PRAGMA busy_timeout={self.busy_timeout_ms}")
                dst_conn.execute(f"PRAGMA busy_timeout={self.busy_timeout_ms}")

                def check_progress(status: int, _remaining: int, _total: int) -> None:
                    if time.monotonic() >= deadline:
                        raise RestoreError(
                            f"SQLite backup from {source} to {destination} exceeded its time limit."
                        )
                    if status not in (
                        sqlite3.SQLITE_OK, sqlite3.SQLITE_DONE, sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED
                    ):
                        raise RestoreError(
                            f"SQLite backup from {source} to {destination} failed with status {status}."
                        )

                src_conn.backup(dst_conn, pages=128, progress=check_progress, sleep=0.05)
        except RestoreError:
            raise
        except sqlite3.Error as error:
            raise RestoreError(
                f"Could not copy SQLite database from {source} to {destination}: {error}"
            ) from error


class IconRestoreError(RuntimeError):
    """The archive or destination is outside the safe restore boundary."""


class IconRestoreRollbackError(IconRestoreError):
    """The new icon tree could not be replaced by its retained predecessor."""


@dataclass(frozen=True)
class StagedProfileIconRestore:
    install: Callable[[], None]
    retain: Callable[[], Path | None]


MAX_MEMBERS = 10_000
MAX_UNPACKED_BYTES = 512 * 1024 * 1024
CHUNK_SIZE = 64 * 1024


def _member_parts(member: tarfile.TarInfo) -> tuple[str, ...]:
    name = member.name
    if not name or "\\" in name or "\x00" in name or name.startswith("/"):
        raise IconRestoreError(f"Unsafe archive path: {name!r}")

    raw_parts = name.split("/")
    if raw_parts[-1] == "":
        raw_parts.pop()
    if not raw_parts or any(part in {"", ".", ".."} for part in raw_parts):
        raise IconRestoreError(f"Unsafe archive path: {name!r}")
    path = PurePosixPath(*raw_parts)
    if path.is_absolute() or path.parts[0] != "profile_icons":
        raise IconRestoreError(f"Archive path is outside profile_icons/: {name!r}")
    if not member.isdir() and not member.isfile():
        raise IconRestoreError(f"Unsupported archive member type: {name!r}")
    if getattr(member, "sparse", None):
        raise IconRestoreError(f"Sparse files are not allowed in the archive: {name!r}")
    if path.parts == ("profile_icons",) and not member.isdir():
        raise IconRestoreError("The profile_icons archive root must be a directory.")
    if member.size < 0:
        raise IconRestoreError(f"Invalid archive member size: {name!r}")
    return path.parts


def _validated_members(archive: tarfile.TarFile) -> list[tuple[tarfile.TarInfo, tuple[str, ...]]]:
    total_bytes = 0
    seen: dict[tuple[str, ...], bool] = {}
    validated: list[tuple[tarfile.TarInfo, tuple[str, ...]]] = []
    for member in archive:
        if len(validated) >= MAX_MEMBERS:
            raise IconRestoreError(f"Archive has more than {MAX_MEMBERS} entries.")
        parts = _member_parts(member)
        if parts in seen:
            raise IconRestoreError(f"Duplicate archive path: {member.name!r}")
        for depth in range(1, len(parts)):
            ancestor = parts[:depth]
            if ancestor in seen and not seen[ancestor]:
                raise IconRestoreError(f"Archive file is used as a parent directory: {member.name!r}")
        if member.isfile():
            total_bytes += member.size
            if total_bytes > MAX_UNPACKED_BYTES:
                raise IconRestoreError("Archive contents exceed the unpacked size limit.")
        seen[parts] = member.isdir()
        validated.append((member, parts))
    return validated


def _extract_members(
    archive: tarfile.TarFile,
    members: list[tuple[tarfile.TarInfo, tuple[str, ...]]],
    destination: Path,
) -> None:
    destination.mkdir()
    for member, parts in members:
        target = destination.joinpath(*parts[1:])
        if member.isdir():
            target.mkdir(parents=True, exist_ok=True)
            continue

        target.parent.mkdir(parents=True, exist_ok=True)
        source = archive.extractfile(member)
        if source is None:
            raise IconRestoreError(f"Could not read archive member: {member.name!r}")
        written = 0
        with source, target.open("xb") as output:
            while chunk := source.read(CHUNK_SIZE):
                written += len(chunk)
                if written > member.size:
                    raise IconRestoreError(f"Archive member exceeds its declared size: {member.name!r}")
                output.write(chunk)
        if written != member.size:
            raise IconRestoreError(f"Archive member was truncated: {member.name!r}")


def validate_profile_icon_archive(archive_path: Path) -> None:
    """Validate archive metadata and decompression before any restore mutation."""
    archive_path = Path(archive_path)
    if archive_path.is_symlink() or not archive_path.is_file():
        raise IconRestoreError(f"Icon archive is not a regular file: {archive_path}")
    try:
        with tarfile.open(archive_path, mode="r:gz") as archive:
            _validated_members(archive)
    except (tarfile.TarError, OSError) as error:
        raise IconRestoreError(f"Could not validate profile icon archive: {error}") from error


def validate_profile_icon_restore(archive_path: Path, hub_root: Path) -> None:
    """Validate the archive and live destination before restore mutations."""
    archive_path = Path(archive_path)
    hub_root = Path(hub_root)
    validate_profile_icon_archive(archive_path)
    if hub_root.is_symlink() or not hub_root.is_dir():
        raise IconRestoreError(f"Hub root is not a regular directory: {hub_root}")
    target = hub_root / "profile_icons"
    if target.is_symlink() or (target.exists() and not target.is_dir()):
        raise IconRestoreError("Existing profile_icons must be a real directory.")


def _make_tree_readable(root: Path) -> None:
    """Apply the historical 755 permissions before the tree becomes live."""
    for path in root.rglob("*"):
        path.chmod(0o755)
    root.chmod(0o755)


@contextmanager
def staged_profile_icon_restore(
    archive_path: Path,
    hub_root: Path,
) -> Iterator[StagedProfileIconRestore]:
    """Stage icons, then expose a rollback-capable replacement operation.

    The caller controls when the replacement happens. The previous tree stays
    available until the surrounding restore transaction commits by exiting
    this context without an exception.
    """
    archive_path = Path(archive_path)
    hub_root = Path(hub_root)
    validate_profile_icon_restore(archive_path, hub_root)

    target = hub_root / "profile_icons"
    workspace: Path | None = None
    previous = False
    installed = False
    preserve_live_tree = False
    try:
        try:
            with tarfile.open(archive_path, mode="r:gz") as archive:
                members = _validated_members(archive)
                workspace = Path(
                    tempfile.mkdtemp(prefix=".profile_icons.restore-", dir=hub_root)
                )
                staged = workspace / "profile_icons"
                _extract_members(archive, members, staged)
                _make_tree_readable(staged)
        except (tarfile.TarError, OSError) as error:
            raise IconRestoreError(f"Could not stage profile icons: {error}") from error

        old = workspace / "previous"

        def install() -> None:
            nonlocal previous, installed
            if installed:
                raise IconRestoreError("Profile icon replacement was already installed.")
            if target.is_symlink() or (target.exists() and not target.is_dir()):
                raise IconRestoreError("Existing profile_icons changed during restore.")
            if target.exists():
                os.replace(target, old)
                previous = True
            try:
                os.replace(staged, target)
            except OSError as error:
                raise IconRestoreError(f"Could not install profile icons: {error}") from error
            installed = True

        def retain() -> Path | None:
            nonlocal previous, preserve_live_tree
            preserve_live_tree = True
            if old.exists():
                previous = True
                return old
            return None

        transaction = StagedProfileIconRestore(install=install, retain=retain)

        try:
            yield transaction
        except BaseException:
            if preserve_live_tree:
                raise
            prior_tree_moved = previous or old.exists()
            replacement_moved = installed or not staged.exists()
            if prior_tree_moved:
                previous = True
            if prior_tree_moved or replacement_moved:
                try:
                    if replacement_moved and (target.is_symlink() or target.exists()):
                        if target.is_symlink() or target.is_file():
                            target.unlink()
                        else:
                            shutil.rmtree(target)
                    if prior_tree_moved:
                        if not old.exists():
                            raise OSError("The previous profile icon tree is missing.")
                        os.replace(old, target)
                        previous = False
                    installed = False
                except BaseException as rollback_error:
                    raise IconRestoreRollbackError(
                        "Could not roll back the profile icon replacement; "
                        f"the previous tree was retained at {old}."
                    ) from rollback_error
            raise
        else:
            if previous:
                shutil.rmtree(old, ignore_errors=True)
                previous = old.exists()
    finally:
        if workspace is not None and workspace.exists():
            if previous:
                # Preserve the prior tree if commit cleanup could not remove it.
                pass
            else:
                shutil.rmtree(workspace, ignore_errors=True)


def restore_profile_icons(archive_path: Path, hub_root: Path) -> None:
    """Stage and rollback-protect a standalone profile icon replacement."""
    with staged_profile_icon_restore(archive_path, hub_root) as transaction:
        transaction.install()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("hub_root", type=Path, nargs="?")
    parser.add_argument("--validate-only", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.validate_only:
            validate_profile_icon_archive(args.archive)
        elif args.hub_root is None:
            parser.error("hub_root is required unless --validate-only is set")
        else:
            restore_profile_icons(args.archive, args.hub_root)
    except IconRestoreError as error:
        sys.stderr.write(f"[ERROR] {error}\n")
        return 1
    message = "validated" if args.validate_only else "restored"
    sys.stdout.write(f"[INFO] Profile icons {message} from {args.archive}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

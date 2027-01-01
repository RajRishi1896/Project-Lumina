"""Pytest fixtures for isolated Lumina Hub API tests."""

import atexit
from contextlib import closing
import json
import logging
import os
from pathlib import Path
import sqlite3
import shutil
import sys
import tempfile
import threading

import pytest

pytest_plugins = ("tests.live_hub",)


_SERVER_ROOT = Path(__file__).resolve().parents[1]
_ORIGINAL_CWD = Path.cwd()
_test_workspace = tempfile.TemporaryDirectory(prefix="lumina-asgi-")
_tmp = Path(_test_workspace.name).resolve()

# Database and StaticFiles modules use cwd-relative paths at import time.
# Import the source app from this server while keeping all created state in TEMP.
if str(_SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(_SERVER_ROOT))
os.chdir(_tmp)
shutil.copytree(_SERVER_ROOT / "static", _tmp / "static")

_db_path = str(_tmp / "test.db")
_upload_dir = str(_tmp / "uploads")
_thumb_dir = str(_tmp / "thumbnails")
_profile_dir = str(_tmp / "profile_icons")
_data_dir = str(_tmp / "data")
_admin_log = str(_tmp / "data" / "admin_actions.log")
for directory in (_data_dir, _upload_dir, _thumb_dir, _profile_dir):
    os.makedirs(directory, exist_ok=True)

# app.database creates its initial relative directories above in the isolated
# cwd. Override paths before router modules copy these values at import time.
import app.database

app.database.DB_PATH = _db_path
app.database.UPLOAD_DIR = _upload_dir
app.database.THUMBNAILS_DIR = _thumb_dir
app.database.PROFILE_ICONS_DIR = _profile_dir

# Keep audit output isolated as well; the test API can inspect this JSONL file.
import app.audit as audit_module

audit_module._DB_PATH = _db_path
audit_module.AUDIT_LOG_PATH = _admin_log
_orig_write = audit_module._write_audit_line


def _write_test_audit_line(event):
    """Append structured audit events to the disposable test workspace."""
    with open(_admin_log, "a", encoding="utf-8") as log_file:
        log_file.write(json.dumps(event, ensure_ascii=False) + "\n")


app.audit._write_audit_line = _write_test_audit_line

from httpx import ASGITransport, AsyncClient
from app.api import app as api_app
os.chdir(_ORIGINAL_CWD)

_db_template_path = str(_tmp / "test-template.db")


def _clear_directory(path: Path) -> None:
    """Remove per-test files under one known temporary data directory."""
    for child in path.iterdir():
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink()


def _cleanup_test_workspace() -> None:
    """Close cwd-bound resources before removing the disposable workspace."""
    try:
        import app.async_db as async_db

        executor = async_db._DB_EXECUTOR
        workers = tuple(thread for thread in executor._threads if thread.is_alive())
        if workers:
            # Every existing worker must participate; new workers have no handle.
            executor._max_workers = len(workers)
            barrier = threading.Barrier(len(workers))

            def _close_worker_connection():
                try:
                    barrier.wait(timeout=10)
                except threading.BrokenBarrierError:
                    pass
                connection = getattr(async_db._local, "conn", None)
                if connection is not None:
                    connection.close()
                    del async_db._local.conn

            futures = [executor.submit(_close_worker_connection) for _ in workers]
            for future in futures:
                future.result(timeout=15)
        executor.shutdown(wait=True, cancel_futures=True)
    except (ImportError, RuntimeError):
        pass
    for handler in tuple(logging.getLogger().handlers):
        filename = getattr(handler, "baseFilename", None)
        if filename is None:
            continue
        try:
            if os.path.commonpath((str(_tmp), filename)) == str(_tmp):
                logging.getLogger().removeHandler(handler)
                handler.close()
        except (OSError, ValueError):
            continue
    audit_module._write_audit_line = _orig_write
    try:
        os.chdir(_ORIGINAL_CWD)
    finally:
        _test_workspace.cleanup()


atexit.register(_cleanup_test_workspace)


@pytest.fixture(scope="session", autouse=True)
def _dispose_test_workspace():
    """Remove the import-time workspace after the complete test session."""
    yield
    _cleanup_test_workspace()
    atexit.unregister(_cleanup_test_workspace)


@pytest.fixture(scope="session")
def database_template():
    """Create the real schema and admin credentials once for fast test resets."""
    from app.dependencies import hash_password

    original_path = app.database.DB_PATH
    app.database.DB_PATH = _db_template_path
    try:
        app.database.init_db()
        with closing(sqlite3.connect(_db_template_path)) as connection:
            connection.execute(
                "UPDATE users SET role = ? WHERE username = ?", ("admin", "admin")
            )
            connection.execute(
                "UPDATE users SET hashed_password = ? WHERE username = ?",
                (hash_password("lumina2026"), "admin"),
            )
            connection.commit()
    finally:
        app.database.DB_PATH = original_path
    return _db_template_path


@pytest.fixture(autouse=True)
async def setup_db(database_template):
    """Restore an independent DB snapshot and clear per-process caches."""
    from app.session_store import _session_cache
    from app.routers.resource_catalog import invalidate_catalog_cache
    import zim_handler

    os.chdir(_tmp)
    try:
        for directory in (_upload_dir, _thumb_dir, _profile_dir):
            _clear_directory(Path(directory))
        with open(_admin_log, "w", encoding="utf-8") as log_file:
            log_file.truncate(0)
        _session_cache.clear()
        invalidate_catalog_cache()

        # Keep the target file identity stable for async_db's persistent worker
        # connections. SQLite backup replaces its contents without leaving those
        # connections attached to an unlinked, stale database inode.
        source = sqlite3.connect(database_template, timeout=5.0)
        target = sqlite3.connect(_db_path, timeout=5.0)
        try:
            source.backup(target)
        finally:
            source.close()
            target.close()
        yield
    finally:
        zim_handler._archive_cache.clear()
        zim_handler._article_count_cache.clear()
        zim_handler._article_count_ts.clear()
        zim_handler._fts_available = None
        os.chdir(_ORIGINAL_CWD)


@pytest.fixture
async def client(setup_db):
    """Provide an unauthenticated ASGI test client."""
    transport = ASGITransport(app=api_app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac


@pytest.fixture
async def admin_client(setup_db):
    """Provide a test client authenticated as the default admin."""
    transport = ASGITransport(app=api_app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        resp = await ac.post(
            "/token", data={"username": "admin", "password": "lumina2026"}
        )
        assert resp.status_code == 200, f"Login failed: {resp.status_code}"
        yield ac

"""Lumina EduMesh Hub: FastAPI application entry point.
All route handlers are in app/routers/.
"""
import os
import socket
import sys
import time
import logging
import asyncio
from contextlib import asynccontextmanager
from logging.handlers import RotatingFileHandler
from pathlib import Path
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from app.async_db import db_fetch, db_run

# Logging: rotating file + stdout console. Rotates at 5 MB with 3 backups.
os.makedirs("data", exist_ok=True)
_log_formatter = logging.Formatter('%(asctime)s [%(levelname)s] %(name)s: %(message)s')
_file_handler = RotatingFileHandler('data/hub.log', maxBytes=5*1024*1024, backupCount=3)
_console_handler = logging.StreamHandler(sys.stdout)
_file_handler.setFormatter(_log_formatter)
_console_handler.setFormatter(_log_formatter)
logging.getLogger().setLevel(logging.INFO)
logging.getLogger().addHandler(_file_handler)
logging.getLogger().addHandler(_console_handler)
logging.getLogger("lumina.middleware").setLevel(logging.INFO)

_startup_time = time.time()


UPLINK_MODE_FILE = "data/uplink_mode"


def _wifi_uplink_selected() -> bool:
    """Whether the operator chose a base WiFi network instead of the hotspot."""
    try:
        return Path(UPLINK_MODE_FILE).read_text(encoding="utf-8").strip() == "wifi"
    except OSError:
        return False


def _restore_hotspot() -> None:
    """Re-enable the LuminaHub hotspot AP on startup (Linux only).

    ``restore_ssh.sh`` tears the AP down and disables its autoconnect so
    the laptop can join a normal WiFi network; starting the hub service
    brings the hotspot back so students can reconnect. When setup_uplink.sh
    selected a base WiFi uplink, the single WiFi radio is reserved for that
    client connection instead. Runs as root via the systemd unit, so
    ``nmcli`` works without sudo. Never raises.
    """
    if sys.platform != "linux" or _wifi_uplink_selected():
        return
    import subprocess

    commands = (
        ["nmcli", "connection", "modify", "LuminaHub", "autoconnect", "yes"],
        ["nmcli", "connection", "up", "LuminaHub"],
    )
    for cmd in commands:
        try:
            subprocess.run(cmd, capture_output=True, timeout=10)
        except Exception:
            logging.getLogger("lumina.api").warning(
                "hotspot re-enable failed: %s", " ".join(cmd)
            )


@asynccontextmanager
async def lifespan(application: FastAPI):
    """Startup/shutdown lifecycle for background services.

    On startup: run DB init and start background maintenance tasks.
    On shutdown: cancel background tasks.
    """
    # --- STARTUP ---
    await asyncio.to_thread(_restore_hotspot)

    from app.database import init_db

    await asyncio.to_thread(init_db)

    from app.discovery_beacon import DiscoveryBeacon
    discovery_beacon = DiscoveryBeacon()
    await discovery_beacon.start()

    # Remote access is opt-in and persisted: a hub that was enabled before a
    # power cut republishes its new Quick Tunnel URL on the next boot.
    from app.remote import devices as remote_devices
    from app.remote import heartbeat as remote_heartbeat
    from app.remote import network as remote_network
    from app.remote import rendezvous as remote_rendezvous
    from app.remote import state as remote_state
    from app.remote import tunnel as remote_tunnel
    from app.remote import upnp as remote_upnp

    remote_state.load(refresh=True)
    remote_devices.reset_cache()
    # Bind the heartbeat wake event to this lifespan's loop; a module-level
    # Event would stay bound to the first loop across in-process restarts.
    remote_heartbeat.wake_event = asyncio.Event()

    async def _prepare_remote():
        """Restore a previously enabled tunnel; a disabled hub exposes nothing."""
        async with remote_tunnel.lifecycle_lock:
            wan_allowed = remote_upnp.direct_wan_allowed()
            if not wan_allowed:
                # Clear WAN fields written by an older build so status and the
                # rendezvous record cannot advertise a plaintext route.
                remote_state.save(wan_url=None, wan_usable=False)
            if not remote_state.load()["enabled"]:
                auto_enable = os.environ.get("LUMINA_REMOTE_AUTO_ENABLE", "").strip().lower()
                if (auto_enable not in ("1", "true", "yes", "on")
                        or not remote_rendezvous.configured()):
                    return
                remote_state.save(enabled=True)
                remote_heartbeat.wake_event.set()
            if not await asyncio.to_thread(remote_network.network_online):
                logging.getLogger("lumina.remote").info(
                    "Network unavailable; remote access will start when connectivity returns"
                )
                return
            if wan_allowed:
                mapping = await asyncio.to_thread(remote_upnp.map_port)
                if mapping:
                    remote_state.save(
                        wan_url=f"https://{mapping['external_ip']}:{mapping['external_port']}",
                        wan_usable=True,
                    )
            try:
                await remote_tunnel.tunnel.start()
                await remote_rendezvous.publish()
            except Exception:
                logging.getLogger("lumina.remote").exception(
                    "Remote tunnel restore failed; remote access needs attention"
                )

    remote_task = asyncio.create_task(_prepare_remote())

    heartbeat_task = asyncio.create_task(
        remote_heartbeat.run(
            remote_state,
            remote_tunnel.tunnel,
            remote_rendezvous,
            lock=remote_tunnel.lifecycle_lock,
            wake=remote_heartbeat.wake_event,
            network_probe=remote_network.network_online,
        )
    )

    from app.routers.system_stats import detect_wifi_caps
    await detect_wifi_caps()

    # Auto-reindex ZIM archives missing from zim_articles (e.g. manual SQL re-link)
    # Runs as a background task with a startup delay so the server is ready first.
    async def _auto_reindex_zim():
        """Rebuild zim_articles rows for archives that have none (e.g. after a manual SQL re-link)."""
        await asyncio.sleep(8)
        logging.info("Auto-reindex: started")
        try:
            rows = await db_fetch(
                "SELECT id, zim_path, title FROM zim_archives "
                "WHERE NOT EXISTS (SELECT 1 FROM zim_articles WHERE archive_id=zim_archives.id)"
            )
            if not rows:
                logging.info("Auto-reindex: no archives need reindexing")
                return
            from app.routers.resource_zim import _reindex_zim_articles
            logging.info(f"Auto-reindex: {len(rows)} archive(s) with no articles")
            for aid, path, title in rows:
                if not path or not os.path.isfile(path):
                    logging.warning(f"Auto-reindex: skipping {aid}; ZIM file not at {path}")
                    continue
                logging.info(f"Auto-reindex: indexing {aid} ({title})...")
                try:
                    r = await asyncio.to_thread(_reindex_zim_articles, path, aid, title or "")
                    logging.info(f"Auto-reindex: {aid} done ({r['article_count']} articles)")
                except Exception as e:
                    logging.error(f"Auto-reindex: {aid} failed: {e}")
            logging.info("Auto-reindex: complete")
        except Exception as e:
            logging.error(f"Auto-reindex scan failed: {e}")
    reindex_task = asyncio.create_task(_auto_reindex_zim())

    async def prune_sessions():
        """Hourly sweep: delete stale sessions, used refresh tokens, and expired persistent keys."""
        while True:
            await asyncio.sleep(3600)
            try:
                def _prune_sessions(conn):
                    """Delete stale session/token rows in a single transaction."""
                    conn.execute("DELETE FROM sessions WHERE last_accessed IS NOT NULL AND last_accessed < datetime('now', '-7 days')")
                    conn.execute("DELETE FROM sessions WHERE last_accessed IS NULL AND created_at < datetime('now', '-7 days')")
                    conn.execute("DELETE FROM refresh_tokens WHERE expires_at < datetime('now') OR used = 1")
                    conn.execute("DELETE FROM persistent_keys WHERE expires_at < datetime('now')")
                    conn.commit()
                await db_run(_prune_sessions)
                from app.dependencies import _session_cache
                _session_cache.clear()
            except Exception:
                logging.exception("Session pruning failed")
    prune_task = asyncio.create_task(prune_sessions())

    # Daily log retention pruning
    from app.audit import _prune_logs_now
    async def prune_admin_logs():
        """Daily admin log pruning respecting the configured retention window."""
        while True:
            await asyncio.sleep(86400)
            try:
                await asyncio.to_thread(_prune_logs_now)
            except Exception:
                logging.exception("Admin log pruning failed")
    log_prune_task = asyncio.create_task(prune_admin_logs())

    from app.maintenance import purge_recycled_resources
    async def purge_recycled():
        """Hourly purge of resources sitting in the recycle bin for over 30 days."""
        while True:
            await asyncio.sleep(3600)
            try:
                await purge_recycled_resources()
            except Exception:
                logging.exception("Recycle bin purge failed")
    recycle_task = asyncio.create_task(purge_recycled())

    from app import video_compression
    video_task = video_compression.start_worker()

    yield  # application runs here

    # --- SHUTDOWN ---
    for task in (reindex_task, prune_task, log_prune_task, recycle_task,
                 remote_task, heartbeat_task, video_task):
        task.cancel()
    await asyncio.gather(
        reindex_task, prune_task, log_prune_task, recycle_task, remote_task,
        heartbeat_task, video_task, return_exceptions=True,
    )
    await video_compression.stop_worker()
    await discovery_beacon.stop()
    try:
        await remote_tunnel.tunnel.stop()
        await asyncio.to_thread(remote_upnp.remove_port)
    except Exception:
        logging.getLogger("lumina.remote").exception("Remote shutdown cleanup failed")


app = FastAPI(
    title="Lumina EduMesh Hub",
    description="Offline-first educational mesh network hub. Manages students, teachers, resources, study analytics, and content distribution for the EduMesh Android client.",
    version="1.0.0",
    contact={"name": "EduMesh Team", "url": "https://github.com/anomalyco/opencode"},
    license_info={"name": "MIT", "identifier": "MIT"},
    openapi_tags=[
        {"name": "Auth", "description": "Authentication and session management for students, teachers, and admins."},
        {"name": "Flashcards", "description": "Deck management, student submissions, and teacher review."},
        {"name": "Student", "description": "Student sync, analytics, profile management, and icon upload."},
        {"name": "Scholars", "description": "Scholar listing, password reset, and account management."},
        {"name": "Teacher Students", "description": "Teacher-facing student listing, analytics, and teacher profile management."},
        {"name": "Academics", "description": "Subject and grade management."},
        {"name": "Resources", "description": "Resource CRUD, upload, catalog, and ZIM import."},
        {"name": "Media", "description": "Media streaming with HTTP Range support and thumbnail generation."},
        {"name": "Administration", "description": "Default admin toggles, admin/teacher/student CRUD."},
        {"name": "Passwords", "description": "Password change, force-change, and admin password reset."},
        {"name": "Admin Logs", "description": "Audit logs, admin settings, and log download."},
        {"name": "System Stats", "description": "Hub statistics, health endpoint, and time sync."},
        {"name": "System", "description": "Health checks, captive portal, static file serving, and user identity."},
    ],
    lifespan=lifespan,
)

# CORS
# Both schemes are listed: the hub answers plaintext until a certificate
# exists (development) and HTTPS once setup_hub.sh has provisioned one.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        f"{scheme}://{ip}:8000"
        for scheme in ("http", "https")
        for iface in socket.getaddrinfo(socket.gethostname(), None)
        for ip in [iface[4][0]] if not iface[4][0].startswith('fe80')
    ] + [
        f"{scheme}://{host}:8000"
        for scheme in ("http", "https")
        for host in ("localhost", "127.0.0.1")
    ],
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    allow_headers=[
        "Authorization", "Content-Type", "Accept", "Accept-Encoding",
        "X-Lumina-School-Token",
    ],
)

# GZip compression for API responses and text content.
# Skips range requests (video/PDF streaming) and binary content.
# Minimum 500 bytes to avoid overhead on tiny responses.
from starlette.middleware.gzip import GZipMiddleware as _GZip
from starlette.types import ASGIApp, Receive, Scope, Send

class _SmartGZip:
    """GZip that skips Range requests (video/PDF streaming)."""
    def __init__(self, app: ASGIApp, minimum_size: int = 500) -> None:
        self._gzip = _GZip(app, minimum_size=minimum_size)
        self._plain = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # Skip compression for Range requests (video/PDF byte-range streaming)
        has_range = any(
            k == b"range" for k, _ in scope.get("headers", [])
        )
        if scope["type"] == "http" and has_range:
            await self._plain(scope, receive, send)
        else:
            await self._gzip(scope, receive, send)

app.add_middleware(_SmartGZip, minimum_size=500)

# Request ID, structured logging, rate limiting, and the request body cap
from app.middleware import (
    BodySizeLimitMiddleware,
    RateLimitMiddleware,
    RequestIDMiddleware,
    RequestLoggingMiddleware,
)

app.add_middleware(RequestLoggingMiddleware)
app.add_middleware(RequestIDMiddleware)

# Remote guard: unauthenticated tunnel traffic must not reach a router, a
# static file, or the file tree.
from app.remote.guard import RemoteAccessMiddleware

app.add_middleware(RemoteAccessMiddleware)

# Added last so they run before the guard: an unauthenticated flood is cut by
# the body cap and the per-IP limit without spending an HMAC and a device
# lookup on every request.
app.add_middleware(RateLimitMiddleware, default_limit=200, default_window=60)
app.add_middleware(BodySizeLimitMiddleware)

# Security headers
@app.middleware("http")
async def add_security_headers(request, call_next):
    """Attach security-related HTTP headers to every response.

    Adds HSTS, X-Content-Type-Options, X-Frame-Options, Referrer-Policy,
    Permissions-Policy, and Cache-Control headers to harden client-side
    security. HSTS pins the hub's HTTPS identity for a year; a browser only
    honours it on a secure response, so it costs nothing before the hub has a
    certificate.
    """
    response = await call_next(request)
    response.headers["Strict-Transport-Security"] = "max-age=31536000"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = "geolocation=(), camera=(), microphone=()"
    path = request.url.path
    if path.startswith("/static/") or path.startswith("/files/"):
        if response.status_code >= 400:
            response.headers["Cache-Control"] = "no-store"
        else:
            response.headers["Cache-Control"] = "public, max-age=300"
    elif "cache-control" not in response.headers:
        # Only set the default Cache-Control when the route did not set one:
        # zim_handler serves /zim/asset and /zim/thumbnail with
        # "public, max-age=86400" so 250 students do not refetch every
        # article asset on each view.
        response.headers["Cache-Control"] = "no-cache, private"
    return response

# Import routers
from app.routers.auth import router as auth_router
from app.routers.student import router as student_router
from app.routers.scholars import router as scholars_router
from app.routers.teacher_students import router as teacher_students_router
from app.routers.academics import router as academics_router
from app.routers.resources import router as resources_router
from app.routers.resource_catalog import router as resource_catalog_router
from app.routers.resource_zim import router as resource_zim_router
from app.routers.media import router as media_router
from app.routers.administration import router as administration_router
from app.routers.passwords import router as passwords_router
from app.routers.admin_logs import router as admin_logs_router
from app.routers.system_stats import router as system_stats_router
from app.routers.wifi_uplink import router as wifi_uplink_router
from app.routers.system import router as system_router
from app.routers.teacher_courses import router as teacher_courses_router
from app.routers.teacher_course_resources import router as teacher_course_resources_router
from app.routers.teacher_quizzes import router as teacher_quizzes_router
from app.routers.teacher_topics import router as teacher_topics_router
from app.routers.teacher_similar import router as teacher_similar_router
from app.routers.teacher_flashcards import router as teacher_flashcards_router
from app.routers.flashcard_submissions import router as flashcard_submissions_router
from app.routers.teacher_quiz_resources import router as teacher_quiz_resources_router
from app.routers.resource_topics import router as resource_topics_router
from app.routers.student_courses import router as student_courses_router
from app.routers.remote import router as remote_router
from app.routers.signaling import router as signaling_router
from zim_handler import router as zim_router

app.include_router(auth_router)
app.include_router(student_router)
app.include_router(scholars_router)
app.include_router(teacher_students_router)
app.include_router(academics_router)
app.include_router(resources_router)
app.include_router(resource_catalog_router)
app.include_router(resource_zim_router)
app.include_router(media_router)
app.include_router(administration_router)
app.include_router(passwords_router)
app.include_router(admin_logs_router)
app.include_router(system_stats_router)
app.include_router(wifi_uplink_router)
app.include_router(system_router)
app.include_router(teacher_courses_router)
app.include_router(teacher_course_resources_router)
app.include_router(teacher_quizzes_router)
app.include_router(teacher_topics_router)
app.include_router(teacher_similar_router)
app.include_router(teacher_flashcards_router)
app.include_router(flashcard_submissions_router)
app.include_router(student_courses_router)
app.include_router(teacher_quiz_resources_router)
app.include_router(resource_topics_router)
app.include_router(remote_router)
app.include_router(signaling_router)
app.include_router(zim_router, prefix="/zim")

# Static file mounts (must be after routes)
if not os.path.isdir("static"):
    # StaticFiles would crash with "Directory 'static' does not exist" at
    # import; make the failure name the fix instead. Boot paths without
    # static/ are covered by an import-failure test.
    raise RuntimeError(
        "static/ not found in the working directory. Start the hub from its "
        "install directory (the folder holding main.py and static/), as the "
        "setup_hub.sh systemd unit does."
    )
app.mount("/static", StaticFiles(directory="static", html=True), name="static")


from fastapi.responses import PlainTextResponse  # noqa: E402
from starlette.datastructures import Headers  # noqa: E402
from starlette.staticfiles import NotModifiedResponse  # noqa: E402
from app.quiz_payloads import is_private_resource_file_path  # noqa: E402
from app.file_transfer import MmapFileResponse  # noqa: E402


class SecureUploadFiles(StaticFiles):
    """StaticFiles mount that withholds quiz and recycled resource files.

    Quiz definitions embed answer keys and recycled resources cannot be
    redownloaded. Direct ``/files`` requests for either private row type get
    a 404. Other uploads remain public.
    """

    async def get_response(self, path: str, scope):
        """Answer 404 for private resource paths; defer the rest unchanged."""
        # StaticFiles passes a decoded, normalized upload-relative path.
        if await is_private_resource_file_path(path):
            return PlainTextResponse("Not Found", status_code=404)
        return await super().get_response(path, scope)

    def file_response(self, full_path, stat_result, scope, status_code=200):
        """Serve large uploads from the page cache instead of executor reads."""
        response = MmapFileResponse(full_path, stat_result=stat_result, status_code=status_code)
        request_headers = Headers(scope=scope)
        if self.is_not_modified(response.headers, request_headers):
            return NotModifiedResponse(response.headers)
        return response


app.mount("/files", SecureUploadFiles(directory="uploads"), name="files")

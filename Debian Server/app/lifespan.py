"""Application startup/shutdown lifecycle and background services."""
import asyncio
import logging
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI

from app.async_db import db_fetch, db_run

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
                from app.session_store import _session_cache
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

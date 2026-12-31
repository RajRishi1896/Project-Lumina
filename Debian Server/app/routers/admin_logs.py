"""Admin audit log and settings routes."""
import os
import json
import asyncio
from datetime import datetime, timezone
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, Response, Query
import app.audit as audit_module
from app.audit import audit, Action
from app.async_db import db_exec, db_fetch, db_fetch_one
from app.models import AuditLogResponse, SettingsResponse, StatusResponse
from app.dependencies import verify_admin
from app import video_compression

router = APIRouter()
ALLOWED_RETENTION_POLICIES = ("24h", "7d", "30d", "3m", "6m", "never", "none")


@router.get("/admin/log", response_model=AuditLogResponse,
            summary="View admin audit log",
            description="Returns the most recent admin action log entries. Supports filtering by action, user, severity, success, date range, and request ID. Admin-only.",
            tags=["Admin"],
            responses={401: {"description": "Unauthorized"}, 403: {"description": "Forbidden"}})
async def admin_log(  # noqa: PLR0913
    limit: int = Query(default=50, ge=1, le=500),
    action: Optional[str] = Query(default=None),
    user: Optional[str] = Query(default=None),
    severity: Optional[str] = Query(default=None),
    success: Optional[str] = Query(default=None),
    search: Optional[str] = Query(default=None),
    rid: Optional[str] = Query(default=None),
    since: Optional[str] = Query(default=None),
    until: Optional[str] = Query(default=None),
    admin_user: str = Depends(verify_admin),
):
    """Read the admin audit log with optional filters.

    Args:
        limit: Maximum number of log entries to return.
        action: Filter by action type (e.g., "LOGIN", "CREATE_ACCOUNT").
        user: Filter by username (substring match).
        severity: Filter by severity ("info", "notice", "warning", "error", "critical").
        success: Filter by success field ("true" or "false").
        search: Full-text search across summary, action, user, and error fields.
        rid: Filter by request ID.
        since: ISO 8601 timestamp; only include events after this time.
        until: ISO 8601 timestamp; only include events before this time.

    Returns:
        Dict with a log list of structured event objects.
    """
    try:
        def _read_log():
            """Read the log file from newest to oldest, applying all filters."""
            try:
                with open(audit_module.AUDIT_LOG_PATH, "r") as f:
                    lines = f.readlines()
                result = []
                for line in reversed(lines):
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        event = json.loads(line)
                    except Exception:
                        continue

                    # Apply filters
                    if action and event.get("action", "") != action:
                        continue
                    if user and user.lower() not in event.get("user", "").lower():
                        continue
                    if severity and event.get("severity", "") != severity:
                        continue
                    if success is not None:
                        evt_success = event.get("success")
                        want = success.lower() == "true"
                        # Events without a success field match no filter side:
                        # an admin asking for failures must not also see
                        # ambiguous/legacy events lacking the field.
                        if evt_success != want:
                            continue
                    if rid and event.get("request_id", "") != rid and event.get("ctx", {}).get("request_id", "") != rid:
                        continue
                    if search:
                        search_lower = search.lower()
                        haystack = " ".join(str(v) for v in [
                            event.get("summary", ""),
                            event.get("action", ""),
                            event.get("user", ""),
                            event.get("error", ""),
                            event.get("resource_name", ""),
                        ]).lower()
                        if search_lower not in haystack:
                            continue
                    if since:
                        try:
                            evt_ts = event.get("ts", "")
                            if evt_ts and evt_ts < since:
                                continue
                        except Exception:
                            pass
                    if until:
                        try:
                            evt_ts = event.get("ts", "")
                            if evt_ts and evt_ts > until:
                                continue
                        except Exception:
                            pass

                    result.append(event)
                    if len(result) >= limit:
                        break

                return result
            except FileNotFoundError:
                return []

        log_lines = await asyncio.to_thread(_read_log)
        return {"log": log_lines}
    except FileNotFoundError:
        return {"log": []}


@router.get("/api/admin/settings", response_model=SettingsResponse,
            summary="Get admin settings",
            description="Returns current admin settings (log retention policy and automatic video compression). Admin-only.",
            tags=["Admin"],
            responses={401: {"description": "Unauthorized"}, 403: {"description": "Forbidden"}})
async def get_admin_settings(admin_user: str = Depends(verify_admin)):
    """Get current admin settings.

    Returns:
        Dict with log_retention policy value and video_compression flag.
    """
    rows = await db_fetch(
        "SELECT key, value FROM settings WHERE key IN "
        "('log_retention', 'video_compression', 'log_min_severity', "
        "'log_disabled_categories')"
    )
    values = {row[0]: row[1] for row in rows}
    min_severity = (values.get("log_min_severity") or "info").strip().lower()
    if min_severity not in audit_module.ALLOWED_LOG_SEVERITIES:
        min_severity = "info"
    disabled = [
        item.strip()
        for item in (values.get("log_disabled_categories") or "").split(",")
        if item.strip() in audit_module.LOG_CATEGORIES
    ]
    return {
        "log_retention": values.get("log_retention") or "30d",
        "video_compression": str(values.get("video_compression", "0")).strip().lower()
        in ("1", "true", "on", "yes"),
        "log_min_severity": min_severity,
        "log_disabled_categories": sorted(set(disabled)),
    }


@router.post("/api/admin/settings", response_model=StatusResponse,
             summary="Update admin settings",
             description="Updates the log retention policy and/or automatic video compression. Admin-only. Valid policies: 24h, 7d, 30d, 3m, 6m, never, none. Both fields are optional, but at least one must be supplied.",
             tags=["Admin"],
             responses={400: {"description": "Invalid setting value or no settings supplied"}, 401: {"description": "Unauthorized"}, 403: {"description": "Forbidden"}})
async def set_admin_settings(data: dict, admin_user: str = Depends(verify_admin)):
    """Update the log retention policy and/or video compression setting.

    Args:
        data: Dict containing a retention ``policy`` and/or boolean
            ``video_compression`` field.

    Returns:
        Status dict indicating success.
    Raises:
        HTTPException 400: If a value is not recognized or nothing is supplied.
    """
    has_policy = "policy" in data
    has_video = "video_compression" in data
    has_severity = "log_min_severity" in data
    has_categories = "log_disabled_categories" in data
    if has_policy and data.get("policy") not in ALLOWED_RETENTION_POLICIES:
        raise HTTPException(status_code=400, detail="Invalid log retention policy.")  # i18n: user-facing error message
    if has_video and not isinstance(data.get("video_compression"), bool):
        raise HTTPException(status_code=400, detail="video_compression must be true or false.")  # i18n: user-facing error message
    if has_severity and data.get("log_min_severity") not in audit_module.ALLOWED_LOG_SEVERITIES:
        raise HTTPException(status_code=400, detail="Invalid logging severity.")  # i18n: user-facing error message
    disabled_categories: list[str] = []
    if has_categories:
        raw_categories = data.get("log_disabled_categories")
        if not isinstance(raw_categories, list) or any(
            not isinstance(item, str) or item not in audit_module.LOG_CATEGORIES
            for item in raw_categories
        ):
            raise HTTPException(status_code=400, detail="Invalid logging categories.")  # i18n: user-facing error message
        disabled_categories = sorted(set(raw_categories))
    if not any((has_policy, has_video, has_severity, has_categories)):
        raise HTTPException(status_code=400, detail="No settings to update.")  # i18n: user-facing error message
    if has_policy:
        await db_exec(
            "INSERT OR REPLACE INTO settings (key, value) VALUES ('log_retention', ?)",
            (data.get("policy"),),
        )
        await audit(
            action=Action.CHANGE_SETTINGS, username=admin_user, resource_type="settings",
            resource_name="log_retention", context={"policy": data.get("policy")},
        )
    if has_video:
        await video_compression.set_enabled(bool(data.get("video_compression")))
        await audit(
            action=Action.CHANGE_SETTINGS, username=admin_user, resource_type="settings",
            resource_name="video_compression",
            context={"video_compression": bool(data.get("video_compression"))},
        )
    if has_severity:
        await db_exec(
            "INSERT OR REPLACE INTO settings (key, value) VALUES ('log_min_severity', ?)",
            (data.get("log_min_severity"),),
        )
        await audit(
            action=Action.CHANGE_SETTINGS, username=admin_user, resource_type="settings",
            resource_name="log_min_severity",
            context={"log_min_severity": data.get("log_min_severity")},
        )
    if has_categories:
        await db_exec(
            "INSERT OR REPLACE INTO settings (key, value) VALUES ('log_disabled_categories', ?)",
            (",".join(disabled_categories),),
        )
        await audit(
            action=Action.CHANGE_SETTINGS, username=admin_user, resource_type="settings",
            resource_name="log_disabled_categories",
            context={"log_disabled_categories": disabled_categories},
        )
    if has_severity or has_categories:
        audit_module.invalidate_audit_cache()
    return {"status": "success"}


@router.post("/api/admin/videos/compress-existing",
             summary="Queue existing videos for compression",
             description="Queues every stored library and course video that has not been compressed yet for background 720p H.264/AAC compression. Admin-only.",
             tags=["Admin"],
             responses={401: {"description": "Unauthorized"}, 403: {"description": "Forbidden"}})
async def compress_existing_videos(admin_user: str = Depends(verify_admin)):
    """Queue all uncompressed stored videos for background compression."""
    result = await video_compression.enqueue_existing()
    await audit(
        action=Action.CHANGE_SETTINGS, username=admin_user,
        resource_type="video_compression", resource_name="compress_existing",
        context=result,
    )
    return {"status": "success", **result}


@router.get("/api/admin/logs/download",
            summary="Download admin audit logs",
            description="Downloads admin action logs as a plain-text file, optionally filtered by duration. Admin-only.",
            tags=["Admin"],
            responses={401: {"description": "Unauthorized"}, 403: {"description": "Forbidden"}})
async def download_admin_logs(duration: str = "all", admin_user: str = Depends(verify_admin)):
    """Download admin audit log entries as a text file.

    Args:
        duration: Filter duration ("24h", "7d", "30d", "3m", "6m", or "all").

    Returns:
        Plain-text Response with log content and Content-Disposition header.
    """
    if not await asyncio.to_thread(os.path.exists, audit_module.AUDIT_LOG_PATH):
        return Response(content="No logs found.", media_type="text/plain")  # i18n: user-facing message (download)

    ALLOWED_DURATIONS = {"24h", "7d", "30d", "3m", "6m", "all"}
    if duration not in ALLOWED_DURATIONS:
        duration = "all"

    cutoff = None
    now = datetime.now(timezone.utc).timestamp()
    from app.audit import _RETENTION_DELTAS
    delta = _RETENTION_DELTAS.get(duration)
    if delta is not None:
        cutoff = now - delta

    def _filter_log_file():
        """Read and filter admin audit log by duration cutoff. Runs in worker thread."""
        try:
            result = []
            with open(audit_module.AUDIT_LOG_PATH, "r") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    if cutoff is None:
                        result.append(line)
                    else:
                        try:
                            event = json.loads(line)
                            ts = event.get("ts", "")
                            log_time = datetime.fromisoformat(ts.replace("Z", "+00:00"))
                            if log_time.timestamp() >= cutoff:
                                result.append(line)
                        except Exception:
                            result.append(line)
            return "\n".join(result)
        except FileNotFoundError:
            return ""

    content = await asyncio.to_thread(_filter_log_file)
    if not content:
        return Response(content="No logs found.", media_type="text/plain")  # i18n: user-facing message (download)
    return Response(
        content=content,
        media_type="text/plain",
        headers={"Content-Disposition": f"attachment; filename=admin_logs_{duration}.txt"}
    )



"""Admin-configurable audit log filters: categories, severity, cached prefs.

Kept separate from ``app.audit`` so the audit writer stays inside the server
file-size limit. Categories use action strings so this module does not import
``app.audit`` (avoiding a circular import).
"""
import sqlite3
import time

LOG_CATEGORIES = {
    "auth": {
        "login", "logout", "login_failed", "token_refresh", "force_logout",
    },
    "accounts": {
        "create_account", "delete_account", "reset_password",
        "change_password", "force_password_change",
    },
    "content": {
        "create_course", "update_course", "delete_course", "publish_course",
        "unpublish_course", "enroll_course", "unenroll_course",
        "upload_resource", "update_resource", "delete_resource",
        "deprecate_resource", "create_quiz", "update_quiz", "delete_quiz",
        "create_topic", "update_topic", "delete_topic", "upload_zim",
        "delete_zim", "upload_course_resource", "import_zip", "link_similar",
        "unlink_similar", "upload_rejected",
    },
    "academics": {
        "create_grade", "update_grade", "delete_grade", "create_subject",
        "update_subject", "delete_subject",
    },
    "security": {
        "change_settings", "permission_denied", "rate_limited",
        "validation_error",
    },
    "system": {
        "server_start", "server_reboot", "wifi_band_change",
        "wifi_uplink_change", "database_backup", "database_restore",
    },
    "events": {"hub_event"},
}
LOG_CATEGORY_KEYS = tuple(LOG_CATEGORIES)
ACTION_CATEGORY = {
    action: category
    for category, actions in LOG_CATEGORIES.items()
    for action in actions
}
ALLOWED_LOG_SEVERITIES = ("info", "notice", "warning", "error")
SEVERITY_RANK = {
    "info": 0, "notice": 1, "warning": 2, "error": 3, "critical": 3,
}
_CACHE = None
_CACHE_TS = 0.0


def get_logging_prefs_cached(db_path: str, ttl: float) -> dict:
    """Return cached admin logging filters (min severity, disabled categories)."""
    global _CACHE, _CACHE_TS
    now = time.time()
    if _CACHE is not None and (now - _CACHE_TS) < ttl:
        return _CACHE
    min_severity = "info"
    disabled: set[str] = set()
    try:
        conn = sqlite3.connect(db_path, timeout=5.0)
        try:
            cur = conn.cursor()
            cur.execute(
                "SELECT key, value FROM settings WHERE key IN "
                "('log_min_severity', 'log_disabled_categories')"
            )
            values = {row[0]: row[1] for row in cur.fetchall()}
            candidate = (values.get("log_min_severity") or "info").strip().lower()
            if candidate in ALLOWED_LOG_SEVERITIES:
                min_severity = candidate
            raw_disabled = values.get("log_disabled_categories") or ""
            disabled = {
                item.strip() for item in raw_disabled.split(",")
                if item.strip() in LOG_CATEGORIES
            }
        finally:
            conn.close()
    except Exception:
        pass
    _CACHE = {"min_severity": min_severity, "disabled": frozenset(disabled)}
    _CACHE_TS = now
    return _CACHE


def should_log_event(event: dict, prefs: dict) -> bool:
    """Whether the event passes the admin category and severity filters."""
    severity = event.get("severity", "info")
    if SEVERITY_RANK.get(severity, 0) < SEVERITY_RANK.get(prefs["min_severity"], 0):
        return False
    category = ACTION_CATEGORY.get(event.get("action", ""))
    return not (category and category in prefs["disabled"])


def invalidate_cache() -> None:
    """Drop cached logging filters after an admin settings change."""
    global _CACHE, _CACHE_TS
    _CACHE = None
    _CACHE_TS = 0.0

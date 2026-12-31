"""Durable hub system events for admin notifications and audit logs.

Writes a structured ``hub_event`` entry to ``data/admin_actions.log`` (shown
in the admin Audit Log and notification toasts) and mirrors the summary to
``data/hub.log`` via the ``lumina.events`` logger. Shell scripts can call
``python -m app.hub_events --category ... --severity ... --summary ...``.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

from app import audit

_LEVELS = {
    audit.Severity.ERROR: logging.ERROR,
    audit.Severity.CRITICAL: logging.ERROR,
    audit.Severity.WARNING: logging.WARNING,
}


def _console_device() -> str:
    """Pick the laptop's active text console, or a safe fallback."""
    override = os.environ.get("LUMINA_CONSOLE_DEVICE", "").strip()
    if override:
        return override
    active = ""
    try:
        active = Path("/sys/class/tty/tty0/active").read_text(encoding="ascii").strip()
    except OSError:
        pass
    candidates = []
    if active:
        candidates.append(f"/dev/{active}")
    candidates.extend(("/dev/tty1", "/dev/console"))
    for candidate in candidates:
        if os.path.exists(candidate):
            return candidate
    return "/dev/tty1"


def format_console_line(event: dict) -> str:
    """Format one event as a short line for the laptop console."""
    severity = str(event.get("severity", "info")).upper()
    summary = re.sub(r"[\x00-\x1f\x7f]", " ", str(event.get("summary", "Hub event")))
    summary = summary.strip()[:240]
    category = str(event.get("resource_type", "hub"))
    return f"\r\n[LUMINA HUB {severity}] {summary} ({category})\r\n"


def _write_console_event(event: dict) -> bool:
    """Mirror a hub event to the laptop screen; best effort, never raises."""
    if os.environ.get("LUMINA_CONSOLE_NOTIFY", "1").strip().lower() in (
        "0", "false", "no", "off",
    ):
        return False
    flags = (
        os.O_WRONLY
        | getattr(os, "O_NOCTTY", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    try:
        fd = os.open(_console_device(), flags)
        try:
            os.write(fd, format_console_line(event).encode("utf-8", "replace"))
        finally:
            os.close(fd)
        return True
    except OSError:
        return False


def record_hub_event(  # noqa: PLR0913
    summary: str,
    *,
    category: str = "system",
    severity: str = audit.Severity.NOTICE,
    resource_name: str = "",
    context: dict | None = None,
    username: str = "system",
) -> dict:
    """Append one hub event to the admin log and hub log; return the event."""
    event = {
        "id": uuid.uuid4().hex[:12],
        "ts": datetime.now(timezone.utc).isoformat(),
        "action": audit.Action.HUB_EVENT,
        "severity": severity,
        "user": username,
        "resource_type": category,
        "summary": summary,
    }
    if resource_name:
        event["resource_name"] = resource_name
    if context:
        event["ctx"] = context
    logging.getLogger("lumina.events").log(
        _LEVELS.get(severity, logging.INFO), "%s", summary
    )
    try:
        if audit._should_log_event(event):
            _write_console_event(event)
    except Exception:
        logging.getLogger("lumina.events").exception("Could not write console notification")
    try:
        audit._write_audit_line(event)
    except Exception:
        logging.getLogger("lumina.events").exception("Could not write hub event")
    return event


async def notify(summary: str, **kwargs) -> dict:
    """Write a hub event off the event loop."""
    return await asyncio.to_thread(record_hub_event, summary, **kwargs)


def _configure_cli_logging() -> None:
    """Ensure CLI invocations (shell scripts) also append to data/hub.log."""
    logger = logging.getLogger()
    if any(isinstance(handler, logging.FileHandler) for handler in logger.handlers):
        return
    log_path = Path("data") / "hub.log"
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        handler = logging.FileHandler(log_path, encoding="utf-8")
    except OSError:
        return
    handler.setFormatter(
        logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
    )
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)


def main(argv: list[str] | None = None) -> int:
    _configure_cli_logging()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--summary", required=True)
    parser.add_argument("--category", default="system")
    parser.add_argument("--severity", default=audit.Severity.NOTICE)
    parser.add_argument("--resource-name", default="")
    parser.add_argument("--user", default="system")
    args = parser.parse_args(argv)
    record_hub_event(
        args.summary,
        category=args.category,
        severity=args.severity,
        resource_name=args.resource_name,
        username=args.user,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

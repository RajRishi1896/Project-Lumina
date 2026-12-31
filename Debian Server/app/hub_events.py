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
import uuid
from datetime import datetime, timezone

from app import audit

_LEVELS = {
    audit.Severity.ERROR: logging.ERROR,
    audit.Severity.CRITICAL: logging.ERROR,
    audit.Severity.WARNING: logging.WARNING,
}


def record_hub_event(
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
        audit._write_audit_line(event)
    except Exception:
        logging.getLogger("lumina.events").exception("Could not write hub event")
    return event


async def notify(summary: str, **kwargs) -> dict:
    """Write a hub event off the event loop."""
    return await asyncio.to_thread(record_hub_event, summary, **kwargs)


def main(argv: list[str] | None = None) -> int:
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

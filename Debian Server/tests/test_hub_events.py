"""Hub events are written to the admin audit log for notifications."""
import pytest

from app import hub_events


def test_hub_event_also_writes_to_laptop_console(tmp_path, monkeypatch):
    """Hub events are mirrored to the configured console device."""
    from app import audit

    device = tmp_path / "console"
    device.write_text("", encoding="utf-8")
    monkeypatch.setenv("LUMINA_CONSOLE_DEVICE", str(device))
    monkeypatch.setattr(
        audit, "_get_logging_prefs_cached",
        lambda: {"min_severity": "info", "disabled": frozenset()},
    )
    hub_events.record_hub_event(
        "WiFi fallback to hotspot", category="network", severity="warning"
    )
    text = device.read_text(encoding="utf-8")
    assert "[LUMINA HUB WARNING] WiFi fallback to hotspot (network)" in text


def test_hub_event_console_respects_disabled_events_category(tmp_path, monkeypatch):
    """Unchecking Hub notifications suppresses on-screen console messages."""
    from app import audit

    device = tmp_path / "console"
    device.write_text("", encoding="utf-8")
    monkeypatch.setenv("LUMINA_CONSOLE_DEVICE", str(device))
    monkeypatch.setattr(
        audit, "_get_logging_prefs_cached",
        lambda: {"min_severity": "info", "disabled": frozenset({"events"})},
    )
    hub_events.record_hub_event("Should not show", category="remote")
    assert device.read_text(encoding="utf-8") == ""


@pytest.mark.asyncio
async def test_hub_events_are_admin_logged_and_filterable(admin_client):
    """System events appear in the admin log under the hub_event action."""
    event = hub_events.record_hub_event(
        "WiFi fallback test event",
        category="network",
        severity="warning",
        resource_name="network",
    )
    assert event["action"] == "hub_event"
    response = await admin_client.get("/admin/log?action=hub_event&limit=5")
    assert response.status_code == 200
    logs = response.json()["log"]
    assert any(item.get("summary") == "WiFi fallback test event" for item in logs)

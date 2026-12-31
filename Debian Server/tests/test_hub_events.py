"""Hub events are written to the admin audit log for notifications."""
import pytest

from app import hub_events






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

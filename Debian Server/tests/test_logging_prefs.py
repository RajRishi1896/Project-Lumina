"""Admin logging preferences: category/severity filters and settings API."""
import pytest

from app import audit


def test_logging_filters_skip_disabled_categories_and_low_severity(monkeypatch):
    """Category and severity filters classify actions before writing."""
    prefs = {"min_severity": "warning", "disabled": frozenset({"auth", "events"})}
    monkeypatch.setattr(audit, "_get_logging_prefs_cached", lambda: prefs)

    assert audit._should_log_event({"action": audit.Action.LOGIN, "severity": "error"}) is False
    assert audit._should_log_event(
        {"action": audit.Action.UPLOAD_RESOURCE, "severity": "notice"}
    ) is False
    assert audit._should_log_event(
        {"action": audit.Action.UPLOAD_RESOURCE, "severity": "warning"}
    ) is True
    assert audit._should_log_event(
        {"action": audit.Action.HUB_EVENT, "severity": "error"}
    ) is False
    assert audit._should_log_event(
        {"action": audit.Action.CHANGE_SETTINGS, "severity": "error"}
    ) is True


def test_all_actions_map_to_a_known_category():
    """Every canonical action belongs to one admin-selectable category."""
    for name, value in vars(audit.Action).items():
        if name.isupper() and isinstance(value, str):
            assert value in audit.ACTION_CATEGORY, name


@pytest.mark.asyncio
async def test_logging_preferences_api_round_trip_and_validation(admin_client):
    """Admins can save valid logging prefs and invalid values are rejected."""
    try:
        defaults = await admin_client.get("/api/admin/settings")
        assert defaults.status_code == 200
        body = defaults.json()
        assert body["log_min_severity"] == "info"
        assert body["log_disabled_categories"] == []

        saved = await admin_client.post(
            "/api/admin/settings",
            json={
                "log_min_severity": "warning",
                "log_disabled_categories": ["auth", "events"],
            },
        )
        assert saved.status_code == 200, saved.text
        after = (await admin_client.get("/api/admin/settings")).json()
        assert after["log_min_severity"] == "warning"
        assert after["log_disabled_categories"] == ["auth", "events"]

        assert (
            await admin_client.post(
                "/api/admin/settings", json={"log_min_severity": "debug"}
            )
        ).status_code == 400
        assert (
            await admin_client.post(
                "/api/admin/settings",
                json={"log_disabled_categories": ["bogus"]},
            )
        ).status_code == 400
    finally:
        audit.invalidate_audit_cache()

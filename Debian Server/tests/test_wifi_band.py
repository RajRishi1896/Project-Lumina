"""WiFi band and system stats tests: parsing, support validation, no-op switching."""
import app.routers.system_stats as ws
import app.wifi_uplink_ops as uplink_ops


def test_system_stats_parsers():
    """nmcli band output and kernel battery charging state parse accurately."""
    assert ws._parse_nm_band("802-11-wireless.band:a") == "a"
    assert ws._parse_nm_band("802-11-wireless.band:bg") == "bg"
    assert ws._parse_nm_band("a") == "a"
    assert ws._parse_nm_band("") == ""
    assert ws._parse_nm_band("whatever") == ""

    assert ws._is_battery_charging(["Charging"])
    assert not ws._is_battery_charging(["Not charging"])
    assert not ws._is_battery_charging(["Full"])


async def test_wifi_band_get_validation_and_noop_switch(admin_client, monkeypatch):
    """GET reports band capabilities; POST rejects invalid/unsupported bands and skips reboot on no-op."""
    monkeypatch.setattr(ws, "_wifi_caps", ["a", "bg"])

    async def fake_bg():
        return "bg"

    monkeypatch.setattr(ws, "_read_nm_band", fake_bg)
    get_resp = await admin_client.get("/system/wifi-band")
    assert get_resp.json() == {"band": "bg", "label": "2.4 GHz", "supported": ["a", "bg"]}

    invalid = await admin_client.post("/system/wifi-band", json={"band": "5ghz"})
    assert invalid.status_code == 400

    async def fake_a():
        return "a"

    monkeypatch.setattr(ws, "_read_nm_band", fake_a)
    noop = await admin_client.post("/system/wifi-band", json={"band": "a"})
    assert noop.status_code == 200
    assert noop.json()["reboot"] is False

    monkeypatch.setattr(ws, "_wifi_caps", ["bg"])
    unsupported = await admin_client.post("/system/wifi-band", json={"band": "a"})
    assert unsupported.status_code == 400
    assert "support" in unsupported.json()["detail"].lower()

    monkeypatch.setattr(ws, "_wifi_caps", ["a", "bg"])
    monkeypatch.setattr(uplink_ops, "_read_uplink_mode", lambda: "wifi")
    blocked = await admin_client.post("/system/wifi-band", json={"band": "a"})
    assert blocked.status_code == 409
    assert "hotspot" in blocked.json()["detail"].lower()

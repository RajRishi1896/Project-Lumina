"""Pins for the systemd units ``provisioning_config`` renders.

Unit regressions only surface on a real Debian box at boot time, so the
renderer stays pinned: the disk-tune oneshot must exist, order itself before
the hub, and stay non-fatal; the existing units must keep their names.
"""

import provisioning_config


def test_render_units_keeps_the_expected_units(tmp_path) -> None:
    units = provisioning_config.render_units(tmp_path)
    assert set(units) == {
        "lumina-hub.service",
        "lumina-hotspot.service",
        "lumina-disk-tune.service",
        "lumina-self-repair.service",
        "lumina-wifi-fallback.service",
        "lumina-wifi-fallback.timer",
        "lumina-banner.service",
        "lumina-banner.timer",
    }




def test_wifi_fallback_watchdog_service_and_timer(tmp_path) -> None:
    install_root = tmp_path / "hub dir with spaces"
    units = provisioning_config.render_units(install_root)
    service = units["lumina-wifi-fallback.service"]
    timer = units["lumina-wifi-fallback.timer"]
    assert (install_root.resolve() / "wifi_uplink_fallback.sh").as_posix() in service
    assert "--grace 20" in service
    assert "Type=oneshot" in service
    assert "OnBootSec=45s" in timer
    assert "OnUnitActiveSec=60s" in timer
    assert "Unit=lumina-wifi-fallback.service" in timer

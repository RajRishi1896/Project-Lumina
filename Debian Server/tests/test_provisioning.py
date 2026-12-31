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


def test_banner_timer_redraws_the_console_after_network_startup(tmp_path) -> None:
    install_root = tmp_path / "hub dir with spaces"
    units = provisioning_config.render_units(install_root)
    timer = units["lumina-banner.timer"]
    service = units["lumina-banner.service"]
    assert "OnBootSec=18s" in timer
    assert "Unit=lumina-banner.service" in timer
    assert "WantedBy=timers.target" in timer
    assert "After=lumina-hub.service" in service
    assert (install_root.resolve() / "hub_network.py").as_posix() in service
    assert "--redraw --no-restart" in service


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


def test_disk_tune_runs_before_hub_and_fails_soft(tmp_path) -> None:
    unit = provisioning_config.render_units(tmp_path)["lumina-disk-tune.service"]
    assert "Before=lumina-hub.service" in unit
    assert "Type=oneshot" in unit
    assert "RemainAfterExit=yes" in unit
    # systemd's "-" prefix: a failed tuning never blocks the hub's boot.
    assert "ExecStart=-/bin/bash" in unit
    assert unit.count("lumina-disk-tune.service") == 0, "unit must not self-reference"


def test_self_repair_runs_before_hub_and_fails_soft(tmp_path) -> None:
    install_root = tmp_path / "hub dir with spaces"
    unit = provisioning_config.render_units(install_root)["lumina-self-repair.service"]
    assert "Before=lumina-hub.service" in unit
    assert "After=local-fs.target" in unit
    assert "Type=oneshot" in unit
    assert "RemainAfterExit=yes" in unit
    assert "ExecStart=-/bin/bash" in unit
    assert (install_root.resolve() / "self_repair_hub.sh").as_posix() in unit


def test_disk_tune_invocation_quotes_the_install_root(tmp_path) -> None:
    install_root = tmp_path / "hub dir with spaces"
    unit = provisioning_config.render_units(install_root)["lumina-disk-tune.service"]
    exec_start = next(line for line in unit.splitlines() if line.startswith("ExecStart="))
    quoted_root = str(install_root.resolve()).replace("\\", "/")
    # Exactly one helper and one argument, the argument being the bare root:
    # both must survive systemd's argv parsing with spaces intact.
    assert exec_start.count(quoted_root) == 2
    assert exec_start.endswith(f'"{quoted_root}"')


def test_hub_unit_refreshes_network_banner_before_start(tmp_path) -> None:
    install_root = tmp_path / "hub dir with spaces"
    unit = provisioning_config.render_units(install_root)["lumina-hub.service"]
    exec_pre = next(
        line for line in unit.splitlines() if line.startswith("ExecStartPre=")
    )
    assert exec_pre.startswith("ExecStartPre=-/usr/bin/env ")
    assert exec_pre.endswith("--no-restart")
    assert (install_root.resolve() / "hub_network.py").as_posix() in exec_pre


def test_network_dispatcher_refreshes_on_address_events(tmp_path) -> None:
    install_root = tmp_path / "hub dir with spaces"
    script = provisioning_config.render_network_dispatcher(install_root)
    assert script.startswith("#!/bin/bash\n")
    assert "up|dhcp4-change|down|pre-down" in script
    assert (install_root.resolve() / "hub_network.py").as_posix() in script
    assert "--quiet" in script


def test_write_configuration_installs_dispatcher_hook(tmp_path) -> None:
    install_root = tmp_path / "hub"
    dispatcher_dir = tmp_path / "dispatcher.d"
    avahi_dir = tmp_path / "avahi"
    provisioning_config.write_configuration(
        install_root,
        tmp_path / "systemd",
        tmp_path / "cron",
        dispatcher_dir=dispatcher_dir,
        avahi_services_dir=avahi_dir,
    )
    hook = dispatcher_dir / "90-lumina-network"
    assert hook.is_file()
    assert "hub_network.py" in hook.read_text(encoding="utf-8")
    record = (avahi_dir / "edumesh.service").read_text(encoding="utf-8")
    assert "<name>EduMeshHub</name>" in record
    assert "<type>_http._tcp</type>" in record
    assert "<port>8000</port>" in record

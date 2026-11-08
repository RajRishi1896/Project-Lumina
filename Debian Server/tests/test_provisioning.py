"""Pins for the systemd units ``provisioning_config`` renders.

Unit regressions only surface on a real Debian box at boot time, so the
renderer stays pinned: the disk-tune oneshot must exist, order itself before
the hub, and stay non-fatal; the existing units must keep their names.
"""

import provisioning_config


def test_render_units_keeps_the_three_units(tmp_path) -> None:
    units = provisioning_config.render_units(tmp_path)
    assert set(units) == {
        "lumina-hub.service",
        "lumina-hotspot.service",
        "lumina-disk-tune.service",
    }


def test_disk_tune_runs_before_hub_and_fails_soft(tmp_path) -> None:
    unit = provisioning_config.render_units(tmp_path)["lumina-disk-tune.service"]
    assert "Before=lumina-hub.service" in unit
    assert "Type=oneshot" in unit
    assert "RemainAfterExit=yes" in unit
    # systemd's "-" prefix: a failed tuning never blocks the hub's boot.
    assert "ExecStart=-/bin/bash" in unit
    assert unit.count("lumina-disk-tune.service") == 0, "unit must not self-reference"


def test_disk_tune_invocation_quotes_the_install_root(tmp_path) -> None:
    install_root = tmp_path / "hub dir with spaces"
    unit = provisioning_config.render_units(install_root)["lumina-disk-tune.service"]
    exec_start = next(line for line in unit.splitlines() if line.startswith("ExecStart="))
    quoted_root = str(install_root.resolve()).replace("\\", "/")
    # Exactly one helper and one argument, the argument being the bare root:
    # both must survive systemd's argv parsing with spaces intact.
    assert exec_start.count(quoted_root) == 2
    assert exec_start.endswith(f'"{quoted_root}"')

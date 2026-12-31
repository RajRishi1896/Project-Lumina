"""Render systemd and cron configuration for the resolved Lumina install root."""

from __future__ import annotations

import argparse
from pathlib import Path


def _systemd_quote(value: str, *, command_argument: bool = False) -> str:
    """Quote a systemd value, escaping command expansion only for argv items."""
    if any(character in value for character in "\r\n\0"):
        raise ValueError("Installation paths cannot contain line breaks or NUL")
    escaped = (
        value.replace("\\", "\\\\")
        .replace('"', '\\"')
        .replace("%", "%%")
    )
    if command_argument:
        escaped = escaped.replace("$", "$$")
    return f'"{escaped}"'


def _shell_quote(value: str) -> str:
    """Quote one literal POSIX shell argument."""
    if any(character in value for character in "\r\n\0"):
        raise ValueError("Installation paths cannot contain line breaks or NUL")
    return "'" + value.replace("'", "'\"'\"'") + "'"


def render_units(install_root: Path) -> dict[str, str]:
    """Return service unit contents for an installation directory."""
    root = install_root.resolve()
    root_text = root.as_posix()
    python = (root / "venv" / "bin" / "python").as_posix()
    main = (root / "main.py").as_posix()
    network_helper = (root / "hub_network.py").as_posix()
    hotspot = (root / "start_hotspot.sh").as_posix()
    hotspot_http = (root / "hotspot_http.py").as_posix()
    tune_disk = (root / "tune_disk.sh").as_posix()
    self_repair = (root / "self_repair_hub.sh").as_posix()
    wifi_fallback = (root / "wifi_uplink_fallback.sh").as_posix()

    hub_service = "\n".join(
        (
            "[Unit]",
            "Description=Lumina Hub FastAPI Service",
            "After=network.target",
            "",
            "[Service]",
            "User=root",
            f"WorkingDirectory={root_text}",
            f"ExecStartPre=-/usr/bin/env {_systemd_quote(python, command_argument=True)} "
            f"{_systemd_quote(network_helper, command_argument=True)} --no-restart",
            f"ExecStart=/usr/bin/env {_systemd_quote(python, command_argument=True)} "
            f"{_systemd_quote(main, command_argument=True)} --no-banner",
            "Restart=always",
            "",
            "[Install]",
            "WantedBy=multi-user.target",
            "",
        )
    )
    # The "-" prefix on ExecStart makes tuning failures non-fatal: the hub
    # must boot even on filesystems that reject remount or readahead changes.
    disk_tune_service = "\n".join(
        (
            "[Unit]",
            "Description=Lumina Hub disk headroom tuning",
            "Before=lumina-hub.service",
            "",
            "[Service]",
            "Type=oneshot",
            "RemainAfterExit=yes",
            f"ExecStart=-/bin/bash {_systemd_quote(tune_disk, command_argument=True)} "
            f"{_systemd_quote(root_text, command_argument=True)}",
            "",
            "[Install]",
            "WantedBy=multi-user.target",
            "",
        )
    )
    hotspot_service = "\n".join(
        (
            "[Unit]",
            "Description=Lumina Hotspot Service",
            "After=network.target",
            "",
            "[Service]",
            "Type=oneshot",
            f"ExecStart=/bin/bash {_systemd_quote(hotspot, command_argument=True)}",
            "ExecStopPost=/usr/bin/python3 "
            f"{_systemd_quote(hotspot_http, command_argument=True)} remove",
            "RemainAfterExit=yes",
            "",
            "[Install]",
            "WantedBy=multi-user.target",
            "",
        )
    )
    self_repair_service = "\n".join(
        (
            "[Unit]",
            "Description=Lumina Hub boot-time self-repair",
            "After=local-fs.target",
            "Before=lumina-hub.service",
            "",
            "[Service]",
            "Type=oneshot",
            "RemainAfterExit=yes",
            f"ExecStart=-/bin/bash {_systemd_quote(self_repair, command_argument=True)}",
            "",
            "[Install]",
            "WantedBy=multi-user.target",
            "",
        )
    )
    wifi_fallback_service = "\n".join(
        (
            "[Unit]",
            "Description=Lumina Hub WiFi uplink fallback watchdog",
            "After=network.target",
            "",
            "[Service]",
            "Type=oneshot",
            f"ExecStart=-/bin/bash {_systemd_quote(wifi_fallback, command_argument=True)} --grace 20",
            "",
            "[Install]",
            "WantedBy=multi-user.target",
            "",
        )
    )
    wifi_fallback_timer = "\n".join(
        (
            "[Unit]",
            "Description=Watch WiFi uplink and fall back to the local hotspot",
            "",
            "[Timer]",
            "OnBootSec=45s",
            "OnUnitActiveSec=60s",
            "AccuracySec=5s",
            "Unit=lumina-wifi-fallback.service",
            "",
            "[Install]",
            "WantedBy=timers.target",
            "",
        )
    )
    banner_service = "\n".join(
        (
            "[Unit]",
            "Description=Lumina Hub boot banner refresh",
            "After=lumina-hub.service",
            "",
            "[Service]",
            "Type=oneshot",
            f"ExecStart=/usr/bin/env {_systemd_quote(python, command_argument=True)} "
            f"{_systemd_quote(network_helper, command_argument=True)} --redraw --no-restart",
            "",
        )
    )
    banner_timer = "\n".join(
        (
            "[Unit]",
            "Description=Refresh Lumina Hub boot banner after startup",
            "",
            "[Timer]",
            "OnBootSec=18s",
            "AccuracySec=1s",
            "Unit=lumina-banner.service",
            "",
            "[Install]",
            "WantedBy=timers.target",
            "",
        )
    )
    return {
        "lumina-hub.service": hub_service,
        "lumina-hotspot.service": hotspot_service,
        "lumina-disk-tune.service": disk_tune_service,
        "lumina-self-repair.service": self_repair_service,
        "lumina-wifi-fallback.service": wifi_fallback_service,
        "lumina-wifi-fallback.timer": wifi_fallback_timer,
        "lumina-banner.service": banner_service,
        "lumina-banner.timer": banner_timer,
    }


def render_cron(install_root: Path) -> str:
    """Return cron entries using absolute, shell-quoted installation paths."""
    root_path = install_root.resolve()
    root = root_path.as_posix()
    backup = (root_path / "backup_hub.sh").as_posix()
    log = (root_path / "data" / "backup.log").as_posix()
    backup_command = (
        f"cd {_shell_quote(root)} && /bin/bash {_shell_quote(backup)} "
        f">> {_shell_quote(log)} 2>&1"
    ).replace("%", r"\%")
    return "\n".join(
        (
            "SHELL=/bin/bash",
            "# Nightly reboot at 3:00 AM to clear RAM leaks",
            "0 3 * * * root /sbin/shutdown -r now",
            "# Daily backup at 2:00 AM",
            f"0 2 * * * root {backup_command}",
            "",
        )
    )


def render_network_dispatcher(install_root: Path) -> str:
    """Return the NetworkManager dispatcher hook that refreshes hub networking."""
    root = install_root.resolve()
    python = (root / "venv" / "bin" / "python").as_posix()
    helper = (root / "hub_network.py").as_posix()
    return "\n".join(
        (
            "#!/bin/bash",
            "# Managed by Lumina Hub provisioning. Refreshes the boot banner, LAN DNS,",
            "# and TLS certificate when NetworkManager reports an address change.",
            'case "${2:-}" in',
            "    up|dhcp4-change|down|pre-down) ;;",
            "    *) exit 0 ;;",
            "esac",
            f"exec {_shell_quote(python)} {_shell_quote(helper)} --quiet",
            "",
        )
    )


def render_avahi_service() -> str:
    """Return the mDNS service record the app uses to find the hub on a LAN."""
    return "\n".join(
        (
            '<?xml version="1.0" standalone="no"?>',
            '<!DOCTYPE service-group SYSTEM "avahi-service.dtd">',
            "<service-group>",
            "  <name>EduMeshHub</name>",
            "  <service>",
            "    <type>_http._tcp</type>",
            "    <port>8000</port>",
            "  </service>",
            "</service-group>",
            "",
        )
    )


def write_configuration(
    install_root: Path,
    systemd_dir: Path,
    cron_file: Path,
    dispatcher_dir: Path = Path("/etc/NetworkManager/dispatcher.d"),
    avahi_services_dir: Path = Path("/etc/avahi/services"),
) -> None:
    """Write the generated units, cron file, dispatcher hook, and mDNS record."""
    systemd_dir.mkdir(parents=True, exist_ok=True)
    for filename, contents in render_units(install_root).items():
        unit_path = systemd_dir / filename
        unit_path.write_text(contents, encoding="utf-8")
        unit_path.chmod(0o644)

    cron_file.parent.mkdir(parents=True, exist_ok=True)
    cron_file.write_text(render_cron(install_root), encoding="utf-8")
    cron_file.chmod(0o644)

    dispatcher_dir.mkdir(parents=True, exist_ok=True)
    dispatcher = dispatcher_dir / "90-lumina-network"
    dispatcher.write_text(render_network_dispatcher(install_root), encoding="utf-8")
    dispatcher.chmod(0o755)

    avahi_services_dir.mkdir(parents=True, exist_ok=True)
    record = avahi_services_dir / "edumesh.service"
    record.write_text(render_avahi_service(), encoding="utf-8")
    record.chmod(0o644)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install-root", type=Path, required=True)
    parser.add_argument(
        "--systemd-dir", type=Path, default=Path("/etc/systemd/system")
    )
    parser.add_argument(
        "--cron-file", type=Path, default=Path("/etc/cron.d/lumina-hub")
    )
    parser.add_argument(
        "--dispatcher-dir",
        type=Path,
        default=Path("/etc/NetworkManager/dispatcher.d"),
    )
    parser.add_argument(
        "--avahi-services-dir",
        type=Path,
        default=Path("/etc/avahi/services"),
    )
    args = parser.parse_args()
    write_configuration(
        args.install_root,
        args.systemd_dir,
        args.cron_file,
        args.dispatcher_dir,
        args.avahi_services_dir,
    )


if __name__ == "__main__":
    main()

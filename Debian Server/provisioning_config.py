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
    hotspot = (root / "start_hotspot.sh").as_posix()
    hotspot_http = (root / "hotspot_http.py").as_posix()
    tune_disk = (root / "tune_disk.sh").as_posix()

    hub_service = "\n".join(
        (
            "[Unit]",
            "Description=Lumina Hub FastAPI Service",
            "After=network.target",
            "",
            "[Service]",
            "User=root",
            f"WorkingDirectory={_systemd_quote(root_text)}",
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
    return {
        "lumina-hub.service": hub_service,
        "lumina-hotspot.service": hotspot_service,
        "lumina-disk-tune.service": disk_tune_service,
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


def write_configuration(
    install_root: Path,
    systemd_dir: Path,
    cron_file: Path,
) -> None:
    """Write the generated units and cron file to the requested locations."""
    systemd_dir.mkdir(parents=True, exist_ok=True)
    for filename, contents in render_units(install_root).items():
        unit_path = systemd_dir / filename
        unit_path.write_text(contents, encoding="utf-8")
        unit_path.chmod(0o644)

    cron_file.parent.mkdir(parents=True, exist_ok=True)
    cron_file.write_text(render_cron(install_root), encoding="utf-8")
    cron_file.chmod(0o644)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install-root", type=Path, required=True)
    parser.add_argument(
        "--systemd-dir", type=Path, default=Path("/etc/systemd/system")
    )
    parser.add_argument(
        "--cron-file", type=Path, default=Path("/etc/cron.d/lumina-hub")
    )
    args = parser.parse_args()
    write_configuration(args.install_root, args.systemd_dir, args.cron_file)


if __name__ == "__main__":
    main()

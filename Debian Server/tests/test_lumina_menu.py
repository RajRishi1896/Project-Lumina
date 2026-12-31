"""Operator menu contract: hotspot switch, admin reset, wrapper installation."""
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MENU = ROOT / "lumina_menu.sh"


def test_menu_exposes_operator_actions_and_hotspot_switch():
    """The menu wraps hotspot-only, admin reset, and the other operator scripts."""
    text = MENU.read_text(encoding="utf-8")
    for expected in (
        "Switch to local hotspot only",
        "Reset admin password",
        "setup_uplink.sh --hotspot",
        "show_hub_info.sh",
        "reset_admin.sh",
        "backup_hub.sh",
        "restore_hub.sh",
        "restore_ssh.sh",
        "hotspot)",
    ):
        assert expected in text
    for expected in (
        "Where should the backup be saved?",
        "Restore from where?",
        "choose_backup_destination",
        "do_restore",
        "confirm ",
        "Run hub self-repair check",
        "self-repair)",
    ):
        assert expected in text
    backup = (ROOT / "backup_hub.sh").read_text(encoding="utf-8")
    assert 'if [ "$#" -gt 0 ]' in backup
    assert 'BACKUP_ROOT="$1"' in backup
    setup = (ROOT / "setup_hub.sh").read_text(encoding="utf-8")
    assert "/usr/local/bin/lumina-hub" in setup
    assert "lumina_menu.sh" in setup
    assert "systemctl restart lumina-hotspot" in setup
    assert "The WiFi hotspot is running now" in setup
    assert "lumina2026" in setup
    assert "setup_progress" in setup
    assert "step_pending" in setup
    assert "--restart" in setup
    assert "pause_for_network" in setup
    assert "wait_until_online" in setup
    assert "Download phase" in setup
    assert "OFFLINE PHASE" in setup
    assert "LUMINA_SETUP_RETRY_SECONDS" in setup
    assert "systemctl enable lumina-self-repair" in setup
    assert "self_repair_hub.sh" in setup
    assert "systemctl enable lumina-wifi-fallback.timer" in setup
    assert "wifi_uplink_fallback.sh" in setup
    assert "Verifying installation" in setup
    assert "verify_fail" in setup
    assert "Hub API and certificate endpoints verified" in setup
    assert "app.hub_events" in setup
    fallback = (ROOT / "wifi_uplink_fallback.sh").read_text(encoding="utf-8")
    assert "setup_uplink.sh" in fallback
    assert "--hotspot" in fallback
    assert "--wifi" in fallback
    assert "wifi_uplink_retry" in fallback
    assert "uplink_mode" in fallback
    assert "hub_events" in fallback
    uplink = (ROOT / "setup_uplink.sh").read_text(encoding="utf-8")
    assert "remember_wifi_retry" in uplink
    assert "clear_wifi_retry" in uplink
    assert "wifi_uplink_retry" in uplink
    settings = (ROOT / "static" / "manage-settings.html").read_text(encoding="utf-8")
    assert "hubEventToasts" in settings
    assert "pollHubNotifications" in settings
    assert "hub_event" in settings


def test_menu_help_and_syntax_work_when_bash_is_available():
    """Help lists the one-command subcommands and the script parses cleanly."""
    bash = shutil.which("bash")
    if not bash:
        return
    syntax = subprocess.run(
        [bash, "-n", str(MENU)], capture_output=True, text=True, timeout=10
    )
    assert syntax.returncode == 0, syntax.stderr
    help_run = subprocess.run(
        [bash, str(MENU), "help"], capture_output=True, text=True, timeout=10
    )
    assert help_run.returncode == 0, help_run.stderr
    assert "hotspot" in help_run.stdout
    assert "reset-admin" in help_run.stdout

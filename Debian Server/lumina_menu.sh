#!/bin/bash
# Purpose: One-command operator menu for a Lumina Hub: show info, switch to
#          local hotspot only or a WiFi/Ethernet uplink, reset the admin
#          password, restart/logs, backup/restore, SSH recovery and banner.
# Usage:   sudo lumina-hub [menu|hotspot|wifi [SSID]|ethernet|reset-admin]
#          sudo lumina-hub [info|status|logs|restart|backup|restore [DIR]|restore-ssh|banner|help]
# Args:    No argument opens the menu. A subcommand runs one action directly.
# Idempotent: Yes; menu actions delegate to the existing idempotent scripts.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")" && pwd)"
cd "$SCRIPT_DIR"

usage() {
    cat <<'EOF'
Usage: sudo lumina-hub [COMMAND]

No command            Open the operator menu
  hotspot             Switch to local hotspot only (Lumina Hub WiFi)
  wifi [SSID]         Connect the hub to a WiFi network (lists networks if no SSID)
  ethernet            Use Ethernet uplink and keep the hotspot
  reset-admin         Set a new password for the admin account
  info                Show hub addresses and admin login details
  status              Show hub service status
  logs                Show the last 30 hub service log lines
  restart             Restart the hub service
  backup              Back up the hub database and small data
  restore [BACKUP]    Restore from a backup directory
  restore-ssh         Free the WiFi radio for nmtui (hotspot off)
  banner              Print the boot banner and WiFi QR code
  help                Show this help

Running from the repository is also supported:
  sudo bash ./lumina_menu.sh [COMMAND]
EOF
}

require_root() {
    if [ "$(id -u)" != "0" ]; then
        echo "[ERROR] Run with sudo: sudo lumina-hub" >&2
        exit 1
    fi
}

run_local() {
    local script="$1"
    shift
    if [ ! -f "$SCRIPT_DIR/$script" ]; then
        echo "[ERROR] Missing script: $SCRIPT_DIR/$script" >&2
        return 1
    fi
    bash "$SCRIPT_DIR/$script" "$@"
}

pause_menu() {
    if [ -t 0 ]; then
        read -rp "Press Enter to return to the menu..." _ || true
    fi
}

show_menu() {
    cat <<'EOF'

============================================================
  LUMINA HUB  |  Operator Menu
============================================================
  1) Show hub info and login details
  2) Switch to local hotspot only
  3) Connect hub to a WiFi network
  4) Use Ethernet uplink (keep hotspot)
  5) Reset admin password
  6) Restart hub service
  7) Show service status and recent logs
  8) Backup hub data
  9) Restore hub from backup
 10) Restore SSH access (free WiFi radio)
 11) Show boot banner and QR code
  0) Exit
------------------------------------------------------------
EOF
}

do_hotspot() {
    echo "[INFO] Switching to local hotspot only (SSID: Lumina Hub)..."
    run_local setup_uplink.sh --hotspot
}

do_wifi() {
    if [ "$#" -gt 0 ] && [ -n "$1" ]; then
        run_local setup_uplink.sh --wifi "$1"
    else
        run_local setup_uplink.sh
    fi
}

do_ethernet() {
    run_local setup_uplink.sh --ethernet
}

do_reset_admin() {
    run_local reset_admin.sh
}

do_info() {
    run_local show_hub_info.sh
}

do_banner() {
    run_local show_banner.sh
}

do_backup() {
    run_local backup_hub.sh
}

do_restore() {
    local target="${1:-}"
    if [ -z "$target" ]; then
        echo "[INFO] Available backups:"
        ls -1d "$SCRIPT_DIR"/backups/*/ 2>/dev/null || echo "  (none)"
        echo ""
        if [ ! -t 0 ]; then
            echo "[ERROR] Pass a backup directory: sudo lumina-hub restore backups/<name>" >&2
            return 1
        fi
        read -rp "Backup directory path (blank to cancel): " target || true
        if [ -z "$target" ]; then
            echo "[INFO] Cancelled."
            return 0
        fi
    fi
    run_local restore_hub.sh "$target"
}

do_restore_ssh() {
    echo "[INFO] This stops the hotspot AP so you can join a normal WiFi with nmtui."
    echo "      The hub API and SSH stay running."
    run_local restore_ssh.sh
}

do_status() {
    systemctl status lumina-hub.service --no-pager -l 2>&1 | sed -n '1,18p' || true
}

do_logs() {
    journalctl -u lumina-hub.service -n 30 --no-pager 2>&1 || true
}

do_restart() {
    systemctl restart lumina-hub.service
    echo "[OK] lumina-hub.service restarted."
}

do_service_panel() {
    do_status
    echo ""
    do_logs
}

interactive_menu() {
    if [ ! -t 0 ]; then
        echo "[ERROR] The menu needs an interactive terminal. Use: sudo lumina-hub help" >&2
        exit 1
    fi
    while true; do
        show_menu
        read -rp "Select an option [0-11]: " choice || exit 0
        echo ""
        case "$choice" in
            1) do_info || true ;;
            2) do_hotspot || true ;;
            3) do_wifi || true ;;
            4) do_ethernet || true ;;
            5) do_reset_admin || true ;;
            6) do_restart || true ;;
            7) do_service_panel ;;
            8) do_backup || true ;;
            9) do_restore || true ;;
            10) do_restore_ssh || true ;;
            11) do_banner || true ;;
            0|q|Q) echo "Bye."; exit 0 ;;
            *) echo "[ERROR] Invalid option: $choice" >&2 ;;
        esac
        pause_menu
    done
}

COMMAND="${1:-menu}"
case "$COMMAND" in
    -h|--help|help) usage; exit 0 ;;
esac
require_root
shift || true
case "$COMMAND" in
    menu) interactive_menu ;;
    hotspot) do_hotspot ;;
    wifi) do_wifi "${1:-}" ;;
    ethernet) do_ethernet ;;
    reset-admin) do_reset_admin ;;
    info) do_info ;;
    status) do_status ;;
    logs) do_logs ;;
    restart) do_restart ;;
    backup) do_backup ;;
    restore) do_restore "${1:-}" ;;
    restore-ssh) do_restore_ssh ;;
    banner) do_banner ;;
    *)
        echo "[ERROR] Unknown command: $COMMAND" >&2
        usage
        exit 1
        ;;
esac

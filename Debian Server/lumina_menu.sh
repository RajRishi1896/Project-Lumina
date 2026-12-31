#!/bin/bash
# Purpose: One-command menu-driven operator interface for a Lumina Hub: show
#          info, switch to local hotspot only or a WiFi/Ethernet uplink,
#          reset the admin password, restart/logs, backup/restore (asks where),
#          SSH recovery and banner.
# Usage:   sudo lumina-hub [menu|hotspot|wifi [SSID]|ethernet|reset-admin]
#          sudo lumina-hub [info|status|logs|restart|backup|restore [DIR]|restore-ssh|banner|help]
# Args:    No argument opens the menu. Subcommands ask for needed choices and
#          locations interactively (confirmation, network, backup destination,
#          restore source) before acting.
# Idempotent: Yes; actions delegate to the existing idempotent scripts.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")" && pwd)"
cd "$SCRIPT_DIR"

BACKUP_DEST=""

usage() {
    cat <<'EOF'
Usage: sudo lumina-hub [COMMAND]

No command            Open the operator menu
  hotspot             Confirm, then switch to local hotspot only (Lumina Hub WiFi)
  wifi [SSID]         Choose/connect a WiFi network (lists networks when SSID omitted)
  ethernet            Confirm, then use Ethernet uplink and keep the hotspot
  reset-admin         Confirm, then set a new password for the admin account
  info                Show hub addresses and admin login details
  status              Show hub service status
  logs                Show the last 30 hub service log lines
  restart             Confirm, then restart the hub service
  backup              Ask where to save, then back up hub data (local or external drive)
  restore [BACKUP]    Choose a backup (or path), then restore from it
  restore-ssh         Confirm, then free the WiFi radio for nmtui (hotspot off)
  banner              Print the boot banner and WiFi QR code
  self-repair         Run the hub self-repair check now (also runs every boot)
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

confirm() {
    local prompt="$1" answer=""
    if [ ! -t 0 ]; then
        echo "[ERROR] Interactive confirmation needed; run this in a terminal." >&2
        return 1
    fi
    read -rp "$prompt [y/N]: " answer || answer=""
    case "$answer" in
        y|Y|yes|YES) return 0 ;;
        *) echo "[INFO] Cancelled."; return 1 ;;
    esac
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
  7) Show service status or recent logs
  8) Backup hub data (asks where to save)
  9) Restore hub from backup (asks where from)
 10) Restore SSH access (free WiFi radio)
 11) Show boot banner and QR code
 12) Run hub self-repair check
  0) Exit
------------------------------------------------------------
EOF
}

do_hotspot() {
    confirm "Switch the hub to local hotspot only (SSID: Lumina Hub)?" || return 0
    echo "[INFO] Switching to local hotspot only..."
    run_local setup_uplink.sh --hotspot
}

do_wifi() {
    local ssid="${1:-}"
    if [ -z "$ssid" ]; then
        if [ ! -t 0 ]; then
            echo "[ERROR] Run in a terminal to choose a network, or pass an SSID." >&2
            return 1
        fi
        echo "[INFO] Scanning WiFi networks. Select one in the prompt below."
        run_local setup_uplink.sh
        return
    fi
    confirm "Connect the hub to WiFi \"$ssid\"?" || return 0
    run_local setup_uplink.sh --wifi "$ssid"
}

do_ethernet() {
    confirm "Use Ethernet uplink and keep the Lumina Hub hotspot?" || return 0
    run_local setup_uplink.sh --ethernet
}

do_reset_admin() {
    confirm "Reset the admin password and sign out existing admin sessions?" || return 0
    run_local reset_admin.sh
}

do_info() {
    run_local show_hub_info.sh
}

do_banner() {
    run_local show_banner.sh
}

do_self_repair() {
    run_local self_repair_hub.sh
}

choose_backup_destination() {
    local local_dir="$SCRIPT_DIR/backups"
    echo "Where should the backup be saved?"
    echo "  1) Hub backups folder: $local_dir (default)"
    echo "  2) External drive or custom folder"
    if [ ! -t 0 ]; then
        BACKUP_DEST="$local_dir"
        return 0
    fi
    local choice=""
    read -rp "Select [1]: " choice || choice="1"
    case "${choice:-1}" in
        1)
            BACKUP_DEST="$local_dir"
            ;;
        2)
            echo "Mounted folders often appear under /media, /run/media or /mnt:"
            find /media /run/media /mnt -maxdepth 2 -mindepth 1 -type d 2>/dev/null | sed 's/^/    /' | head -n 12 || true
            local path=""
            read -rp "Destination folder path: " path || path=""
            if [ -z "$path" ]; then
                echo "[ERROR] No destination path entered." >&2
                return 1
            fi
            BACKUP_DEST="$path"
            ;;
        *)
            echo "[ERROR] Invalid option: $choice" >&2
            return 1
            ;;
    esac
    return 0
}

do_backup() {
    BACKUP_DEST=""
    choose_backup_destination || return 1
    run_local backup_hub.sh "$BACKUP_DEST"
}

do_restore() {
    local target="${1:-}"
    if [ -z "$target" ]; then
        local backups=()
        local entry=""
        while IFS= read -r entry; do
            if [ -n "$entry" ]; then
                backups+=("$entry")
            fi
        done < <(find "$SCRIPT_DIR/backups" -maxdepth 1 -mindepth 1 -type d 2>/dev/null | sort -r)
        echo "Restore from where?"
        local i=1
        for entry in "${backups[@]}"; do
            echo "  $i) $(basename "$entry")"
            i=$((i + 1))
        done
        echo "  p) Enter another path (for example a mounted external drive)"
        echo "  0) Cancel"
        local choice=""
        read -rp "Select a backup [0]: " choice || choice="0"
        case "${choice:-0}" in
            0|"")
                echo "[INFO] Cancelled."
                return 0
                ;;
            p|P)
                read -rp "Backup directory path: " target || target=""
                if [ -z "$target" ]; then
                    echo "[INFO] Cancelled."
                    return 0
                fi
                ;;
            *)
                if ! [[ "$choice" =~ ^[0-9]+$ ]] || [ "$choice" -lt 1 ] || [ "$choice" -gt "${#backups[@]}" ]; then
                    echo "[ERROR] Invalid selection: $choice" >&2
                    return 1
                fi
                target="${backups[$((choice - 1))]}"
                ;;
        esac
    fi
    run_local restore_hub.sh "$target"
}

do_restore_ssh() {
    confirm "Stop the hotspot so the WiFi radio can join a network with nmtui? API and SSH stay up." || return 0
    run_local restore_ssh.sh
}

do_status() {
    systemctl status lumina-hub.service --no-pager -l 2>&1 | sed -n '1,18p' || true
}

do_logs() {
    journalctl -u lumina-hub.service -n 30 --no-pager 2>&1 || true
}

do_service_panel() {
    if [ ! -t 0 ]; then
        do_status
        echo ""
        do_logs
        return 0
    fi
    echo "What would you like to see?"
    echo "  1) Service status"
    echo "  2) Recent hub logs (last 30 lines)"
    echo "  3) Both"
    echo "  0) Back"
    local choice=""
    read -rp "Select [1-3, 0]: " choice || choice="0"
    case "${choice:-3}" in
        1) do_status ;;
        2) do_logs ;;
        3|"") do_status; echo ""; do_logs ;;
        0) echo "[INFO] Back." ;;
        *) echo "[ERROR] Invalid option: $choice" >&2 ;;
    esac
}

do_restart() {
    confirm "Restart the hub service now?" || return 0
    systemctl restart lumina-hub.service
    echo "[OK] lumina-hub.service restarted."
}

interactive_menu() {
    if [ ! -t 0 ]; then
        echo "[ERROR] The menu needs an interactive terminal. Use: sudo lumina-hub help" >&2
        exit 1
    fi
    while true; do
        show_menu
        read -rp "Select an option [0-12]: " choice || exit 0
        echo ""
        case "$choice" in
            1) do_info || true ;;
            2) do_hotspot || true ;;
            3) do_wifi || true ;;
            4) do_ethernet || true ;;
            5) do_reset_admin || true ;;
            6) do_restart || true ;;
            7) do_service_panel || true ;;
            8) do_backup || true ;;
            9) do_restore || true ;;
            10) do_restore_ssh || true ;;
            11) do_banner || true ;;
            12) do_self_repair || true ;;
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
    self-repair) do_self_repair ;;
    *)
        echo "[ERROR] Unknown command: $COMMAND" >&2
        usage
        exit 1
        ;;
esac

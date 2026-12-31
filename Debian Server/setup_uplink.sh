#!/bin/bash
# Purpose: Choose the base network the hub uses to reach the internet and let
#          teachers on that WiFi/router open the hub portal by its LAN IP.
#          A single WiFi radio cannot host the "Lumina Hub" hotspot and join
#          the router's WiFi at the same time: choosing a base WiFi network
#          disables the hotspot, while the default hotspot mode keeps working
#          alongside an Ethernet uplink.
# Usage:   sudo bash ./setup_uplink.sh [--wifi SSID | --ethernet | --hotspot]
# Args:    No args: list nearby WiFi networks and ask which to use as the base.
#          --wifi SSID: join this WiFi network as the base uplink.
#          --ethernet: keep hotspot mode and make wired connections use DHCP.
#          --hotspot: stop using a base WiFi network; restore hotspot mode.
# Env:     LUMINA_WIFI_PASSWORD=<password> supplies the WiFi password without
#          a hidden prompt. LUMINA_WIFI_PASSWORD_FILE=<path> reads it from a
#          private file and deletes the file (used by the admin dashboard).
# Idempotent: Yes; re-running replaces the saved base WiFi profile.
set -euo pipefail

if [ "$(id -u)" != "0" ]; then
    echo "Error: run this script with sudo: sudo bash ./setup_uplink.sh" >&2
    exit 1
fi
if ! command -v nmcli >/dev/null 2>&1; then
    echo "Error: NetworkManager (nmcli) is required. Run sudo bash ./setup_hub.sh first." >&2
    exit 1
fi

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

MODE_FILE="$SCRIPT_DIR/data/uplink_mode"
RETRY_FILE="$SCRIPT_DIR/data/wifi_uplink_retry"
BASE_PROFILE="LuminaBase"
clear_wifi_retry() { rm -f "$RETRY_FILE" 2>/dev/null || true; }
remember_wifi_retry() {
    mkdir -p "$SCRIPT_DIR/data"
    printf '%s\n' "$1" > "$RETRY_FILE" 2>/dev/null || true
}
WIFI_IF="$(nmcli -t -f DEVICE,TYPE device 2>/dev/null | awk -F: '$2=="wifi" {print $1; exit}')"
PYTHON="$SCRIPT_DIR/venv/bin/python"
if [ ! -x "$PYTHON" ]; then
    PYTHON="python3"
fi

write_mode() {
    mkdir -p "$SCRIPT_DIR/data"
    printf '%s\n' "$1" > "$MODE_FILE"
    chmod 644 "$MODE_FILE"
}

refresh_hub() {
    if ! "$PYTHON" "$SCRIPT_DIR/hub_network.py"; then
        echo "[WARNING] Could not refresh the boot banner/certificate now; it will update on the next network event." >&2
    fi
}

announce_remote() {
    if [ -f /etc/systemd/system/lumina-hub.service.d/remote.conf ]; then
        echo "  Global access: configured. The hub publishes automatically when internet is available."
    else
        echo "  Global access (optional): sudo bash ./setup_remote.sh"
    fi
}

choose_wifi_interactive() {
    if [ -z "$WIFI_IF" ]; then
        echo "Error: no WiFi interface was found." >&2
        exit 1
    fi
    nmcli radio wifi on >/dev/null 2>&1 || true
    nmcli device wifi rescan >/dev/null 2>&1 || true
    sleep 2
    NETWORKS=()
    while IFS=$'\t' read -r ssid signal security; do
        [ -n "$ssid" ] || continue
        NETWORKS+=("${ssid}"$'\t'"${signal}"$'\t'"${security}")
    done < <(
        nmcli -t -f SSID,SIGNAL,SECURITY device wifi list 2>/dev/null \
            | awk -F: 'length($1) > 0 && !seen[$1]++ {print $1 "\t" $2 "\t" $3}'
    )
    if [ "${#NETWORKS[@]}" -eq 0 ]; then
        echo "Error: no WiFi networks found. Move closer to the router and re-run." >&2
        exit 1
    fi
    echo ""
    echo "Choose the base WiFi network (the router that provides internet):"
    echo "  0) None - keep the Lumina Hub hotspot (Ethernet uplink still works)"
    for i in "${!NETWORKS[@]}"; do
        IFS=$'\t' read -r ssid signal security <<< "${NETWORKS[$i]}"
        printf '  %2d) %s  (signal %s%%, %s)\n' "$((i + 1))" "$ssid" "$signal" "${security:-open}"
    done
    echo ""
    read -rp "Enter a number or WiFi name [0]: " CHOICE || CHOICE="0"
    CHOICE="${CHOICE:-0}"
    if [ "$CHOICE" = "0" ]; then
        MODE="hotspot"
        return
    fi
    if [[ "$CHOICE" =~ ^[0-9]+$ ]]; then
        if [ "$CHOICE" -lt 1 ] || [ "$CHOICE" -gt "${#NETWORKS[@]}" ]; then
            echo "Error: invalid selection." >&2
            exit 1
        fi
        IFS=$'\t' read -r SSID _ _ <<< "${NETWORKS[$((CHOICE - 1))]}"
    else
        SSID="$CHOICE"
    fi
    MODE="wifi"
}

wifi_password() {
    local ssid="$1"
    if [ -n "${LUMINA_WIFI_PASSWORD_FILE:-}" ]; then
        local from_file=""
        from_file="$(cat "$LUMINA_WIFI_PASSWORD_FILE" 2>/dev/null || true)"
        rm -f "$LUMINA_WIFI_PASSWORD_FILE" 2>/dev/null || true
        printf '%s' "$from_file"
        return 0
    fi
    if [ -n "${LUMINA_WIFI_PASSWORD+x}" ]; then
        printf '%s' "$LUMINA_WIFI_PASSWORD"
        return 0
    fi
    # Reuse the password already saved by NetworkManager for this SSID
    # (including the hub's original school/router connection profile).
    local profile saved_ssid keymgmt psk
    while IFS= read -r profile; do
        [ -n "$profile" ] || continue
        saved_ssid="$(nmcli -g 802-11-wireless.ssid connection show "$profile" 2>/dev/null || true)"
        [ "$saved_ssid" = "$ssid" ] || continue
        keymgmt="$(nmcli -g 802-11-wireless-security.key-mgmt connection show "$profile" 2>/dev/null || true)"
        if [ -z "$keymgmt" ] || [ "$keymgmt" = "none" ]; then
            printf ''
            return 0
        fi
        psk="$(nmcli -s -g 802-11-wireless-security.psk connection show "$profile" 2>/dev/null || true)"
        if [ -n "$psk" ]; then
            printf '%s' "$psk"
            return 0
        fi
    done < <(nmcli -t -f NAME,TYPE connection show 2>/dev/null \
        | awk -F: '$2=="802-11-wireless" && $1!="LuminaHub" {print $1}')
    if [ -t 0 ]; then
        local entered=""
        read -rsp "Password for WiFi \"$ssid\" (leave empty if open): " entered || true
        echo ""
        printf '%s' "$entered"
        return 0
    fi
    echo "Error: set LUMINA_WIFI_PASSWORD when running without a terminal." >&2
    return 1
}

wifi_key_mgmt() {
    local ssid="$1"
    local security
    security="$(nmcli -t -f SSID,SECURITY device wifi list 2>/dev/null \
        | awk -F: -v ssid="$ssid" '$1==ssid {print $2; exit}')"
    if printf '%s' "$security" | grep -q "WPA3" && ! printf '%s' "$security" | grep -q "WPA2"; then
        printf 'sae'
    else
        printf 'wpa-psk'
    fi
}

set_wired_dhcp() {
    local autoconnect="${1:-yes}" name type found=0
    while IFS=: read -r name type; do
        [ "$type" = "802-3-ethernet" ] || continue
        found=1
        nmcli connection modify "$name" \
            ipv4.method auto ipv4.addresses "" ipv4.gateway "" \
            connection.autoconnect "$autoconnect" || true
        if [ "$autoconnect" = "no" ]; then
            nmcli connection down "$name" >/dev/null 2>&1 || true
        fi
    done < <(nmcli -t -f NAME,TYPE connection show 2>/dev/null)
    [ "$found" -eq 1 ]
}

configure_wifi() {
    local ssid="$1"
    if [ -z "$WIFI_IF" ]; then
        echo "Error: no WiFi interface was found." >&2
        exit 1
    fi
    if [ -z "$ssid" ]; then
        echo "Error: WiFi name cannot be empty." >&2
        exit 1
    fi

    local password key_mgmt
    if ! password="$(wifi_password "$ssid")"; then
        exit 1
    fi
    key_mgmt="wpa-psk"
    if [ -n "$password" ]; then
        key_mgmt="$(wifi_key_mgmt "$ssid")"
    fi

    echo "[INFO] Saving base WiFi \"$ssid\" as $BASE_PROFILE (replaces any previous base WiFi)."
    nmcli connection delete "$BASE_PROFILE" >/dev/null 2>&1 || true
    nmcli connection add type wifi ifname "$WIFI_IF" con-name "$BASE_PROFILE" autoconnect yes ssid "$ssid" >/dev/null
    nmcli connection modify "$BASE_PROFILE" \
        connection.autoconnect yes \
        connection.autoconnect-priority 100 \
        ipv4.method auto ipv6.method auto \
        ipv4.ignore-auto-dns yes ipv4.dns "1.1.1.1 8.8.8.8" \
        802-11-wireless.powersave 2
    if [ -n "$password" ]; then
        nmcli connection modify "$BASE_PROFILE" wifi-sec.key-mgmt "$key_mgmt" wifi-sec.psk "$password"
    fi

    # One WiFi radio cannot host the hotspot and join the router at once.
    nmcli connection modify LuminaHub autoconnect no >/dev/null 2>&1 || true
    nmcli connection down LuminaHub >/dev/null 2>&1 || true
    systemctl disable --now lumina-hotspot.service >/dev/null 2>&1 || true

    write_mode wifi
    nmcli radio wifi on >/dev/null 2>&1 || true
    echo "[INFO] Connecting to \"$ssid\"..."
    if ! timeout 60 nmcli connection up "$BASE_PROFILE" >/dev/null; then
        echo "Error: could not connect to \"$ssid\". Check the password and signal, then re-run:" >&2
        echo "  sudo bash ./setup_uplink.sh --wifi \"$ssid\"" >&2
        echo "[INFO] Restoring the Lumina Hub hotspot because the base WiFi connection failed..." >&2
        if [ -x "$PYTHON" ]; then
            "$PYTHON" -m app.hub_events --category network --severity warning \
                --summary "Could not join WiFi \"$ssid\"; restoring local Lumina Hub hotspot" >/dev/null 2>&1 || true
        fi
        configure_hotspot || echo "[WARNING] Hotspot did not restore automatically; run: sudo bash ./setup_uplink.sh --hotspot" >&2
        # Keep trying to return to this WiFi from the hotspot watchdog.
        remember_wifi_retry "$ssid"
        exit 1
    fi

    local address=""
    local attempt
    for attempt in $(seq 1 20); do
        address="$(ip -4 -o addr show dev "$WIFI_IF" 2>/dev/null \
            | awk '$3=="inet" {split($4, parts, "/"); print parts[1]}' \
            | grep -v '^169\.254\.' | head -n 1 || true)"
        [ -n "$address" ] && break
        sleep 1
    done
    # Keep Ethernet ready as a faster uplink: when the hub is plugged into a
    # router LAN port, DHCP takes over and its lower route metric wins.
    # ponytail: a cable attached to a non-DHCP device retries every 45s until
    # unplugged; acceptable compared with losing wired speed whenever present.
    set_wired_dhcp yes || true
    clear_wifi_retry
    rm -f "$SCRIPT_DIR/data/wifi_uplink_retry_last" 2>/dev/null || true
    refresh_hub
    echo ""
    echo "[SUCCESS] Base WiFi \"$ssid\" is active."
    if [ -n "$address" ]; then
        echo "  Teacher portal on this WiFi/router: https://$address:8000"
        echo "  CA certificate (HTTP):              http://$address:8080/tls/hub-ca.crt"
    else
        echo "  No IPv4 address yet; check 'nmcli device status' and re-run this script."
    fi
    echo "  The boot screen now shows this address."
    announce_remote
}

configure_hotspot() {
    clear_wifi_retry
    rm -f "$SCRIPT_DIR/data/wifi_uplink_retry_last" 2>/dev/null || true
    write_mode hotspot
    if nmcli connection show "$BASE_PROFILE" >/dev/null 2>&1; then
        nmcli connection modify "$BASE_PROFILE" connection.autoconnect no >/dev/null 2>&1 || true
        nmcli connection down "$BASE_PROFILE" >/dev/null 2>&1 || true
    fi
    echo "[INFO] Restoring the Lumina Hub WiFi hotspot..."
    systemctl enable lumina-hotspot.service >/dev/null 2>&1 || true
    systemctl restart lumina-hotspot.service
    sleep 1
    if ! systemctl is-active --quiet lumina-hotspot.service; then
        echo "[ERROR] Hotspot service failed to start. Check: sudo journalctl -u lumina-hotspot -n 50" >&2
        exit 1
    fi
    refresh_hub
    echo "[SUCCESS] Hotspot mode is active (https://10.42.0.1:8000)."
    echo "  Ethernet uplink still works when the hub is plugged into the router."
    announce_remote
}

configure_ethernet() {
    if set_wired_dhcp; then
        echo "[INFO] Wired connections set to DHCP with autoconnect."
    else
        echo "[INFO] No wired connection profile exists yet; NetworkManager will create one with DHCP when a cable is plugged in."
    fi

    local eth_if eth_profile
    eth_if="$(nmcli -t -f DEVICE,TYPE device status 2>/dev/null \
        | awk -F: '$2=="ethernet" {print $1; exit}')"
    if [ -n "$eth_if" ]; then
        eth_profile="$(nmcli -t -f GENERAL.CONNECTION device show "$eth_if" 2>/dev/null \
            | cut -d: -f2- || true)"
        if [ -z "$eth_profile" ] || [ "$eth_profile" = "--" ]; then
            timeout 30 nmcli device connect "$eth_if" >/dev/null 2>&1 || true
        fi
    fi

    configure_hotspot
    echo "[INFO] Plug the hub into the router with an Ethernet cable to share the router's WiFi and internet."
    echo "  The router assigns an IP by DHCP; it is shown at boot and by: sudo bash ./show_hub_info.sh"
}

MODE=""
SSID=""
case "${1:-}" in
    "")
        MODE="interactive"
        ;;
    --wifi)
        MODE="wifi"
        SSID="${2:-}"
        if [ -z "$SSID" ]; then
            echo "Error: --wifi needs a WiFi name, for example: --wifi \"School WiFi\"" >&2
            exit 2
        fi
        ;;
    --wifi=*)
        MODE="wifi"
        SSID="${1#--wifi=}"
        ;;
    --ethernet)
        MODE="ethernet"
        ;;
    --hotspot)
        MODE="hotspot"
        ;;
    -h|--help)
        sed -n '2,15p' "${BASH_SOURCE[0]}"
        exit 0
        ;;
    *)
        echo "Error: unknown option: $1" >&2
        echo "Usage: sudo bash ./setup_uplink.sh [--wifi SSID | --ethernet | --hotspot]" >&2
        exit 2
        ;;
esac

if [ "$MODE" = "interactive" ]; then
    choose_wifi_interactive
fi

case "$MODE" in
    wifi)
        configure_wifi "$SSID"
        ;;
    hotspot)
        configure_hotspot
        ;;
    ethernet)
        configure_ethernet
        ;;
    *)
        echo "Error: unsupported mode: $MODE" >&2
        exit 2
        ;;
esac

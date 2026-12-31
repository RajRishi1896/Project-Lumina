#!/bin/bash
# Purpose: Watchdog for WiFi uplink mode plus automatic return to WiFi.
#          - In wifi mode, if no active WiFi connection returns within the
#            grace period, restore the local Lumina Hub hotspot and remember
#            the saved SSID for retry.
#          - In hotspot mode with a remembered SSID, periodically check if
#            that WiFi is reachable; when it is, reconnect to it (which lets
#            remote access resume automatically) and clear the retry state.
# Usage:   sudo bash ./wifi_uplink_fallback.sh [--grace SECONDS]
# Args:    --grace N: seconds to wait for a reconnect before falling back (20).
# Env:     LUMINA_WIFI_RETRY_BLIND_SECONDS=600: blind reconnect interval when
#          scanning cannot see the SSID while the hotspot is active.
# Idempotent: Yes; exits immediately when there is nothing to do.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")" && pwd)"
cd "$SCRIPT_DIR"

GRACE=20
if [ "${1:-}" = "--grace" ]; then
    GRACE="${2:-20}"
fi
BLIND_SECONDS="${LUMINA_WIFI_RETRY_BLIND_SECONDS:-600}"
MODE_FILE="$SCRIPT_DIR/data/uplink_mode"
RETRY_FILE="$SCRIPT_DIR/data/wifi_uplink_retry"
LAST_FILE="$SCRIPT_DIR/data/wifi_uplink_retry_last"
WIFI_IF="$(nmcli -t -f DEVICE,TYPE device 2>/dev/null | awk -F: '$2=="wifi" {print $1; exit}')"

PYTHON="$SCRIPT_DIR/venv/bin/python"
notify() {
    local severity="$1" summary="$2"
    if [ -x "$PYTHON" ]; then
        "$PYTHON" -m app.hub_events --category network --severity "$severity" \
            --summary "$summary" >/dev/null 2>&1 || true
    fi
}

wifi_connected() {
    nmcli -t -f TYPE,DEVICE connection show --active 2>/dev/null \
        | grep -q '^802-11-wireless:'
}

# Do not race an administrator's in-progress network switch.
switch_in_progress() {
    pgrep -f '[s]etup_uplink.sh' >/dev/null 2>&1
}

saved_wifi_ssid() {
    local ssid=""
    ssid="$(nmcli -g 802-11-wireless.ssid connection show LuminaBase 2>/dev/null || true)"
    if [ -z "$ssid" ]; then
        local profile=""
        while IFS= read -r profile; do
            [ -n "$profile" ] || continue
            [ "$profile" = "LuminaHub" ] && continue
            ssid="$(nmcli -g 802-11-wireless.ssid connection show "$profile" 2>/dev/null || true)"
            [ -n "$ssid" ] && break
        done < <(nmcli -t -f NAME,TYPE connection show 2>/dev/null \
            | awk -F: '$2=="802-11-wireless" && $1!="LuminaHub" {print $1}')
    fi
    printf '%s' "$ssid"
}

MODE=""
if [ -f "$MODE_FILE" ]; then
    MODE="$(tr -d '[:space:]' < "$MODE_FILE")"
fi

if [ "$MODE" = "wifi" ]; then
    waited=0
    while ! wifi_connected; do
        if switch_in_progress; then
            exit 0
        fi
        if [ "$waited" -ge "$GRACE" ]; then
            break
        fi
        sleep 5
        waited=$((waited + 5))
    done
    if wifi_connected; then
        exit 0
    fi

    SSID="$(saved_wifi_ssid)"
    notify warning "WiFi connection lost; falling back to local Lumina Hub hotspot"
    if bash "$SCRIPT_DIR/setup_uplink.sh" --hotspot; then
        if [ -n "$SSID" ]; then
            printf '%s\n' "$SSID" > "$RETRY_FILE"
        fi
        notify notice "Fell back to local Lumina Hub hotspot (SSID: Lumina Hub); will retry WiFi \"$SSID\""
    else
        notify error "WiFi fallback to local Lumina Hub hotspot failed"
        exit 1
    fi
    exit 0
fi

# Return to WiFi automatically when hotspot fallback is active for a saved SSID.
if [ "$MODE" != "hotspot" ] || [ ! -s "$RETRY_FILE" ]; then
    exit 0
fi
SSID="$(head -n 1 "$RETRY_FILE" | tr -d '\r\n')"
if [ -z "$SSID" ]; then
    exit 0
fi
if switch_in_progress; then
    exit 0
fi

visible=0
if [ -n "$WIFI_IF" ]; then
    nmcli device wifi rescan ifname "$WIFI_IF" >/dev/null 2>&1 || true
    sleep 2
    if nmcli -t -f SSID device wifi list ifname "$WIFI_IF" 2>/dev/null \
        | grep -Fxq "$SSID"; then
        visible=1
    fi
fi

NOW="$(date +%s)"
LAST=0
if [ -f "$LAST_FILE" ]; then
    LAST="$(cat "$LAST_FILE" 2>/dev/null || echo 0)"
fi
case "$LAST" in
    ''|*[!0-9]*) LAST=0 ;;
esac
if [ "$visible" != "1" ] && [ $((NOW - LAST)) -lt "$BLIND_SECONDS" ]; then
    exit 0
fi
printf '%s\n' "$NOW" > "$LAST_FILE"
if [ "$visible" = "1" ]; then
    notify notice "Saved WiFi \"$SSID\" is reachable again; reconnecting"
fi

if bash "$SCRIPT_DIR/setup_uplink.sh" --wifi "$SSID"; then
    rm -f "$RETRY_FILE" "$LAST_FILE"
    notify notice "Reconnected to WiFi \"$SSID\"; remote access resumed automatically"
else
    if [ "$visible" = "1" ]; then
        notify warning "Reconnect to WiFi \"$SSID\" failed; staying on hotspot and will retry"
    fi
fi

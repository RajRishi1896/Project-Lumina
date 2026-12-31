#!/bin/bash
# Purpose: Watchdog for WiFi uplink mode. If no active WiFi connection returns
#          within the grace period, restore the local Lumina Hub hotspot
#          automatically and record the fallback for admins.
# Usage:   sudo bash ./wifi_uplink_fallback.sh [--grace SECONDS]
# Args:    --grace N: seconds to wait for a reconnect before falling back (20).
# Idempotent: Yes; exits immediately in hotspot mode or when WiFi is connected.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")" && pwd)"
cd "$SCRIPT_DIR"

GRACE=20
if [ "${1:-}" = "--grace" ]; then
    GRACE="${2:-20}"
fi

MODE_FILE="$SCRIPT_DIR/data/uplink_mode"
if [ ! -f "$MODE_FILE" ] || [ "$(tr -d '[:space:]' < "$MODE_FILE")" != "wifi" ]; then
    exit 0
fi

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

notify warning "WiFi connection lost; falling back to local Lumina Hub hotspot"
if bash "$SCRIPT_DIR/setup_uplink.sh" --hotspot; then
    notify notice "Fell back to local Lumina Hub hotspot (SSID: Lumina Hub)"
else
    notify error "WiFi fallback to local Lumina Hub hotspot failed"
    exit 1
fi

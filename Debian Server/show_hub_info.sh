#!/bin/bash
# Purpose: Display the hub's current HTTPS addresses (hotspot and/or router network)
#          plus admin first-login details and certificate trust notes.
# Usage:   sudo bash ./show_hub_info.sh
# Args:    None.
# Idempotent: Yes, read-only.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PYTHON="$SCRIPT_DIR/venv/bin/python"
if [ ! -x "$PYTHON" ]; then
    PYTHON="python3"
fi
CA_FILE="$SCRIPT_DIR/data/tls/hub-ca.crt"

if ! "$PYTHON" "$SCRIPT_DIR/hub_network.py" --print; then
    echo "[WARNING] Could not read current hub addresses; run: sudo bash ./setup_hub.sh" >&2
fi

echo "Admin login:"
echo "  username: admin"
if [ -s "$SCRIPT_DIR/data/admin_bootstrap_password.txt" ]; then
    echo "  password: $(cat "$SCRIPT_DIR/data/admin_bootstrap_password.txt")"
    echo ""
    echo "  This is the setup password. Change it in Settings before students"
    echo "  arrive; the dashboard checklist links straight there. Changing it"
    echo "  deletes the file this line reads."
else
    echo "  password: the one you set yourself (setup password already replaced)"
fi
echo ""
echo "Student instructions:"
echo "  1. Connect to the Lumina Hub WiFi, or join the same WiFi/router as the hub."
echo "  2. Open the matching address shown above in the browser."
echo "  3. The app pins the hub CA on first contact."
echo ""
echo "Browser trust:"
echo "  Setup trusts the CA on this hub. Other devices must import the public"
echo "  certificate from a trusted channel before opening the HTTPS address."
echo "  Do not bypass a browser certificate warning."
echo "  Public CA file: $CA_FILE"
echo "  Download it over HTTP from port 8080: http://<hub-ip>:8080/tls/hub-ca.crt"
echo "  Never distribute the private key: data/tls/hub-ca.key"
echo ""

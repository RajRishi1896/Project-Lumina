#!/bin/bash
# Purpose: Display the hub's HTTPS address and a scannable QR code.
# Usage:   sudo bash ./show_hub_info.sh
# Args:    None.
# Idempotent: Yes, read-only.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
HUB_URL="https://10.42.0.1:8000"
CA_FILE="$SCRIPT_DIR/data/tls/hub-ca.crt"

echo ""
echo "======================================"
echo "  Lumina Hub: $HUB_URL"
echo "======================================"
echo ""

if command -v qrencode &>/dev/null; then
  echo "Scan this QR code to open the hub:"
  qrencode -t ANSIUTF8 "$HUB_URL" 2>/dev/null
else
  echo "Install qrencode to see a QR code:"
  echo "  sudo apt install qrencode"
fi

echo ""
echo "Student instructions:"
echo "  1. Connect to the Lumina Hub WiFi."
echo "  2. Open $HUB_URL in the browser."
echo "  3. The app pins the hub CA on first contact."
echo ""
echo "Browser trust:"
echo "  Setup trusts the CA on this hub. Other devices must import the public"
echo "  certificate from a trusted channel before opening the HTTPS address."
echo "  Do not bypass a browser certificate warning."
echo "  Public CA file: $CA_FILE"
echo "  Never distribute the private key: data/tls/hub-ca.key"
echo ""

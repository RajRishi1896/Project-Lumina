#!/bin/bash
# Purpose: Prints the Lumina Hub connection banner + QR code to the laptop console.
# Usage:   bash ./show_banner.sh
# Args:    None
# Idempotent: Yes, prints the current banner and QR code without modifying state.
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PYTHON="$SCRIPT_DIR/venv/bin/python"
if [ ! -x "$PYTHON" ]; then
    PYTHON="python3"
fi
exec "$PYTHON" "$SCRIPT_DIR/hub_network.py" --print

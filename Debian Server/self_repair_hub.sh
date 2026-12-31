#!/bin/bash
# Purpose: Boot-time hub health check and self-repair (missing directories,
#          corrupt SQLite database recovery from .recover or latest backup,
#          missing/invalid TLS material regeneration).
# Usage:   sudo bash ./self_repair_hub.sh [--root DIR]
# Args:    None normally; runs via lumina-self-repair.service on every boot.
# Idempotent: Yes; a healthy hub is left untouched and logs no repair event.
set -e
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"
PYTHON="$SCRIPT_DIR/venv/bin/python3"
if [ ! -x "$PYTHON" ]; then
    PYTHON="$SCRIPT_DIR/venv/bin/python"
fi
if [ ! -x "$PYTHON" ]; then
    PYTHON="python3"
fi
exec "$PYTHON" -m app.self_repair "$@"

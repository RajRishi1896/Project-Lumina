#!/bin/bash
# Purpose: Set a chosen password for the built-in admin and revoke its sessions.
# Usage:   sudo bash ./reset_admin.sh
# Args:    None.
# Idempotent: No; each run changes the password and revokes admin tokens.
# A DISABLED password is restored; the account must still have role admin.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

exec ./venv/bin/python3 -m app.admin_password_reset

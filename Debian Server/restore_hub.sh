#!/bin/bash
# Purpose: Restore the Lumina Hub from a backup created by backup_hub.sh.
# Usage:   sudo bash ./restore_hub.sh backups/20260716_020000_a1B2cD
# Replace the example with the exact path printed by backup_hub.sh.
# Args:    $1 = path to backup directory (required)
# Idempotent: No, overwrites existing data after a checked service stop.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
if [ -z "${1:-}" ]; then
    echo "Usage: sudo bash ./restore_hub.sh <backup_directory>"
    echo ""
    echo "Available backups:"
    ls -1d "$SCRIPT_DIR"/backups/*/ 2>/dev/null || echo "  (none)"
    exit 1
fi

BACKUP_DIR="$1"
if [[ "$BACKUP_DIR" != /* ]]; then
    BACKUP_DIR="$SCRIPT_DIR/$BACKUP_DIR"
fi
cd "$SCRIPT_DIR"

if [ ! -d "$BACKUP_DIR" ]; then
    echo "[ERROR] Backup directory not found: $BACKUP_DIR"
    exit 1
fi

echo "[WARNING] This will OVERWRITE current data with the backup."
echo "  Backup: $BACKUP_DIR"
ls -lh "$BACKUP_DIR/"
echo ""
echo "  Restores: database (accounts, progress, enrollments) and profile icons."
echo "  NOT restored: uploaded files; archived logs are not automatically restored."
echo ""
read -p "Type 'RESTORE' to confirm: " CONFIRM
if [ "$CONFIRM" != "RESTORE" ]; then
    echo "Aborted."
    exit 1
fi

# Validate the archive before the shell creates a missing data directory. The
# transaction helper validates it again before stopping the service.
if [ -f "$BACKUP_DIR/profile_icons.tar.gz" ]; then
    python3 "$SCRIPT_DIR/restore_profile_icons.py" \
        --validate-only "$BACKUP_DIR/profile_icons.tar.gz"
fi

# Restore available state in one service-quiescence transaction. The helper
# validates both inputs before stopping the service and retains rollback
# copies until the service has started successfully.
RESTORE_ARGS=(--service-unit lumina-hub.service)
HAS_RESTORE_DATA=0
if [ -f "$BACKUP_DIR/hub.db" ]; then
    echo "[INFO] Restoring database through SQLite online backup..."
    mkdir -p data
    RESTORE_ARGS=("$BACKUP_DIR/hub.db" "$SCRIPT_DIR/data/hub.db" "${RESTORE_ARGS[@]}")
    HAS_RESTORE_DATA=1
else
    echo "[WARNING] Backup has no hub.db; database was left unchanged."
fi

if [ -f "$BACKUP_DIR/profile_icons.tar.gz" ]; then
    RESTORE_ARGS+=(--profile-icons-archive "$BACKUP_DIR/profile_icons.tar.gz" --hub-root "$SCRIPT_DIR")
    HAS_RESTORE_DATA=1
fi

if [ "$HAS_RESTORE_DATA" -eq 1 ]; then
    python3 "$SCRIPT_DIR/restore_database.py" "${RESTORE_ARGS[@]}"
fi

echo ""
echo "========================================="
echo "  Restore complete from: $BACKUP_DIR"
echo ""
echo "  NOTE: Uploaded files (PDFs, videos, quizzes) were NOT backed up."
echo "  Archived log files are not automatically restored."
echo "  Re-upload files from the original source via the teacher dashboard."
echo "  The database knows what files existed (titles, metadata) but the"
echo "  actual files must be re-uploaded."
echo "========================================="

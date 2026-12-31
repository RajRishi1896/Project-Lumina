#!/bin/bash
# Purpose: Backup the Lumina Hub database and critical small data.
# Usage:   sudo bash ./backup_hub.sh [DEST_DIR]
# Args:    $1 = optional destination directory (default: <hub>/backups).
# Idempotent: Yes, creates timestamped backup directory each run.
#            A mounted external drive path can be passed as DEST_DIR.
# Note:    Uploads (PDFs, videos, ZIM archives) are NOT backed up.
#          They are large and can be re-uploaded by teachers.
#          The database, profile icons, and small logs are backed up.
set -e
umask 077
SCRIPT_PATH="$(readlink -f -- "${BASH_SOURCE[0]}")"
HUB_DIR="$(dirname -- "$SCRIPT_PATH")"
cd "$HUB_DIR"

if ! command -v sqlite3 >/dev/null 2>&1; then
    echo "[ERROR] sqlite3 CLI is required to create and verify backups." >&2
    exit 1
fi

TIMESTAMP=$(date +%Y%m%d_%H%M%S)
if [ "$#" -gt 0 ] && [ -n "${1:-}" ]; then
    BACKUP_ROOT="$1"
else
    BACKUP_ROOT="$HUB_DIR/backups"
fi
if ! mkdir -p -- "$BACKUP_ROOT" 2>/dev/null; then
    echo "[ERROR] Could not create backup destination: $BACKUP_ROOT" >&2
    exit 1
fi
if [ ! -d "$BACKUP_ROOT" ] || [ ! -w "$BACKUP_ROOT" ]; then
    echo "[ERROR] Backup destination is not a writable directory: $BACKUP_ROOT" >&2
    exit 1
fi
if [ "$BACKUP_ROOT" = "$HUB_DIR/backups" ]; then
    chmod 700 "$BACKUP_ROOT" 2>/dev/null || true
fi
if ! BACKUP_DIR=$(mktemp -d "$BACKUP_ROOT/${TIMESTAMP}_XXXXXX"); then
    echo "[ERROR] Could not create a backup folder in $BACKUP_ROOT" >&2
    exit 1
fi
chmod 700 "$BACKUP_DIR" 2>/dev/null || true

echo "[INFO] Starting backup to $BACKUP_DIR ..."

# 1. Database (WAL-safe snapshot)
echo "[INFO] Backing up database..."
if [ -f "$HUB_DIR/data/hub.db" ]; then
    BACKUP_DB_SQL=${BACKUP_DIR//\'/\'\'}/hub.db
    if ! sqlite3 "$HUB_DIR/data/hub.db" ".backup '$BACKUP_DB_SQL'"; then
        echo "[ERROR] SQLite could not create $BACKUP_DIR/hub.db" >&2
        exit 1
    fi
    DB_SIZE=$(du -h "$BACKUP_DIR/hub.db" | cut -f1)
    echo "  -> hub.db backed up ($DB_SIZE)"
else
    echo "  -> hub.db not found, skipping"
fi

# 2. Logs
cp "$HUB_DIR/data/hub.log" "$BACKUP_DIR/" 2>/dev/null || true
cp "$HUB_DIR/data/admin_actions.log" "$BACKUP_DIR/" 2>/dev/null || true

# 3. Profile icons (one small image per student)
if [ -d "$HUB_DIR/profile_icons" ] && [ "$(ls -A "$HUB_DIR/profile_icons" 2>/dev/null)" ]; then
    tar -czf "$BACKUP_DIR/profile_icons.tar.gz" -C "$HUB_DIR" profile_icons/
    echo "  -> profile_icons.tar.gz ($(du -h "$BACKUP_DIR/profile_icons.tar.gz" | cut -f1))"
fi

# 5. Verify backup integrity
if [ -f "$BACKUP_DIR/hub.db" ]; then
    echo "[INFO] Verifying backup integrity..."
    TMP_DB=$(mktemp "${TMPDIR:-/tmp}/lumina_verify_XXXXXX.db")
    trap 'rm -f "$TMP_DB"' EXIT
    if ! cp "$BACKUP_DIR/hub.db" "$TMP_DB"; then
        echo "[ERROR] Could not prepare the backup for integrity verification." >&2
        exit 1
    fi

    if ! INTEGRITY=$(sqlite3 "$TMP_DB" "PRAGMA integrity_check;" 2>&1); then
        echo "[ERROR] SQLite integrity check could not run: $INTEGRITY" >&2
        exit 1
    fi
    if [ "$INTEGRITY" = "ok" ]; then
        echo "  -> Integrity check: PASS"
    else
        echo "  -> Integrity check: FAIL ($INTEGRITY)"
        exit 1
    fi

    for TABLE in users sessions resources subjects grades courses course_progress quiz_attempts; do
        if COUNT=$(sqlite3 "$TMP_DB" "SELECT COUNT(*) FROM $TABLE;" 2>&1); then
            echo "  -> $TABLE: $COUNT rows"
        else
            echo "[WARNING] Could not verify row count for $TABLE: $COUNT" >&2
            echo "  -> $TABLE: ? rows"
        fi
    done

    echo "  -> Verification complete"
fi

# Summary
echo ""
echo "========================================="
echo "  Backup complete: $BACKUP_DIR"
ls -lh "$BACKUP_DIR/"
echo ""
echo "  Backup includes: accounts, progress, enrollments, resources metadata,"
echo "            profile icons, logs."
echo "  Archived logs are not automatically restored."
echo "  NOT backed up: uploaded PDFs/videos/ZIM (re-upload from source)."
echo "  To restore: sudo bash \"$HUB_DIR/restore_hub.sh\" \"$BACKUP_DIR\""
echo "========================================="

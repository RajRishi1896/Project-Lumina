#!/bin/bash
# Purpose: Disk headroom tuning for the volume hosting the Lumina Hub on
#          repurposed hard-disk laptops: remount the hosting filesystem
#          noatime, raise sequential readahead to 2 MiB, and never block the
#          hub if any part fails (the hub boots with or without this).
# Usage:   Run by lumina-disk-tune.service on every boot, and inline by
#          setup_hub.sh right after provisioning. Can also be run by hand.
# Args:    Optional install root; defaults to the directory holding this file.
# Idempotent: Yes; device and mount point are re-resolved on every invocation.
set -u

HUB_ROOT="$(readlink -f -- "${1:-$(dirname -- "$(readlink -f -- "${BASH_SOURCE[0]}")")}")"

# findmnt resolves the mount that actually holds the install root on the
# live system, so kernel or device renames across reboots can never stale
# this out the way a provisioning-time device path could.
mount_info="$(findmnt --kernel --noheadings --target "$HUB_ROOT" 2>/dev/null)"
MOUNT_POINT="$(printf '%s\n' "$mount_info" | awk '{print $2}')"
BLOCK_DEVICE="$(printf '%s\n' "$mount_info" | awk '{print $1}')"

if [ -z "$MOUNT_POINT" ]; then
    echo "tune_disk: no mount point below $HUB_ROOT; nothing to tune" >&2
    exit 0
fi

# noatime drops the residual one access-time write per file per day that
# Debian's relatime default still allows. Small, but free on a platter.
if mount -o remount,noatime "$MOUNT_POINT" 2>/dev/null; then
    echo "tune_disk: remounted $MOUNT_POINT noatime"
else
    echo "tune_disk: remount failed for $MOUNT_POINT (read-only or restricted)" >&2
fi

# 4096 x 512-byte sectors = 2 MiB readahead: students stream whole lessons
# sequentially, so one large window replaces many small cold reads.
if [ -b "$BLOCK_DEVICE" ]; then
    if blockdev --setra 4096 "$BLOCK_DEVICE" 2>/dev/null; then
        echo "tune_disk: readahead raised to 2 MiB on $BLOCK_DEVICE"
    else
        echo "tune_disk: blockdev rejected $BLOCK_DEVICE" >&2
    fi
else
    echo "tune_disk: $BLOCK_DEVICE is not a bare block device; skipping readahead" >&2
fi

exit 0

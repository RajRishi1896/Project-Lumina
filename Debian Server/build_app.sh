#!/bin/bash
# Purpose: Build the EduMesh Android release APK and place it in uploads/EduMesh.apk
#          when this machine has the app source, Flutter/Android SDK, and release
#          signing config. Otherwise keep any existing APK and explain how to
#          supply one from a build machine.
# Usage:   sudo bash ./build_app.sh   (setup_hub.sh calls this automatically)
# Env:     LUMINA_BUILD_APP=0 skips; LUMINA_APP_DIR points at EduMesh-Android;
#          FLUTTER_BIN overrides the flutter executable.
# Args:    None.
# Idempotent: Yes; rebuilds in place and atomically replaces uploads/EduMesh.apk.
set -uo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR" || exit 1
UPLOADS="$SCRIPT_DIR/uploads"
mkdir -p "$UPLOADS"

if [ "${LUMINA_BUILD_APP:-auto}" = "0" ]; then
    echo "[INFO] App build skipped (LUMINA_BUILD_APP=0)."
    exit 0
fi

APP_DIR="${LUMINA_APP_DIR:-}"
if [ -z "$APP_DIR" ]; then
    for candidate in "$SCRIPT_DIR/../EduMesh-Android" "$SCRIPT_DIR/EduMesh-Android"; do
        if [ -f "$candidate/pubspec.yaml" ]; then
            APP_DIR="$(cd -- "$candidate" && pwd)"
            break
        fi
    done
fi
if [ -z "$APP_DIR" ] || [ ! -f "$APP_DIR/pubspec.yaml" ]; then
    if [ -f "$UPLOADS/EduMesh.apk" ]; then
        echo "[INFO] App source not present; keeping existing uploads/EduMesh.apk."
    else
        echo "[WARNING] App source not present and uploads/EduMesh.apk is missing."
        echo "          Copy a built APK to uploads/EduMesh.apk or set LUMINA_APP_DIR."
    fi
    exit 0
fi

FLUTTER="${FLUTTER_BIN:-$(command -v flutter || true)}"
if [ -z "$FLUTTER" ] && [ -n "${SUDO_USER:-}" ]; then
    user_home="$(getent passwd "$SUDO_USER" | cut -d: -f6)"
    if [ -x "$user_home/develop/flutter/bin/flutter" ]; then
        FLUTTER="$user_home/develop/flutter/bin/flutter"
    fi
fi
if [ -z "$FLUTTER" ] || [ ! -x "$FLUTTER" ]; then
    if [ -f "$UPLOADS/EduMesh.apk" ]; then
        echo "[INFO] Flutter SDK not found; keeping existing uploads/EduMesh.apk."
    else
        echo "[WARNING] Flutter SDK not found and uploads/EduMesh.apk is missing."
        echo "          Build on a dev machine, then copy the APK to uploads/EduMesh.apk."
    fi
    exit 0
fi

if [ ! -f "$APP_DIR/android/key.properties" ]; then
    echo "[WARNING] Android release signing is not configured (android/key.properties)."
    echo "          See EduMesh-Android/android/key.properties.example; keeping existing APK."
    exit 0
fi

echo "[INFO] Building EduMesh Android release APK..."
if (cd "$APP_DIR" && "$FLUTTER" build apk --release --target-platform android-arm,android-arm64); then
    BUILT="$APP_DIR/build/app/outputs/flutter-apk/app-release.apk"
    if [ -f "$BUILT" ]; then
        cp "$BUILT" "$UPLOADS/EduMesh.apk.tmp"
        chmod 664 "$UPLOADS/EduMesh.apk.tmp"
        mv -f "$UPLOADS/EduMesh.apk.tmp" "$UPLOADS/EduMesh.apk"
        echo "[INFO] Built app installed at uploads/EduMesh.apk"
        exit 0
    fi
fi
echo "[WARNING] App build failed; keeping existing uploads/EduMesh.apk." >&2
exit 1

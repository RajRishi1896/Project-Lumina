#!/usr/bin/env bash
# Purpose: Enable opt-in remote access by deploying the rendezvous Worker and configuring the hub service.
# Usage:   sudo bash ./setup_remote.sh
# Args:    None. Respects LUMINA_RENDEZVOUS_URL and CLOUDFLARE_API_TOKEN when set.
# Idempotent: Yes; reuses existing Worker, KV namespace, secret, and systemd drop-in.
set -euo pipefail

if [ "${EUID:-$(id -u)}" -ne 0 ]; then
    echo "Error: run this script as root: sudo bash ./setup_remote.sh" >&2
    exit 1
fi

HUB_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
cd "$HUB_DIR"

if ! command -v cloudflared >/dev/null 2>&1; then
    echo "Error: cloudflared is not installed. Run sudo bash ./setup_hub.sh first." >&2
    exit 1
fi

if [ -x "$HUB_DIR/venv/bin/python" ]; then
    PYTHON="$HUB_DIR/venv/bin/python"
else
    PYTHON="python3"
fi

IDENTITY_LINES="$("$PYTHON" -c "from app.remote import identity; d=identity.load(); print(d['publish_secret']); print(d['school_id'])")"
PUBLISH_SECRET="$(printf '%s\n' "$IDENTITY_LINES" | sed -n '1p')"
SCHOOL_ID="$(printf '%s\n' "$IDENTITY_LINES" | sed -n '2p')"
if [ -z "$PUBLISH_SECRET" ] || [ -z "$SCHOOL_ID" ]; then
    echo "Error: could not read the hub identity from data/remote_identity.json." >&2
    exit 1
fi

RENDEZVOUS_URL="${LUMINA_RENDEZVOUS_URL:-}"
RENDEZVOUS_URL="$(printf '%s' "$RENDEZVOUS_URL" | sed 's/^[[:space:]]*//; s/[[:space:]]*$//')"

if [ -n "$RENDEZVOUS_URL" ]; then
    RENDEZVOUS_URL="${RENDEZVOUS_URL%/}"
else
    WORKER_DIR="$HUB_DIR/../cloudflare-worker"
    if [ ! -d "$WORKER_DIR" ]; then
        echo "Error: cloudflare-worker directory not found at $WORKER_DIR" >&2
        exit 1
    fi
    WORKER_DIR="$(cd -- "$WORKER_DIR" && pwd)"

    if ! command -v wrangler >/dev/null 2>&1; then
        if ! command -v npm >/dev/null 2>&1; then
            echo "Installing Node.js and npm..."
            if ! (apt-get update && apt-get install -y nodejs npm); then
                echo "Error: could not install nodejs and npm." >&2
                exit 1
            fi
        fi
        echo "Installing wrangler..."
        if ! npm install --global wrangler; then
            echo "Error: could not install wrangler." >&2
            exit 1
        fi
        hash -r
    fi

    if [ -z "${CLOUDFLARE_API_TOKEN:-}" ]; then
        if ! wrangler whoami >/dev/null 2>&1; then
            echo ""
            echo "[INFO] Cloudflare login required (one time)."
            echo "  Wrangler prints an authorization link below. Open it in a browser"
            echo "  and approve access for Project Lumina."
            if [ -z "${DISPLAY:-}" ] && [ -z "${WAYLAND_DISPLAY:-}" ]; then
                echo "  This host has no desktop browser. The link's callback returns to"
                echo "  localhost:8976 on the computer that opens it, so first forward"
                echo "  that port from your computer to this hub:"
                echo "    ssh -N -L 8976:127.0.0.1:8976 ${SUDO_USER:-$USER}@<this-hub-ip>"
                echo "  Then open the link on that computer."
            fi
            echo ""
            if ! wrangler login; then
                echo "Error: wrangler login failed." >&2
                exit 1
            fi
        fi
    fi

    cd "$WORKER_DIR"
    if grep -q 'REPLACE_WITH_KV_NAMESPACE_ID' wrangler.toml \
        || grep -Eq "^[[:space:]]*id[[:space:]]*=[[:space:]]*(\"\"|'')[[:space:]]*$" wrangler.toml; then
        echo "Creating Cloudflare KV namespace LUMINA_KV..."
        if ! KV_OUT="$(wrangler kv namespace create LUMINA_KV 2>&1)"; then
            printf '%s\n' "$KV_OUT" >&2
            echo "Error: wrangler kv namespace create failed." >&2
            exit 1
        fi
        KV_ID="$(printf '%s\n' "$KV_OUT" | python3 -c '
import re
import sys

text = sys.stdin.read()
match = (
    re.search(r"\"id\"\s*:\s*\"([A-Za-z0-9_-]+)\"", text)
    or re.search(r"id\s*=\s*\"([A-Za-z0-9_-]+)\"", text)
)
print(match.group(1) if match else "")
')"
        if [ -z "$KV_ID" ]; then
            printf '%s\n' "$KV_OUT" >&2
            echo "Error: could not parse the KV namespace id from wrangler output." >&2
            exit 1
        fi
        python3 - "$WORKER_DIR/wrangler.toml" "$KV_ID" <<'PY'
import re
import sys

path, kv_id = sys.argv[1], sys.argv[2]
with open(path, encoding="utf-8") as handle:
    text = handle.read()
updated, count = re.subn(
    r'(?m)^([ \t]*id[ \t]*=[ \t]*")([^"]*)(")',
    lambda match: match.group(1) + kv_id + match.group(3),
    text,
    count=1,
)
if count == 0:
    sys.exit('Error: could not find an id = "..." line in wrangler.toml')
with open(path, "w", encoding="utf-8") as handle:
    handle.write(updated)
PY
    fi

    echo "Uploading PUBLISH_SECRET to the Worker..."
    if ! SECRET_OUT="$(printf '%s' "$PUBLISH_SECRET" | wrangler secret put PUBLISH_SECRET 2>&1)"; then
        printf '%s\n' "$SECRET_OUT" >&2
        echo "Error: wrangler secret put PUBLISH_SECRET failed." >&2
        exit 1
    fi

    echo "Deploying rendezvous Worker..."
    if ! DEPLOY_OUT="$(wrangler deploy 2>&1)"; then
        printf '%s\n' "$DEPLOY_OUT" >&2
        echo "Error: wrangler deploy failed." >&2
        exit 1
    fi
    RENDEZVOUS_URL="$(printf '%s\n' "$DEPLOY_OUT" | grep -Eo 'https://[A-Za-z0-9.-]+\.workers\.dev' | head -n 1 || true)"
    if [ -z "$RENDEZVOUS_URL" ]; then
        printf '%s\n' "$DEPLOY_OUT" >&2
        echo "Error: could not find a workers.dev URL in wrangler deploy output." >&2
        exit 1
    fi
fi

DROPIN_DIR="/etc/systemd/system/lumina-hub.service.d"
mkdir -p "$DROPIN_DIR"
cat > "$DROPIN_DIR/remote.conf" <<EOF
[Service]
Environment=LUMINA_RENDEZVOUS_URL=$RENDEZVOUS_URL
Environment=LUMINA_REMOTE_AUTO_ENABLE=1
EOF
systemctl daemon-reload
systemctl restart lumina-hub

CA_CERT="$HUB_DIR/data/tls/hub-ca.crt"
STATUS=""
READY=0
for _ in $(seq 1 30); do
    STATUS="$(curl -fsS --max-time 3 --cacert "$CA_CERT" https://127.0.0.1:8000/remote/status 2>/dev/null || true)"
    if printf '%s' "$STATUS" | python3 -c '
import json
import sys

try:
    status = json.load(sys.stdin)
except ValueError:
    sys.exit(1)
ready = (
    status.get("enabled") is True
    and status.get("rendezvous_configured") is True
    and bool(status.get("tunnel_url"))
)
sys.exit(0 if ready else 1)
'; then
        READY=1
        break
    fi
    sleep 2
done

if [ "$READY" -ne 1 ]; then
    echo "Error: remote access did not become ready within 60 seconds." >&2
    echo "Last /remote/status response: ${STATUS:-<none>}" >&2
    echo "Check: sudo systemctl status lumina-hub && sudo journalctl -u lumina-hub -n 50 --no-pager" >&2
    exit 1
fi

TUNNEL_URL="$(printf '%s' "$STATUS" | python3 -c 'import json, sys; print(json.load(sys.stdin).get("tunnel_url") or "")')"
cat <<EOF

Remote access is ready.
  School ID:   $SCHOOL_ID
  Tunnel URL:  $TUNNEL_URL
  Rendezvous:  $RENDEZVOUS_URL

Logged-in devices on the school WiFi pair automatically. Manual pairing codes remain available.
EOF

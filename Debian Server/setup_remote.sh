#!/usr/bin/env bash
# Purpose: Enable opt-in remote access by deploying the rendezvous Worker and configuring the hub service.
# Usage:   sudo bash ./setup_remote.sh
# Args:    None. Respects LUMINA_RENDEZVOUS_URL, LUMINA_WORKER_DIR,
#          CLOUDFLARE_API_TOKEN, and CLOUDFLARE_ACCOUNT_ID when set.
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
    WORKER_DIR="${LUMINA_WORKER_DIR:-}"
    if [ -z "$WORKER_DIR" ]; then
        for candidate in "$HUB_DIR/cloudflare-worker" "$HUB_DIR/../cloudflare-worker"; do
            if [ -f "$candidate/wrangler.toml" ]; then
                WORKER_DIR="$candidate"
                break
            fi
        done
    fi
    if [ -z "$WORKER_DIR" ] || [ ! -d "$WORKER_DIR" ]; then
        echo "Error: cloudflare-worker directory was not found." >&2
        echo "  Looked in: $HUB_DIR/cloudflare-worker and $HUB_DIR/../cloudflare-worker" >&2
        echo "  Copy the repo's cloudflare-worker folder into the hub directory," >&2
        echo "  set LUMINA_WORKER_DIR, or pass LUMINA_RENDEZVOUS_URL to reuse a deployed Worker." >&2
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

    WORKER_SRC_DIR="$WORKER_DIR"
    DEPLOY_DIR="$HUB_DIR/data/cloudflare-worker-deploy"
    KV_ID_FILE="$HUB_DIR/data/worker_kv_id"
    mkdir -p "$HUB_DIR/data"
    rm -rf "$DEPLOY_DIR"
    mkdir -p "$DEPLOY_DIR"
    cp -R "$WORKER_SRC_DIR/." "$DEPLOY_DIR/"

    # Keep the KV namespace id in gitignored data/ instead of editing the
    # tracked wrangler.toml template; deploy from a local copy under data/.
    KV_ID="$(python3 - "$WORKER_SRC_DIR/wrangler.toml" <<'PY'
import re
import sys

with open(sys.argv[1], encoding="utf-8") as handle:
    text = handle.read()
match = re.search(r'(?m)^[ \t]*id[ \t]*=[ \t]*"([^"]*)"', text)
kv_id = match.group(1) if match else ""
print("" if kv_id in ("", "REPLACE_WITH_KV_NAMESPACE_ID") else kv_id)
PY
)"
    if [ -z "$KV_ID" ] && [ -s "$KV_ID_FILE" ]; then
        KV_ID="$(tr -d '[:space:]' < "$KV_ID_FILE")"
    fi
    if [ -z "$KV_ID" ]; then
        echo "Creating Cloudflare KV namespace LUMINA_KV..."
        if ! KV_OUT="$(cd "$WORKER_SRC_DIR" && wrangler kv namespace create LUMINA_KV 2>&1)"; then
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
        ( umask 077; printf '%s\n' "$KV_ID" > "$KV_ID_FILE" )
    fi

    python3 - "$DEPLOY_DIR/wrangler.toml" "$KV_ID" <<'PY'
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

    cd "$DEPLOY_DIR"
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

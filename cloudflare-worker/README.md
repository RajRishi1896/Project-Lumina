# Lumina rendezvous Worker

Quick Tunnel URLs change on every hub restart. This Worker keeps a stable
`workers.dev` lookup so a paired student device can find the hub's current
address without re-pairing.

## Deploy once

`sudo bash ./setup_remote.sh` from `Debian Server/` automates the steps below:
it installs `wrangler` if needed, logs in, creates the KV namespace, stores its
id in the hub's gitignored `data/worker_kv_id`, uploads `PUBLISH_SECRET`,
deploys the Worker from a local copy under `data/`, and configures the hub's
systemd drop-in. The tracked `wrangler.toml` keeps its placeholder. The manual
steps remain available:

```bash
cd cloudflare-worker
npm install --global wrangler        # 4.36 or later for the rate-limit binding
wrangler login
wrangler kv namespace create LUMINA_KV
# Paste the printed id into wrangler.toml.

# Read publish_secret from the hub's data/remote_identity.json. If the file
# does not exist yet, call GET /remote/status once; the hub creates it then.
wrangler secret put PUBLISH_SECRET
wrangler deploy
```

Note the printed `https://lumina-rendezvous.<subdomain>.workers.dev` URL.

## Configure the hub

Add the URL to the systemd unit (or a root-owned environment file) and restart:

```bash
sudo systemctl edit lumina-hub
# [Service]
# Environment=LUMINA_RENDEZVOUS_URL=https://lumina-rendezvous.<subdomain>.workers.dev
sudo systemctl restart lumina-hub
```

`data/remote_identity.json` is created on first use (for example by a
`GET /remote/status` call) with mode 0600. Its `publish_secret` must match the
Worker secret. Rotating the file changes the school ID and invalidates paired
devices.

## API

- `GET /resolve/<school_id>` returns the current record plus a `proxy_url`
  pointing at this Worker's stable origin, or 404 after ten minutes without a
  publish. Successful answers are edge-cached for 30 seconds; publish and
  delete purge that cache, so a new tunnel URL is visible at once. Clients
  prefer `proxy_url` because it works before Cloudflare publishes the new
  trycloudflare.com hostname.
- `PUT /publish/<school_id>` with `Authorization: Bearer <PUBLISH_SECRET>`
  stores the record for ten minutes.
- `DELETE /publish/<school_id>` removes it immediately.
- `GET /health` returns `{"ok": true}`.
- Any other path is reverse-proxied to the current published tunnel URL, so the
  Worker root is a stable public origin for the hub across restarts and tunnel
  hostname changes. It returns 503 JSON when no live hub record exists.

Only `https://*.trycloudflare.com` tunnel URLs are accepted, so the Worker
cannot be turned into an open redirect to arbitrary hosts.

## Abuse limits

`/resolve` is public by design: a device that is not paired yet has to find the
hub. Two layers keep a flood cheap:

- The `RESOLVE_LIMITER` binding in `wrangler.toml` allows 60 requests per
  minute per client IP. It is enforced by Cloudflare's edge and does not write
  to KV. The count is approximate and applies per Cloudflare location, not
  globally. Remove the `[[ratelimits]]` block only if your account cannot
  create the binding; the endpoint still works, just unmetered.
- Successful answers are edge-cached for 30 seconds, so a relaunch loop costs
  one KV read per half minute instead of one per request.

For defense in depth, a Cloudflare dashboard rate-limiting rule on
`workers.dev` `/resolve/*` also protects the Worker before a request reaches
it. The Worker itself cannot meter per-IP traffic without a binding or a KV row
per request, and a KV row per request would burn the same quota it is meant to
protect.

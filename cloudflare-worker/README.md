# Lumina rendezvous Worker

Quick Tunnel URLs change on every hub restart. This Worker keeps a stable
`workers.dev` lookup so a paired student device can find the hub's current
address without re-pairing.

## Deploy once

```bash
cd cloudflare-worker
npm install --global wrangler
wrangler login
wrangler kv namespace create LUMINA_KV
# Paste the printed id into wrangler.toml.

# Copy publish_secret from the hub's data/remote_identity.json.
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

`data/remote_identity.json` is created on first boot with mode 0600. Its
`publish_secret` must match the Worker secret. Rotating the file changes the
school ID and invalidates paired devices.

## API

- `GET /resolve/<school_id>` returns the current record, or 404 after ten
  minutes without a publish. Successful answers are edge-cached for 30 seconds;
  publish and delete purge that cache, so a new tunnel URL is visible at once.
- `PUT /publish/<school_id>` with `Authorization: Bearer <PUBLISH_SECRET>`
  stores the record for ten minutes.
- `DELETE /publish/<school_id>` removes it immediately.
- `GET /health` returns `{"ok": true}`.

Only `https://*.trycloudflare.com` tunnel URLs are accepted, so the Worker
cannot be turned into an open redirect to arbitrary hosts.

## Abuse limits

`/resolve` is public by design: a device that is not paired yet has to find the
hub. The edge cache absorbs retry storms, but a deliberate flood still costs KV
reads, and the free tier has a daily read quota. Add a Cloudflare rate-limiting
rule for `workers.dev` (for example 60 requests per minute per IP on
`/resolve/*`) in the dashboard. That limit lives in Cloudflare's edge, so it
protects the Worker before a request reaches it; the Worker itself cannot meter
per-IP traffic without writing a KV row per request.

# ADR-008: Hub TLS with a split captive-portal listener

## Context

The hub serves every route — API, Flutter client, teacher dashboard — over plaintext
HTTP on port 8000. There is no TLS anywhere in the repo: no certificate, no
`ssl_keyfile`, no reverse proxy. Every password a teacher or student types crosses the
hotspot in cleartext.

The hotspot is WPA2-PSK with a published password, so any student who joins can run a
packet capture and read every credential.

TLS could not simply be switched on, because the captive portal depends on plaintext
HTTP. `hotspot_http.py` installs an iptables REDIRECT of *all* inbound port 80 to port
8000, and the Android/iOS/Windows captive-portal probes are plaintext HTTP requests to
port 80. Terminating TLS on 8000 would break those probes: the phone would fail the
probe, conclude there is no internet, and fall back to cellular.

## Decision

Split the listener by purpose.

- **Port 8000 becomes HTTPS.** The full application: API, Flutter client, teacher
  dashboard. `main.py` passes `ssl_keyfile`/`ssl_certfile` to uvicorn.
- **New port 8080 serves plaintext, captive-portal probes only.** Four endpoints:
  `/generate_204` (204), `/connecttest.txt`, `/ncsi.txt`, `/hotspot-detect.html`.
  Every other path 302-redirects to the HTTPS port. It does not import `app.api`, so no
  authenticated route is reachable over plaintext.
- **`hotspot_http.py` retargets** the port 80 redirect from 8000 to 8080.
- **`scripts/make_hub_cert.py`** generates a local CA and a leaf certificate signed by
  it, idempotently, into `data/tls/`. The leaf carries SANs for `lumina.hub`,
  `localhost`, `127.0.0.1`, `10.42.0.1` and the detected LAN IP.
- **`setup_hub.sh` installs the CA** into the hub's OS trust store
  (`/usr/local/share/ca-certificates` + `update-ca-certificates`), non-fatally, and
  opens 8080 in UFW next to the existing 8000 rule.
- **CORS** gains `https://` origins alongside the existing `http://` ones.

Both modes remain reachable: when no certificate exists, `main.py` falls back to
today's plaintext-only behaviour so development on a non-Debian machine and the test
harness keep working.

## Consequences

Positive:

- Passwords, session tokens and dashboard traffic are encrypted on the wire.
- Captive-portal detection keeps working, so phones stay on the hotspot.
- The hub's own browser trusts the certificate with no warning, because the CA is in
  its OS trust store.
- An admin viewing the API docs or the dashboard on the hub machine sees no warning.

Negative and accepted:

- **A self-signed certificate does not stop an active man-in-the-middle.** It stops
  passive sniffing, which is the realistic threat in a classroom, but an attacker who
  can already join the WPA2 hotspot and intercept the handshake is not stopped by this.
  Recorded honestly in the README rather than implied away.
- **The Flutter client trusts the hub on first use.** The APK is prebuilt and
  deployed to many hubs; bundling a per-hub CA would mean shipping a CA private
  key in a public repository. The client therefore fetches `hub-ca.crt` from the
  plaintext probe port on first contact, stores it in secure storage, and builds
  a `SecurityContext` from it, so the chain and hostname are validated on every
  later request. A hub whose certificate changes is reported, never trusted
  silently. `badCertificateCallback` would have encrypted without
  authenticating and is not used. The trust window is that single plaintext
  fetch; distributing the CA with the APK closes it.
- **Teachers on a device other than the hub see a one-time browser warning.** They must
  either import `data/tls/hub-ca.crt` into their own trust store or click through.
- **Certificate rotation is manual.** `make_hub_cert.py --force` regenerates; existing
  Flutter installs will reject the new certificate until they are reinstalled.
- Two ports instead of one, and a second ASGI app that must be kept minimal — a future
  change that mounts the full app on 8080 would silently reintroduce plaintext auth.

## Alternatives considered

**Put TLS behind nginx or Caddy.** Rejected: adds a system package and a second
failure mode to a provisioning script that must work offline on a repurposed laptop.
uvicorn terminates TLS natively.

**Terminate TLS on 8000 and drop the captive-portal probes.** Rejected: phones would
leave the hotspot for cellular, which breaks the product.

**Leave traffic plaintext and rotate the published hotspot and admin passwords.**
Cheaper, and it closes a real hole, but it does not stop a student who legitimately
knows the hotspot password from sniffing a classmate's teacher login.

**Ship a CA private key inside the APK.** Rejected outright: it is a public repository.

## Status

Accepted
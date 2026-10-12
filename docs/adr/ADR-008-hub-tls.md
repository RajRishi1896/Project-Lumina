# ADR-008: Hub TLS with a split captive-portal listener

## Context

Passwords and session tokens previously crossed the shared hotspot over HTTP.
The application needs HTTPS while operating-system connectivity probes still
require plain HTTP.

## Decision

- Serve the full application over HTTPS on port 8000 using Uvicorn's native TLS.
- Keep port 8080 limited to four connectivity probes and the public CA at
  `GET /tls/hub-ca.crt`; redirect other paths to HTTPS.
- Redirect port 80 to 8080 only on the hotspot interface at `10.42.0.1`.
- Generate a hub-specific CA and server certificate in ignored `data/tls/`.
  The certificate covers `lumina.hub`, localhost, the hotspot and local IPv4
  addresses. Setup installs the public CA in the hub's own trust store.
- The Android client fetches the public CA on first contact and pins it in
  secure storage. Later requests validate the certificate chain and hostname.
  Failed first contact can retry when connectivity returns; it never enables
  authenticated requests with an untrusted certificate.
- Apply the same pinned CA and hostname checks to Android's native media client.
  Trust the hub CA only for the pinned host; other hosts use platform roots.

Without certificates, the launcher supports HTTP development and tests; the
Android client requires HTTPS unless explicitly configured by the test harness.

## Consequences

TLS protects application traffic from passive capture. Fetching the CA over
HTTP leaves first contact vulnerable to active interception. Distributing the
public CA through a trusted channel closes that window; a CA private key is
never needed in the APK. Browsers on other devices need the public CA imported
into their trust stores.

Normal certificate renewal preserves the pinned CA. Explicit `--force` rotates
it; existing clients must establish trust in the replacement CA again.
Setup checks expiry and current local IPv4 address coverage. Adding an address
reissues the leaf certificate while preserving the CA, so clients keep their pin.
Both listeners must start successfully. The plaintext listener must never mount
application or authenticated routes.

A reverse proxy was rejected because Uvicorn provides TLS without another
required service on the offline hub.

## Status

Accepted; physical hub and client validation remains pending.

# ADR-006: Scope hotspot HTTP access to the gateway

Status: Accepted as a historical proposal. The source now uses the split
listener in [ADR-008](ADR-008-hub-tls.md): hotspot port 80 redirects to port
8080, while the API uses HTTPS on port 8000. This ADR's port-80-to-8000
decision is superseded; deployment status is tracked separately.

## Context

The web service listens on port 8000, while client connectivity probes use port 80. DNS cannot supply a port. NetworkManager's automatic gateway allocation also conflicts with the Flutter fallback at `10.42.0.1`.

## Historical decision (superseded by ADR-008)

Pin the LuminaHub shared IPv4 gateway to `10.42.0.1/24`. Map wildcard hotspot DNS to that address and keep wildcard queries local for offline operation. Manage an IPv4 TCP redirect from port 80 to 8000 only for traffic entering the detected hotspot interface and addressed to `10.42.0.1`.

`hotspot_http.py` manages only rules with its validated ownership marker. Start the redirect after successful hotspot activation; remove it through `ExecStopPost` on shutdown or failed startup. Keep existing UFW policies, LAN access rules, HTTPS behavior, and probe responses unchanged.

## Consequences of the original proposal

Hotspot clients gain port-80 access to the existing service. The current success responses suppress automatic portal prompts; students still open the welcome page manually. The generated rule must be checked with UFW on a Debian hub, including port-80 access from hotspot clients and rejection from the LAN. Supported Android, Windows, and iPhone clients also require offline DNS and probe checks before deployment.

This decision adds no second web service or required infrastructure. IPv6 redirection and changes to portal prompt behavior remain outside this decision.

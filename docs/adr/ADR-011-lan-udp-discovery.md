# ADR-011: UDP Broadcast LAN Discovery Fallback

**Status:** Accepted
**Date:** 2026-12-31

## Context

The Android app finds the hub on a LAN with one-shot mDNS queries and a
fallback /24 scan. Both failed on the college WiFi: mDNS can be filtered or
slow enough to miss the app's tight query timeout, and the network is a /18 so
a phone in another /24 cannot reach the hub by scanning only its own /24.
Healthy CA probes also timed out when a loaded WiFi took over a second.

## Decision

The app now runs discovery in order: mDNS (QU unicast reply, longer timeout,
periodic retry), then a UDP broadcast probe to port 5354, then the bounded /24
CA scan. Each source is tried only if earlier sources did not yield a
reachable hub, and a failed CA probe does not stop later sources from running.

The hub runs a small UDP responder (`app/discovery_beacon.py`) that answers
`LUMINA_DISCOVER_V1` with `{"lumina_hub":1,"https_port":8000}`. The reply only
reveals the hub address; clients still pin the hub CA before HTTPS traffic.
Provisioning opens UDP 5354 in UFW alongside mDNS (5353/udp).

## Consequences

Discovery works on large subnets without scanning them and survives mDNS
filtering. A network that blocks both multicast and broadcast still needs the
cached fallback address or the Worker remote route. The responder is
stateless and has no secrets, so it adds no new trust boundary.

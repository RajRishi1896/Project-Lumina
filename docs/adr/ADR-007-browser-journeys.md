# ADR-007: Keep a small browser journey suite

Status: Accepted.

## Context

API tests cannot detect broken web event bindings, document navigation, or authoring state. The repository has pytest and Flutter integration_test, but no browser harness.

## Decision

Use Python Playwright with pytest for four educator journeys against disposable copies of the real hub. Reuse server startup for Android journeys. Keep API permutations and concurrency at integration level. Run browser and Android journeys in dedicated CI jobs.

## Consequences

Browser tests need Chromium and a test-only Playwright dependency. Production requirements gain no browser dependency or external service. Each journey owns fresh data and browser state; host hotspot and WiFi probes remain outside this automated boundary. New scenarios must protect a distinct product failure that existing tests cannot catch.

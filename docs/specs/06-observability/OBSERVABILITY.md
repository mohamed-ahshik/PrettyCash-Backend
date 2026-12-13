---
title: Observability Specs
type: moc
status: active
date: 2026-12-14
section: observability
tags:
  - prettycash
  - specs
  - observability
  - moc
---

# Observability Specs

Architecture: [[ARCHITECTURE]] · Plans: [[OBSERVABILITY-PLANS]] · All plans: [[PLANS]]

Metrics, health, and operational visibility for the backend.

## Documents

- [[2026-12-14-prometheus-metrics-design|Prometheus Metrics for the Backend]] — implemented
  2026-12-14; `prometheus-client` instrumentation for the API and both workers, exposed on
  internal loopback ports for the Pi's existing Prometheus. The manual Pi rollout checklist is
  pending and is not automated coverage.

## Related

- [[ARCHITECTURE#10.5 LLM observability (PostHog)|LLM observability (PostHog)]]
- [[ARCHITECTURE#12. Deployment|Deployment]]
- [[ARCHITECTURE#14. Security|Security]]
- [[SPECS]]
- [[PLANS]]

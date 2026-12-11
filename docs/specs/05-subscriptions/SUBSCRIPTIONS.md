---
title: Subscription Specs
type: moc
status: active
section: subscriptions
tags:
  - prettycash
  - specs
  - subscriptions
  - moc
---

# Subscription Specs

Architecture: [[ARCHITECTURE#8. API Contract|API Contract]] ·
Data: [[ARCHITECTURE#9. Data Storage|Data Storage]] ·
Config: [[ARCHITECTURE#11. Configuration|Configuration]]

This section owns the RevenueCat entitlement source, the webhook contract, and the backend sync
that keeps `profiles` current.

## Specs

- [[2026-12-12-revenuecat-entitlement-sync-design|RevenueCat Entitlement Sync]] — proposed.
  Adds a bounded RevenueCat read on the entitlement endpoint and writes the result to `profiles`.

## Plans

- [[2026-11-19-revenuecat-only-quota|RevenueCat-only quota]] — implemented. `profiles.is_pro`
  controls scans; the webhook is the writer.

## Related sections

- [[API]] — `GET /billing/entitlement` and `POST /billing/revenuecat/webhook`.
- [[AI-PROVIDERS]] — provider client conventions.

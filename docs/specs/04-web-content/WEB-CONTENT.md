---
title: Web Content Specs
type: moc
status: active
section: web-content
tags:
  - prettycash
  - specs
  - web-content
  - moc
---

# Web Content Specs

Architecture: [[ARCHITECTURE#8. API Contract|API Contract]] ·
Layers: [[ARCHITECTURE#5. Layer Responsibilities and Dependency Rules|Layer Responsibilities]]

This section owns public, non-API pages served by the backend.

## Specs

- [[2026-11-15-privacy-policy-page-design|Privacy Policy Page]] — public `GET /privacy` serving a
  self-contained HTML policy from the API image. In progress.
- [[2026-12-12-public-account-deletion-page-design|Public Account Deletion Web Flow]] — public
  `GET /delete-account`, real Supabase magic-link email, immediate `delete-now`; Milestone 1 is the
  no-deletion verification harness. In progress.

## Plans

- [[2026-11-16-privacy-policy-page|Privacy Policy Page implementation]] — in progress.
- [[2026-12-12-public-account-deletion-page|Public Account Deletion Web Flow implementation]] —
  in progress.

## Related sections

- [[API]]
- [[ARCHITECTURE#12. Deployment|Deployment]]
- [[SPECS]]
- [[PLANS]]

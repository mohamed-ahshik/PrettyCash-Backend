---
title: "RevenueCat Entitlement Sync"
type: spec
status: proposed
date: 2026-12-12
section: subscriptions
tags:
  - prettycash
  - spec
  - subscriptions
  - revenuecat
---

# PrettyCash Backend — RevenueCat Entitlement Sync (Design)

**Date:** 2026-12-12
**Status:** Proposed
**Implementation status:** Not implemented. Spec only. This PR does not change code, migrations, configuration, or deployment.

---

## Related

- Architecture: [[ARCHITECTURE#8. API Contract|API Contract]],
  [[ARCHITECTURE#9. Data Storage|Data Storage]],
  [[ARCHITECTURE#10. AI Provider Integrations|AI Provider Integrations]],
  [[ARCHITECTURE#11. Configuration|Configuration]]
- Section: [[SUBSCRIPTIONS]]
- Existing quota behavior: [[2026-11-19-revenuecat-only-quota|RevenueCat-only quota]]
- Frontend contract:
  `PrettyCash/docs/specs/10-subscriptions/2026-11-19-play-trial-revenuecat-only-design.md`

## Architecture Alignment

Read `docs/prettycash-backend-architecture/ARCHITECTURE.md` before implementation.

- **Layers touched:** `app/services/` (new RevenueCat client, sync policy), `app/api/v1/billing.py`
  (sync on the entitlement endpoint), `app/core/config.py` (three settings), `app/main.py`
  (inject the client), and tests.
- **New outbound dependency:** RevenueCat REST API v1 at `https://api.revenuecat.com/v1`.
  Authentication uses the public Google Play SDK key (`goog_...`). The secret key is not used.
- **New config:** `REVENUECAT_API_KEY`, `REVENUECAT_SYNC_TTL_SECONDS`,
  `REVENUECAT_TIMEOUT_SECONDS`.
- **New database column:** `profiles.pro_synced_at timestamptz`. No new table.
- **API contract:** no new fields and no new route. `GET /api/v1/billing/entitlement` keeps the
  current response shape. The endpoint gains an internal side effect (the sync).
- **Boundaries preserved:** the API layer does not call RevenueCat. The service layer receives the
  client through its constructor. Configuration stays in `app/core/config.py`.
- **Runtime:** no new container, queue, or worker.

## 1. Problem

The RevenueCat webhook is the only writer of `profiles.is_pro`, `pro_expires_at`, and
`pro_will_renew`. If one webhook is lost, the row stays stale until the next event. In the worst
case, a paying user is blocked from AI scans, or a canceled user keeps access.

RevenueCat always has the current entitlement. The backend can read it for one user on demand.

## 2. Goals

- Keep `profiles` current without a full-table cron.
- Recover from a lost or delayed webhook within the TTL.
- Keep the entitlement endpoint fast for most requests.
- Keep the AI scan path free of RevenueCat calls.
- Fail open to the stored row when RevenueCat is unavailable.

## 3. Non-Goals

- Remove or replace the RevenueCat webhook.
- Sync every user in one scheduled job.
- Change the mobile app.
- Change the scan quota rules.
- Introduce a RevenueCat secret key.

## 4. Current and Target Behavior

| Area | Current | Target |
|---|---|---|
| `profiles` writer | RevenueCat webhook only | Webhook and entitlement sync |
| Missed webhook | Stale until the next event | Repaired after the TTL |
| Scan path | Reads `profiles.is_pro` | Unchanged |
| Entitlement endpoint | Reads `profiles` | Reads `profiles`; may repair first |
| RevenueCat calls | Webhook only (inbound) | One outbound read per user per TTL |

## 5. Design

### 5.1 Configuration

| Var | Default | Required | Purpose |
|---|---|---|---|
| `REVENUECAT_API_KEY` | empty | No | Public Google Play SDK key (`goog_...`). Sync is disabled when empty. |
| `REVENUECAT_SYNC_TTL_SECONDS` | `300` | No | Re-sync interval for one user. |
| `REVENUECAT_TIMEOUT_SECONDS` | `3` | No | HTTP timeout for the RevenueCat read. |

The sync is disabled when `REVENUECAT_API_KEY` is empty. The webhook-only behavior stays valid.

### 5.2 RevenueCat client

New module: `app/services/revenuecat.py`.

```text
GET https://api.revenuecat.com/v1/subscribers/{app_user_id}
Authorization: Bearer <REVENUECAT_API_KEY>
X-Platform: android
```

Result type:

```python
@dataclass(frozen=True)
class RevenueCatEntitlement:
    is_active: bool
    expires_at: str | None
    will_renew: bool
```

Parse `subscriber.entitlements.prettycash_pro`:

- `is_active` from `is_active`.
- `expires_at` from `expires_date`.
- `will_renew` from `will_renew`.

A missing entitlement returns `RevenueCatEntitlement(False, None, False)`.

The client returns `None` on timeout, network error, non-2xx response, or invalid JSON. `None` means
"no new data"; the caller keeps the stored row.

### 5.3 Sync policy

Add `profiles.pro_synced_at timestamptz`.

`should_sync(profile)` is true when:

- `pro_synced_at` is null, or
- `now - pro_synced_at >= REVENUECAT_SYNC_TTL_SECONDS`.

The sync runs only from `GET /api/v1/billing/entitlement`. It does not run from `consume_scan`.

### 5.4 Flow

```text
GET /billing/entitlement
  → QuotaService.entitlement(user_id, sync=True)
      → read profile
      → if should_sync:
          → RevenueCatClient.fetch_entitlement(user_id)
          → if result is not None:
              update profiles (is_pro, pro_expires_at, pro_will_renew, pro_synced_at, pro_source)
      → evaluate entitlement from the updated profile
  → return payload
```

`QuotaService.consume_scan(user_id)` calls `entitlement(user_id, sync=False)`. A scan never waits
for RevenueCat.

### 5.5 Webhook

The webhook stays. On every handled event, it writes `pro_synced_at = now()` together with the
existing fields. This prevents an immediate duplicate read after a webhook.

### 5.6 Data model

New migration:

```sql
alter table public.profiles
  add column if not exists pro_synced_at timestamptz;
```

No index is needed. The column is read by primary-key lookup.

## 6. Failure and Security

- **RevenueCat timeout or 5xx:** keep the stored row and log one warning. No user-visible error.
- **RevenueCat 404 or empty subscriber:** treat as not Pro, write `is_pro=false`, and clear the
  expiry. This removes stale access.
- **Concurrent requests:** both may sync. The update is idempotent; the last write wins.
- **Public key only:** `goog_...` is already shipped in the app. The secret key never enters the
  backend.
- **Logs:** do not log the API key, the response body, or receipt data.
- **Latency:** the first request after the TTL can add up to `REVENUECAT_TIMEOUT_SECONDS`. All other
  requests stay unchanged.

## 7. Testing

- Client parsing: active, inactive, missing entitlement, 404, invalid JSON, timeout.
- `should_sync`: null, fresh, stale.
- Quota: stale row syncs; fresh row skips; RevenueCat failure keeps the row; 404 clears Pro.
- API: `GET /billing/entitlement` triggers the sync and returns the current shape.
- Scan: `consume_scan` does not call RevenueCat.
- Webhook: every handled event writes `pro_synced_at`.

Use `respx` (already a dev dependency) to mock HTTP.

## 8. Rollout

1. Apply `0006_add_pro_synced_at.sql` to the linked Supabase project.
2. Set `REVENUECAT_API_KEY` on the Raspberry Pi `.env` to the public `goog_...` key.
3. Deploy the backend.
4. Call `GET /api/v1/billing/entitlement` for a known subscriber and confirm the row updates.
5. Confirm a free user stays blocked and a Pro user gets `canScan: true`.

Existing rows have `pro_synced_at = null`. The first entitlement call for each user syncs them.

## 9. Architecture Updates Required Before Implementation

These updates belong in the implementation PR, not this spec PR:

- §9 Data Storage: document `profiles.pro_synced_at`.
- §10 AI Provider Integrations: add the RevenueCat read path.
- §11 Configuration: add the three settings.
- §17 index: mark this spec as implemented and add the plan row.
- §18 change log: add the implementation row.
- `.env.example`: add the three placeholders.

## 10. Decisions

- TTL is 300 seconds. It is configurable.
- Sync runs on the entitlement endpoint only.
- The webhook remains the primary writer.
- A 404 clears Pro; a transport error keeps the row.
- No app change is required.

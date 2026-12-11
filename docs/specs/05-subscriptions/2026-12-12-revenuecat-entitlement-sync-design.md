---
title: "RevenueCat Entitlement Sync"
type: spec
status: implemented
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
**Status:** Implemented
**Implementation status:** Implemented in code 2026-12-12. Migration `0006`, the `goog_` key, and the manual Pro-row cleanup are part of the rollout, not this PR.

---

## Related

- Architecture: [[ARCHITECTURE#8. API Contract|API Contract]],
  [[ARCHITECTURE#9. Data Storage|Data Storage]],
  [[ARCHITECTURE#10. AI Provider Integrations|AI Provider Integrations]],
  [[ARCHITECTURE#11. Configuration|Configuration]]
- Section: [[SUBSCRIPTIONS]]
- Glossary: `GLOSSARY.md`
- ADR: `docs/adr/0001-revenuecat-sole-entitlement-source.md`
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
  `REVENUECAT_TIMEOUT_SECONDS` (total budget for up to two attempts).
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
- Make RevenueCat the only entitlement source. Remove backend-only manual grants.

## 3. Non-Goals

- Remove or replace the RevenueCat webhook.
- Sync every user in one scheduled job.
- Change the mobile app.
- Change the scan quota rules.
- Introduce a RevenueCat secret key.
- Keep backend-only manual grants.

## 4. Current and Target Behavior

| Area | Current | Target |
|---|---|---|
| Entitlement source | RevenueCat plus one backend-only grant | RevenueCat only |
| Manual grants | One row, `pro_source=null` | Removed during rollout |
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
| `REVENUECAT_TIMEOUT_SECONDS` | `3` | No | Total HTTP budget for up to two attempts. |

The sync is disabled when `REVENUECAT_API_KEY` is empty. It is also disabled when the key does not
start with `goog_`. In that case the backend logs one warning and keeps the webhook-only behavior.
The webhook-only behavior stays valid.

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

- `expires_at` from `expires_date` (fallback `grace_period_expires_date`).
- `is_active`: use an explicit `is_active` when present; otherwise a future
  `expires_date`/`grace_period_expires_date` is active, and a lifetime entitlement (product with no
  expiry) is active.
- `will_renew`: use an explicit `will_renew` when present; otherwise use
  `subscriber.subscriptions[product_identifier]` and require no
  `unsubscribe_detected_at`/`billing_issues_detected_at` plus a non-null `expires_date`.

RevenueCat v1 entitlement objects do not include `is_active` or `will_renew`; the derivation is the
normal path. A missing entitlement returns `RevenueCatEntitlement(False, None, False)`. This includes
a `201` response with an empty `entitlements` object and a `404` response.

The client makes up to two attempts:

- Each attempt has a 1.5 s timeout.
- The total budget is 3 s.
- A 250 ms backoff separates the attempts.
- Retry only on timeout, network error, or a 5xx response.
- Do not retry a 4xx response.

The client returns `None` after both attempts fail, or when the JSON is invalid. `None` means "no new
data"; the caller keeps the stored row.

### 5.3 Sync policy

Add `profiles.pro_synced_at timestamptz`.

`should_sync(profile)` is true when:

- `pro_synced_at` is null, or
- `now - pro_synced_at >= REVENUECAT_SYNC_TTL_SECONDS`.

The sync processes every profile. It does not exempt manual grants; rollout removes the one current
grant. Free users use the same TTL.

The sync runs only from `GET /api/v1/billing/entitlement`. It does not run from `consume_scan`.

### 5.4 Flow

```text
GET /billing/entitlement
  → QuotaService.entitlement(user_id, sync=True)
      → read profile
      → if should_sync:
          → RevenueCatClient.fetch_entitlement(user_id)
          → if result is not None:
              update profiles ... where pro_synced_at is unchanged
              (a concurrent webhook wins; re-read and evaluate its row)
          → if result is None:
              keep the row and back off this worker for the TTL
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

- **RevenueCat timeout or 5xx after both attempts:** keep the stored row and log one warning. No
  user-visible error.
- **RevenueCat 201 with an empty entitlement, or 404:** treat as not Pro, write `is_pro=false`, and
  clear the expiry. This removes stale access.
- **Non-`goog_` key:** disable sync, log one warning, and keep the webhook. No startup failure.
- **Concurrent requests:** both may sync. The write is a compare-and-set on the `pro_synced_at` value that was read. If a webhook wrote first, the stale sync does not overwrite it; the fresh row is re-read and evaluated.
- **Public key only:** `goog_...` is already shipped in the app. The secret key never enters the
  backend.
- **Logs:** do not log the API key, the response body, or receipt data.
- **Latency:** the first request after the TTL can add up to 3.3 s (two 1.5 s attempts plus 250 ms
  backoff). All other requests stay unchanged.

## 7. Testing

- Client parsing: active, inactive, missing entitlement, 201 empty, 404, invalid JSON, timeout.
- Client retry: one retry on timeout/5xx; no retry on 4xx; 3 s total budget.
- Key guard: empty key and non-`goog_` key disable sync.
- `should_sync`: null, fresh, stale.
- Quota: stale row syncs; fresh row skips; RevenueCat failure keeps the row; empty entitlement
  clears Pro.
- API: `GET /billing/entitlement` triggers the sync and returns the current shape.
- Scan: `consume_scan` does not call RevenueCat.
- Webhook: every handled event writes `pro_synced_at`.

Use `respx` (already a dev dependency) to mock HTTP.

## 8. Rollout

1. Apply `0006_add_pro_synced_at.sql` to the linked Supabase project.
2. Set `REVENUECAT_API_KEY` on the Raspberry Pi `.env` to the public `goog_...` key. Confirm the
   prefix is `goog_`; any other prefix disables sync.
3. Clear the one current backend-only grant:

   ```sql
   update public.profiles
   set is_pro = false, pro_expires_at = null, pro_will_renew = false
   where user_id = '0e6a744a-8f1c-44ee-a7f9-bfed55754c7d';
   ```

4. Deploy the backend.
5. Call `GET /api/v1/billing/entitlement` for a known subscriber and confirm the row updates.
6. Confirm a free user stays blocked and a Pro user gets `canScan: true`.

The remaining rows have `pro_synced_at = null`. Their first entitlement call syncs them. There is no
backfill job.

## 9. Architecture Updates Required Before Implementation

These updates belong in the implementation PR, not this spec PR:

- §9 Data Storage: document `profiles.pro_synced_at`.
- §10 AI Provider Integrations: add the RevenueCat read path.
- §11 Configuration: add the three settings.
- §17 index: mark this spec as implemented and add the plan row.
- §18 change log: add the implementation row.
- `.env.example`: add the three placeholders.

## 10. Decisions

- RevenueCat is the only entitlement source. No backend-only manual grants.
- Sync runs inline on `GET /billing/entitlement` only. Scans never call RevenueCat.
- TTL is 300 seconds, for Pro and free users alike.
- The client has a 3 s total budget: two 1.5 s attempts with 250 ms backoff.
- Retry only on timeout, network error, or 5xx. Do not retry 4xx.
- A 201 with an empty entitlement or a 404 clears Pro. A transport failure keeps the row and backs
  off this worker for the TTL.
- Sync is enabled when a `goog_` key is set. An empty or non-`goog_` key disables it.
- No lock. Concurrent syncs are idempotent; the `pro_synced_at` compare-and-set lets a newer webhook
  write win.
- Rollout clears the one manual Pro row. All other rows repair on demand.
- The webhook remains the primary writer and sets `pro_synced_at`.
- Play-only. No iOS key or code path in this iteration.
- No app change is required.

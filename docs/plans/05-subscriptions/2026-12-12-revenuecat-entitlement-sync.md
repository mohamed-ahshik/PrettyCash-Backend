# RevenueCat Entitlement Sync — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Repair stale `profiles` entitlement rows by reading RevenueCat on the entitlement endpoint, with a 5-minute TTL, a 3-second budget, and fail-open behavior.

**Architecture:** A small synchronous RevenueCat client in `app/services/revenuecat.py` reads `GET /v1/subscribers/{id}` with the public `goog_...` key. `QuotaService.entitlement(user_id, sync=True)` repairs the profile when `pro_synced_at` is missing or older than the TTL, then evaluates the stored row. The webhook stays the primary writer and also sets `pro_synced_at`. Scans never call RevenueCat.

**Tech Stack:** FastAPI, Python 3.12, Supabase, httpx, respx, pytest, ruff.

**Spec:** `docs/specs/05-subscriptions/2026-12-12-revenuecat-entitlement-sync-design.md`

**Implementation status:** Implemented in code 2026-12-12. Migration `0006`, the `goog_` key, and the manual Pro-row cleanup remain rollout steps.

## Global Constraints

- Play-only: use `X-Platform: android` and a `goog_...` key.
- Sync is enabled only when `REVENUECAT_API_KEY` starts with `goog_`.
- TTL: `REVENUECAT_SYNC_TTL_SECONDS=300`.
- Budget: 3 s total, two 1.5 s attempts, 250 ms backoff.
- Retry only on timeout, network error, or 5xx. Never retry 4xx.
- No new dependency: `httpx` is already a runtime dependency; `respx` is a dev dependency.
- No secret key. No logs with the key, response body, or user data beyond a status.
- The scan path (`consume_scan`) never calls RevenueCat.
- Existing response shape stays: `isPro`, `canScan`, `blockReason`, `expiresAt`, `willRenew`.

## Review Focus

- A stale row during an active subscription must become Pro within one entitlement call.
- A RevenueCat timeout must not block a scan and must keep the stored row.
- A missing entitlement or 404 must clear Pro for syncable rows.
- A non-`goog_` key must disable sync and keep the webhook path.
- Two concurrent entitlement calls must both be safe; last write wins.
- The webhook must prevent an immediate duplicate read by setting `pro_synced_at`.

---

### Task 1: Settings and RevenueCat client

**Files:**
- Modify: `app/core/config.py`
- Create: `app/services/revenuecat.py`
- Test: `tests/test_revenuecat.py`
- Modify: `.env.example`

**Interfaces:**
- Produces:
  ```python
  @dataclass(frozen=True)
  class RevenueCatEntitlement:
      is_active: bool
      expires_at: str | None
      will_renew: bool

  class RevenueCatClient:
      def __init__(self, api_key: str, timeout_seconds: float = 3.0) -> None
      @property
      def enabled(self) -> bool
      def fetch_entitlement(self, app_user_id: str) -> RevenueCatEntitlement | None
  ```
- `enabled` is true only when `api_key.startswith("goog_")`.
- `fetch_entitlement` returns `None` on timeout, network error, invalid JSON, or 5xx after both attempts.
- A 200/201 with no `prettycash_pro` or a 404 returns `RevenueCatEntitlement(False, None, False)`.

- [ ] **Step 1: Add settings**

In `app/core/config.py`, add:

```python
    revenuecat_api_key: str = ""
    revenuecat_sync_ttl_seconds: int = 300
    revenuecat_timeout_seconds: float = 3.0
```

In `.env.example`, add:

```text
REVENUECAT_API_KEY=
REVENUECAT_SYNC_TTL_SECONDS=300
REVENUECAT_TIMEOUT_SECONDS=3
```

- [ ] **Step 2: Write the failing client tests**

`tests/test_revenuecat.py`:

```python
import httpx
import respx

from app.services.revenuecat import RevenueCatClient, RevenueCatEntitlement

URL = "https://api.revenuecat.com/v1/subscribers/user-1"


@respx.mock
def test_reads_active_entitlement():
    respx.get(URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "subscriber": {
                    "entitlements": {
                        "prettycash_pro": {
                            "is_active": True,
                            "expires_date": "2027-01-10T00:00:00Z",
                            "will_renew": True,
                        }
                    }
                }
            },
        )
    )
    client = RevenueCatClient("goog_live")
    assert client.fetch_entitlement("user-1") == RevenueCatEntitlement(
        True, "2027-01-10T00:00:00Z", True
    )
    request = respx.calls[0].request
    assert request.headers["Authorization"] == "Bearer goog_live"
    assert request.headers["X-Platform"] == "android"


@respx.mock
def test_missing_entitlement_is_not_pro():
    respx.get(URL).mock(return_value=httpx.Response(200, json={"subscriber": {"entitlements": {}}}))
    assert RevenueCatClient("goog_live").fetch_entitlement("user-1") == RevenueCatEntitlement(
        False, None, False
    )


@respx.mock
def test_404_is_not_pro():
    respx.get(URL).mock(return_value=httpx.Response(404))
    assert RevenueCatClient("goog_live").fetch_entitlement("user-1") == RevenueCatEntitlement(
        False, None, False
    )


@respx.mock
def test_retries_once_then_returns_none():
    respx.get(URL).mock(return_value=httpx.Response(500))
    assert RevenueCatClient("goog_live").fetch_entitlement("user-1") is None
    assert respx.calls.call_count == 2


@respx.mock
def test_retries_5xx_then_succeeds():
    respx.get(URL).mock(
        side_effect=[
            httpx.Response(500),
            httpx.Response(200, json={"subscriber": {"entitlements": {}}}),
        ]
    )
    assert RevenueCatClient("goog_live").fetch_entitlement("user-1") is not None


def test_non_google_key_disables_client():
    client = RevenueCatClient("test_store")
    assert client.enabled is False
    assert client.fetch_entitlement("user-1") is None
```

- [ ] **Step 3: Run the tests to verify they fail**

```bash
uv run pytest tests/test_revenuecat.py -q
```

Expected: FAIL — `app.services.revenuecat` does not exist.

- [ ] **Step 4: Implement the client**

`app/services/revenuecat.py`:

- `enabled` checks `api_key.startswith("goog_")`.
- `fetch_entitlement` returns `None` immediately when disabled.
- `httpx.Client(timeout=self._timeout_seconds / 2)`.
- Two attempts; sleep `0.25` between them.
- Retry on `httpx.TimeoutException`, `httpx.TransportError`, and status `>= 500`.
- `4xx` returns not-Pro for 404; other 4xx returns `None`.
- Parse `subscriber.entitlements.prettycash_pro`; missing → not-Pro.
- `expires_at = entitlement.get("expires_date")`; `will_renew = bool(entitlement.get("will_renew"))`.
- Invalid JSON → `None`.
- Use a module logger; log status and app user id at debug only.

- [ ] **Step 5: Run the client tests**

```bash
uv run pytest tests/test_revenuecat.py -q
```

Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add app/core/config.py app/services/revenuecat.py tests/test_revenuecat.py .env.example
git commit -m "feat: add RevenueCat entitlement client"
```

---

### Task 2: Sync policy and migration

**Files:**
- Create: `supabase/migrations/0006_add_pro_synced_at.sql`
- Modify: `app/services/quota.py`
- Test: `tests/test_quota.py`

**Interfaces:**
- Produces:
  ```python
  class QuotaService:
      def __init__(
          self,
          client: Client,
          revenuecat: RevenueCatClient | None = None,
          ttl_seconds: int = 300,
      ) -> None
      def entitlement(self, user_id: str, sync: bool = False) -> Entitlement
  ```
- `entitlement(..., sync=False)` keeps the current behavior.
- `sync=True` repairs only when `pro_synced_at` is null or older than `ttl_seconds`.
- Repair writes `is_pro`, `pro_expires_at`, `pro_will_renew`, `pro_source='revenuecat'`, `pro_synced_at=now`.
- When `revenuecat` is `None` or `revenuecat.enabled` is false, no call and no write.
- When `fetch_entitlement` returns `None`, no write; evaluate the stored row.
- `consume_scan` calls `entitlement(user_id, sync=False)`.

- [ ] **Step 1: Write the migration**

`supabase/migrations/0006_add_pro_synced_at.sql`:

```sql
alter table public.profiles
  add column if not exists pro_synced_at timestamptz;

create index if not exists profiles_pro_synced_at_idx
  on public.profiles (pro_synced_at);
```

The index is optional but keeps future cleanup queries cheap.

- [ ] **Step 2: Write the failing quota tests**

Add to `tests/test_quota.py`:

```python
class FakeRevenueCat:
    enabled = True
    def __init__(self, result):
        self.result = result
        self.calls = []
    def fetch_entitlement(self, user_id):
        self.calls.append(user_id)
        return self.result


class FakeUpdateQuery:
    def __init__(self, client):
        self.client = client
    def update(self, patch):
        self.client.updated = patch
        return self
    def eq(self, key, value):
        self.client.eq_value = (key, value)
        return self
    def execute(self):
        return SimpleNamespace(data=[])


def test_stale_profile_syncs(monkeypatch):
    client = FakeSupabase([{"is_pro": False, "pro_synced_at": None}])
    revenuecat = FakeRevenueCat(RevenueCatEntitlement(True, "2027-01-10T00:00:00Z", True))
    service = QuotaService(client, revenuecat, ttl_seconds=300)

    result = service.entitlement("user-1", sync=True)

    assert revenuecat.calls == ["user-1"]
    assert result.is_pro is True
    assert client.updated["is_pro"] is True
    assert client.updated["pro_expires_at"] == "2027-01-10T00:00:00Z"
    assert client.updated["pro_will_renew"] is True
    assert client.updated["pro_source"] == "revenuecat"


def test_fresh_profile_skips():
    client = FakeSupabase([{"is_pro": True, "pro_synced_at": "2026-12-12T00:00:00+00:00"}])
    revenuecat = FakeRevenueCat(None)
    service = QuotaService(client, revenuecat, ttl_seconds=300)
    service.entitlement("user-1", sync=True)
    assert revenuecat.calls == []


def test_failure_keeps_row():
    client = FakeSupabase([{"is_pro": True, "pro_synced_at": None}])
    service = QuotaService(client, FakeRevenueCat(None), ttl_seconds=300)
    result = service.entitlement("user-1", sync=True)
    assert result.is_pro is True
    assert client.updated is None


def test_missing_entitlement_clears_pro():
    client = FakeSupabase([{"is_pro": True, "pro_synced_at": None}])
    service = QuotaService(client, FakeRevenueCat(RevenueCatEntitlement(False, None, False)), 300)
    result = service.entitlement("user-1", sync=True)
    assert result.is_pro is False
    assert client.updated["is_pro"] is False
    assert client.updated["pro_expires_at"] is None


def test_disabled_revenuecat_skips():
    client = FakeSupabase([{"is_pro": True, "pro_synced_at": None}])
    service = QuotaService(client, None, 300)
    service.entitlement("user-1", sync=True)
    assert client.updated is None


def test_consume_scan_does_not_sync():
    client = FakeSupabase([{"is_pro": True, "pro_synced_at": None}])
    revenuecat = FakeRevenueCat(None)
    QuotaService(client, revenuecat, 300).consume_scan("user-1")
    assert revenuecat.calls == []
```

Update `FakeSupabase` to support `.update()` and record `updated`, `eq_value`. Keep the existing select behavior.

- [ ] **Step 3: Run the tests to verify they fail**

```bash
uv run pytest tests/test_quota.py -q
```

Expected: FAIL — `QuotaService` has no `sync` parameter.

- [ ] **Step 4: Implement the sync policy**

In `quota.py`:

- Import `datetime, UTC`, `RevenueCatClient`, `RevenueCatEntitlement`.
- `_should_sync(profile, ttl_seconds, now)`:
  - `pro_synced_at` missing → true.
  - `now - parsed >= ttl_seconds` → true.
  - invalid timestamp → true.
- `_apply(profile, entitlement)` returns the merged profile dict.
- `_sync(user_id, profile)`:
  - `result = revenuecat.fetch_entitlement(user_id)`; if `None`, return.
  - `now = datetime.now(UTC).isoformat()`.
  - `client.table("profiles").update({...}).eq("user_id", user_id).execute()`.
  - Return the merged profile for evaluation.
- `entitlement(user_id, sync=False)`:
  - read profile; evaluate.
  - if `sync and revenuecat and revenuecat.enabled and profile and _should_sync`: merged = `_sync`; if merged, evaluate merged, then attach expiry/willRenew.
- Keep the `replace` attach of expiry/willRenew.
- `consume_scan` calls `entitlement(user_id, sync=False)`.

- [ ] **Step 5: Run the quota tests**

```bash
uv run pytest tests/test_quota.py -q
```

Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add supabase/migrations/0006_add_pro_synced_at.sql app/services/quota.py tests/test_quota.py
git commit -m "feat: repair stale entitlements from RevenueCat"
```

---

### Task 3: Wire the endpoint, webhook, and application

**Files:**
- Modify: `app/api/v1/billing.py`
- Modify: `app/main.py`
- Test: `tests/test_billing.py`

**Interfaces:**
- `GET /api/v1/billing/entitlement` calls `quota.entitlement(user_id, sync=True)`.
- App startup creates `RevenueCatClient(settings.revenuecat_api_key, settings.revenuecat_timeout_seconds)` only when the key starts with `goog_`; otherwise `None`.
- `QuotaService(supabase_client, revenuecat_client, settings.revenuecat_sync_ttl_seconds)`.
- Webhook adds `"pro_synced_at": now.isoformat()` to every patch.

- [ ] **Step 1: Write the failing tests**

Add to `tests/test_billing.py`:

```python
async def test_entitlement_endpoint_syncs(monkeypatch):
    calls = []
    class Quota:
        def entitlement(self, user_id, sync=False):
            calls.append((user_id, sync))
            return Entitlement(False, False, "subscription_required")
    async with await _client(_settings(), FakeSupabase(), quota=Quota()) as client:
        response = await client.get("/api/v1/billing/entitlement")
    assert response.status_code == 200
    assert calls == [("test-user", True)]


async def test_webhook_sets_pro_synced_at():
    supabase = FakeSupabase()
    async with await _client(_settings(), supabase) as client:
        await _post_webhook(client, "RENEWAL")
    assert supabase.table_obj.updated["pro_synced_at"] is not None
```

- [ ] **Step 2: Run the tests to verify they fail**

```bash
uv run pytest tests/test_billing.py -q
```

Expected: FAIL — the endpoint calls without `sync=True`; the webhook patch has no `pro_synced_at`.

- [ ] **Step 3: Implement**

- `billing.py`: `quota.entitlement(str(user.id), sync=True)`.
- `billing.py`: add `"pro_synced_at": datetime.now(UTC).isoformat()` to each patch. Import `UTC, datetime` is already there.
- `main.py`: import `RevenueCatClient`; build:
  ```python
  revenuecat = (
      RevenueCatClient(settings.revenuecat_api_key, settings.revenuecat_timeout_seconds)
      if settings.revenuecat_api_key.startswith("goog_")
      else None
  )
  app.state.quota = QuotaService(
      supabase_client, revenuecat, settings.revenuecat_sync_ttl_seconds
  )
  ```

- [ ] **Step 4: Run the billing and quota tests**

```bash
uv run pytest tests/test_billing.py tests/test_quota.py -q
```

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add app/api/v1/billing.py app/main.py tests/test_billing.py
git commit -m "feat: sync entitlements on read and reset TTL on webhook"
```

---

### Task 4: Architecture, environment, verification

**Files:**
- Modify: `docs/prettycash-backend-architecture/ARCHITECTURE.md`
- Modify: `docs/specs/05-subscriptions/2026-12-12-revenuecat-entitlement-sync-design.md`
- Modify: `docs/plans/05-subscriptions/2026-12-12-revenuecat-entitlement-sync.md`
- Modify: `.env.example`

- [ ] **Step 1: Update the architecture**

- §9 Data Storage: add `profiles.pro_synced_at`.
- §10 AI Provider Integrations: add “RevenueCat entitlement read”.
- §11 Configuration: add the three settings.
- §17 index: mark this spec implemented and add this plan.
- §18 change log: add the implementation row.

- [ ] **Step 2: Update statuses**

Set the spec and plan `Implementation status` to implemented after the checks pass.

- [ ] **Step 3: Run the full checks**

```bash
uv run pytest -q
uv run ruff check app tests
```

Expected: all tests pass; ruff clean.

- [ ] **Step 4: Commit**

```bash
git add docs/prettycash-backend-architecture/ARCHITECTURE.md docs/specs/05-subscriptions/2026-12-12-revenuecat-entitlement-sync-design.md docs/plans/05-subscriptions/2026-12-12-revenuecat-entitlement-sync.md .env.example
git commit -m "docs: record RevenueCat entitlement sync"
```

# PrettyCash Backend Architecture

**Status:** Living document
**Last updated:** 2026-12-14
**Audience:** Contributors and AI agents
**Mandatory companion:** [AGENT.md](../../AGENT.md) (repository root)

> This document describes the intended structure of the backend, what is currently implemented,
> and what has been approved but not yet built. Read this before creating, writing, or implementing
> any spec. Update it after every approved spec and after every implementation.

---

## 1. Purpose

PrettyCash's backend accepts a receipt image, runs AI extraction asynchronously, and exposes the
result through a polling API. The backend is intentionally small and layered:

- HTTP concerns stay in `app/api/`.
- Business and provider logic stays in `app/services/`.
- Queue transport stays in `app/queue/`.
- Persistence stays in `app/store/`.
- Orchestration stays in `app/workers/`.
- Cross-cutting config/errors/logging stay in `app/core/`.

The architecture exists to keep those responsibilities separate as receipt classification, model
fallbacks, and additional workers are added.

---

## 2. System Context

```
Mobile client
   │  Bearer VISION_API_KEY
   ▼
FastAPI API ──────────────► Supabase (receipt_jobs)
   │                              ▲
   │ LPUSH                        │ status/result updates
   ▼                              │
Redis queue ◄────────────── Worker ──────► Gemini (receipt extraction)
                                   │
                                   └─────► OpenRouter Jev (classification, approved)
```

External systems:

| System | Role | Credential |
|---|---|---|
| Supabase | Durable job status/result store | `SUPABASE_SERVICE_ROLE_KEY` |
| Redis | Work queues and rate limiting | `REDIS_URL` |
| Google AI Studio / Gemini | Receipt extraction | `GEMINI_API_KEY` |
| OpenRouter / Jev | Receipt/non-receipt classification (approved) | `OPENROUTER_JEV_API_KEY` |
| LiteLLM | Provider abstraction for Gemini and Jev (approved) | Uses the keys above |

The client never receives the Supabase service-role key or any provider key.

---

## 3. Current Runtime (Implemented)

```
Client
  │ POST /api/v1/analyze-receipt
  ▼
┌──────┐  create pending row   ┌──────────┐
│ API  │ ────────────────────► │ Supabase │
│      │  LPUSH receipt:classify└──────────┘
└──┬───┘
   │ 202 {jobId, status:"pending"}
   ▼
 receipt:classify
   │ BRPOP
   ▼
┌──────────────┐  LiteLLM systemone   ┌─────────────────────┐
│  classifier  │ ───────────────────► │ OpenRouter Jev 1.14 │
│   worker     │                      └─────────────────────┘
│              │  noul < threshold
│              │ ───────────────────► Supabase status=rejected
│              │  receipt / fail-open
│              │ ───────────────────► receipt:queue
└──────────────┘
   │
   ▼
 receipt:queue
   │ BRPOP
   ▼
┌──────────────┐  LiteLLM completion  ┌──────────────┐
│ Gemini worker│ ────────────────────► │ Google Gemini│
│              │                       └──────────────┘
│              │  complete/fail
│              │ ────────────────────► Supabase
└──────────────┘
```

Implemented services:

| Compose service | Command | Responsibility |
|---|---|---|
| `api` | `uvicorn app.main:create_app --factory` | HTTP API, auth, rate limit, image validation, enqueue |
| `classifier` | `python -m app.workers.classifier` | Dequeue, call Jev via LiteLLM, reject or forward |
| `worker` | `python -m app.workers.worker` | Dequeue, call Gemini via LiteLLM, persist result |
| `redis` | `redis-server --appendonly yes` | Queue and rate-limit storage |

Metrics instrumentation is implemented. Each process serves an internal Prometheus `/metrics`
listener when `METRICS_PORT` is non-zero: `9270` API, `9271` classifier, and `9272` `worker`
(extractor). Compose publishes the listeners on the host loopback
(`127.0.0.1:9270:9270`, `127.0.0.1:9271:9271`, `127.0.0.1:9272:9272`) and sets
`METRICS_ADDR=0.0.0.0` inside each container so Docker can forward to the process; native runs
default to `127.0.0.1` with the listener disabled (`METRICS_PORT=0`). `prometheus-client`
instrumentation in `app/core/metrics.py` and `app/workers/metrics.py` covers HTTP, queue depth,
job outcomes, LLM calls, RevenueCat, Supabase calls, worker liveness, and process/runtime
metrics. `/metrics` is not part of the public API and is never routed through Cloudflare.

Current external AI calls:

- Gemini: `litellm.completion` from `app/services/gemini.py`.
- Jev: `litellm.systemone` from `app/services/jev.py`, with the image embedded in `state`.
- PostHog: workers emit `$ai_generation` through `app/services/analytics.py` when enabled.

Current queues:

- `receipt:classify` — jobs awaiting Jev classification.
- `receipt:queue` — jobs awaiting Gemini extraction.

Current API statuses:

- `pending`, `processing`, `completed`, `failed`, `rejected`.

The backend also accepts optional scan categories and may return `categoryId` /
`categoryConfidence`; the frontend integration is implemented in the sibling repo.

---

## 4. Approved Target

### Implemented

| Change | Spec | Status |
|---|---|---|
| Receipt pre-classification with Jev | `docs/specs/02-ai-providers/2026-10-22-receipt-classification-design.md` | Implemented |
| LiteLLM provider migration | `docs/specs/02-ai-providers/2026-10-22-litellm-migration-design.md` | Implemented |
| Gemini receipt auto-categorization | `docs/specs/02-ai-providers/2026-10-24-auto-categorization-design.md` | Implemented |
| LLM observability with PostHog | `docs/specs/02-ai-providers/2026-10-31-posthog-llm-observability-design.md` | Implemented (job-only attribution; PostHog disabled by default) |
| Prometheus metrics for the API and both workers | `docs/specs/06-observability/2026-12-14-prometheus-metrics-design.md` | Implemented 2026-12-14 |

The auto-categorization frontend integration is implemented in the sibling repo:
`PrettyCash/docs/superpowers/specs/2026-10-24-auto-categorization-design.md`.
The backend remains backward compatible with older clients.

Fallbacks are still deferred; see Section 10.4.

### Approved, not implemented

None.

---

## 5. Layer Responsibilities and Dependency Rules

| Layer | Directory | Owns | Must not own |
|---|---|---|---|
| HTTP | `app/api/` | Routes, auth dependency, request/response mapping, HTTP status codes | Provider SDK calls, queue internals, database queries |
| Core | `app/core/` | Settings, error types/codes, logging setup, metric definitions and primitive record helpers | Business rules, provider calls, HTTP routes |
| Services | `app/services/` | Image processing, prompt/schema ownership, provider calls, receipt normalization, rate-limit logic with injected clients | FastAPI, creating Redis/Supabase clients, queue orchestration |
| Queue | `app/queue/` | Queue protocol and Redis/Sync implementations | Business rules, provider calls, persistence |
| Store | `app/store/` | JobStore protocol and Supabase implementation | Business rules, provider calls, HTTP |
| Workers | `app/workers/` | Dequeue loop, status transitions, service orchestration | HTTP handlers, provider request construction |

Dependency direction:

```
api ──────► services, queue, store, core
workers ──► services, queue, store, core
services ─► core
queue ────► core
store ────► core
core ─────► standard library / third-party only
```

Rules:

1. Never import `app/api/` or `app/workers/` from services, queue, or store.
2. A service receives collaborators through its constructor. It does not read environment variables,
   open Redis connections, or create Supabase clients.
3. The API obtains queue/store/limiter through `request.app.state`; it never constructs provider
   clients.
4. Workers construct provider clients and stores in `main()`, then pass them into pure functions.
5. Provider SDKs (LiteLLM included) are imported only inside `app/services/` provider clients.
6. New shared request/response models belong in a dedicated schema module, not in a provider client.
7. Tests mirror layers: API tests use `httpx.ASGITransport`, service tests use fakes, worker tests use
   fake queues/stores/services.
8. Metric objects, the scrape-server helper, and primitive record helpers live in
   `app/core/metrics.py`; worker-facing outcome, heartbeat, and classifier helpers live in
   `app/workers/metrics.py`. Core never imports `app.services.*` or `app.queue.*`; queue and
   Redis ownership stays in `app/main.py` and the workers, which pass primitives or callbacks
   into core.

### 5.1 Known separation debt

- `app/api/v1/schemas.py` imports `ReceiptDraft` from `app/services/receipt.py`, which also imports
  the provider client. Lazy provider imports avoid loading LiteLLM in the API, but a future
  refactor should move `ReceiptDraft` and `LineItem` into a shared schema module.

---

## 6. Directory Map

```
app/
├── main.py                         # App factory, state wiring, exception handlers
├── api/
│   ├── deps.py                     # Bearer auth + Redis rate limit
│   ├── middleware.py               # HTTP metrics middleware + route templates
│   ├── pages.py                    # public /, /privacy, /delete-account
│   └── v1/
│       ├── router.py               # /api/v1 prefix
│       ├── receipt.py              # health, analyze-receipt, jobs
│       └── schemas.py              # HTTP request/response models
├── core/
│   ├── config.py                   # pydantic-settings
│   ├── errors.py                   # ErrorCode + AppError hierarchy
│   ├── logging.py                  # logging configuration
│   └── metrics.py                  # metric definitions, scrape server, primitive recorders
├── queue/
│   ├── base.py                     # Job + TaskQueue protocol
│   ├── redis.py                    # RedisQueue (classify/extract)
│   └── sync.py                     # In-process test/local queue
├── services/
│   ├── gemini.py                   # Gemini provider client (LiteLLM completion)
│   ├── jev.py                      # Jev provider client (LiteLLM systemone)
│   ├── classifier.py               # Image normalization + Jev classification
│   ├── analytics.py                # PostHog LLM observability + safe capture
│   ├── image.py                    # base64 decode, validation, EXIF, downscale
│   ├── ratelimit.py                # Redis rate-limit logic
│   └── receipt.py                  # ReceiptDraft + ReceiptAnalyzer
├── store/
│   ├── base.py                     # JobStatus + JobStore protocol
│   └── supabase.py                 # SupabaseJobStore
├── static/                         # privacy.html, delete-account.html, page assets
└── workers/
    ├── worker.py                   # Gemini extraction worker
    ├── classifier.py               # Jev classifier worker
    └── metrics.py                  # worker-facing metric recording helpers
docker/
└── Dockerfile
docker-compose.yaml                 # Compose stack (repository root)
supabase/migrations/
├── 0001_create_receipt_jobs.sql
├── 0002_add_classifier_columns.sql # applied
└── 0003_add_receipt_job_request_id.sql # applied as remote 20261024000001
tests/
AGENT.md                             # mandatory agent workflow (repo root)
docs/
├── prettycash-backend-architecture/
│   └── ARCHITECTURE.md             # this file
├── specs/
│   ├── SPECS.md                    # specs map of content
│   ├── 01-api/
│   │   ├── API.md                  # API section MOC
│   │   ├── 2026-09-13-prettycash-backend-receipt-analysis-design.md
│   │   └── 2026-10-24-receipt-analysis-idempotency-design.md
│   ├── 02-ai-providers/
│   │   ├── AI-PROVIDERS.md         # AI section MOC
│   │   ├── 2026-10-22-receipt-classification-design.md
│   │   ├── 2026-10-22-litellm-migration-design.md
│   │   ├── 2026-10-24-auto-categorization-design.md
│   │   └── 2026-10-31-posthog-llm-observability-design.md
│   ├── 03-queues-and-workers/
│   │   ├── QUEUES-AND-WORKERS.md   # queue section MOC
│   │   └── 2026-09-13-prettycash-backend-redis-queue-design.md
│   ├── 04-web-content/
│   │   ├── WEB-CONTENT.md          # web-content section MOC
│   │   ├── 2026-11-15-privacy-policy-page-design.md
│   │   └── 2026-12-12-public-account-deletion-page-design.md
│   ├── 05-subscriptions/
│   │   ├── SUBSCRIPTIONS.md        # subscriptions section MOC
│   │   └── 2026-12-12-revenuecat-entitlement-sync-design.md
│   └── 06-observability/
│       ├── OBSERVABILITY.md        # observability section MOC
│       └── 2026-12-14-prometheus-metrics-design.md
└── plans/
    ├── PLANS.md                    # plans map of content
    ├── 01-api/
    │   ├── API-PLANS.md
    │   ├── 2026-09-13-prettycash-backend-receipt-analysis.md
    │   └── 2026-10-24-receipt-analysis-idempotency.md
    ├── 02-ai-providers/
    │   ├── AI-PROVIDERS-PLANS.md
    │   ├── 2026-10-22-receipt-classification.md
    │   ├── 2026-10-22-litellm-migration.md
    │   ├── 2026-10-24-auto-categorization.md
    │   └── 2026-10-31-posthog-llm-observability.md
    ├── 03-queues-and-workers/
    │   ├── QUEUES-AND-WORKERS-PLANS.md
    │   └── 2026-09-13-prettycash-backend-redis-queue.md
    ├── 04-web-content/
    │   ├── WEB-CONTENT-PLANS.md
    │   ├── 2026-11-16-privacy-policy-page.md
    │   └── 2026-12-12-public-account-deletion-page.md
    ├── 05-subscriptions/
    │   ├── 2026-11-19-revenuecat-only-quota.md
    │   └── 2026-12-12-revenuecat-entitlement-sync.md
    └── 06-observability/
        ├── OBSERVABILITY-PLANS.md
        └── 2026-12-14-prometheus-metrics.md
```

---

## 7. Request and Data Flow

### 7.1 `POST /api/v1/analyze-receipt`

1. Authenticate `Authorization: Bearer <VISION_API_KEY>`.
2. Apply Redis rate limit (`RATE_LIMIT_PER_MINUTE`).
3. Validate `{ image, autoCategorize?, categories? }` (categories max 50, description max 200).
4. Decode, validate, apply EXIF orientation, downscale, re-encode JPEG.
5. Read the optional `Idempotency-Key` header and create a `receipt_jobs` row with
   `status = pending` and `request_id = key`; an existing key returns the existing row.
6. Enqueue `{job_id, image_base64, mime_type, auto_categorize, categories}` only for a newly created
   row.
7. Return `202 {"jobId": "...", "status": "<current status>"}`; duplicate keys return the same
   `jobId` and do not enqueue again.

Queue: `receipt:classify`.

### 7.2 Worker flow

Classifier worker:

1. `BRPOP receipt:classify`.
2. `mark_processing(job_id)`.
3. Normalize a Jev-safe image copy.
4. Call Jev through `litellm.systemone`.
5. Persist `classifier_score` / `classifier_model`.
6. `noul < threshold` → `reject`; otherwise republish to `receipt:queue`.
7. Any Jev/image failure → republish to `receipt:queue` (fail open).

Gemini worker:

1. `BRPOP receipt:queue`.
2. `mark_processing(job_id)`.
3. Call Gemini through `litellm.completion` with the image, strict JSON schema, and category list
   when `auto_categorize` is true.
4. Validate/normalize into `ReceiptDraft`, mapping the category key to `categoryId` and applying
   `RECEIPT_CATEGORY_CONFIDENCE_THRESHOLD`.
5. `complete(job_id, draft)` or `fail(job_id, code, message)`.

### 7.3 `GET /api/v1/jobs/{job_id}`

Returns the current Supabase row mapped to:

```json
{"status": "pending"}
{"status": "processing"}
{"status": "completed", "result": {...}}
{"status": "failed", "error": {"code": "...", "message": "..."}}
{"status": "rejected", "error": {"code": "NOT_A_RECEIPT", "message": "..."}}
```

`rejected` is a current terminal state.

---

## 8. API Contract

| Endpoint | Auth | Behavior |
|---|---|---|
| `GET /api/v1/health` | No | `{"status":"ok"}` |
| `POST /api/v1/analyze-receipt` | Bearer `VISION_API_KEY` | Validate image, create or reuse job, enqueue new jobs, `202` |
| `GET /api/v1/jobs/{job_id}` | Bearer `VISION_API_KEY` | Return job status/result/error; `404` if unknown |
| `GET /` | No | Plain-text `PrettyCash` placeholder (not in OpenAPI) |
| `GET /privacy` | No | Static HTML privacy policy (outside `/api/v1`; not in OpenAPI) |
| `GET /delete-account` | No | Public HTML account deletion page; `Cache-Control: no-store`; not in OpenAPI |
| `GET /delete-account/assets/*` | No | Public fonts, logo, CSS, JS, and vendored Supabase JS |

`POST /api/v1/analyze-receipt` also accepts optional `autoCategorize` and `categories`:

```json
{
  "image": { "base64": "...", "mimeType": "image/jpeg" },
  "autoCategorize": true,
  "categories": [
    { "id": "uuid-food", "name": "Food", "description": "Groceries & dining" }
  ]
}
```

When Gemini makes a confident category decision, `result` may include `categoryId` and
`categoryConfidence`. The frontend owns the profile toggle, category descriptions, the
Uncategorized fallback, and the category UI.

`POST /api/v1/analyze-receipt` accepts an optional `Idempotency-Key` header (1–128 characters). A
repeated key returns the existing `jobId` and its current status, and does not enqueue the job
again. Requests without the header keep the previous behavior. A header outside the length bounds
returns `422 UNPROCESSABLE`.

All non-2xx responses use:

```json
{"error": {"code": "UNAUTHORIZED", "message": "..."}}
```

Codes: `UNAUTHORIZED`, `INVALID_IMAGE`, `UNPROCESSABLE`, `RATE_LIMITED`, `INTERNAL`, `NOT_FOUND`,
and `NOT_A_RECEIPT` as a job error code.

The API contract must not change without a spec and a frontend coordination note.

---

## 9. Data Storage

### 9.1 Supabase: `receipt_jobs`

Current columns:

| Column | Type | Notes |
|---|---|---|
| `id` | uuid | Primary key, returned as `jobId` |
| `status` | text | `pending`, `processing`, `completed`, `failed`, `rejected` |
| `result` | jsonb | `ReceiptDraft` when completed; may include `categoryId` / `categoryConfidence` |
| `error_code` | text | Failure code |
| `error_message` | text | Generic failure message |
| `created_at` | timestamptz | Default now |
| `updated_at` | timestamptz | Trigger-maintained |
| `request_id` | text | Client `Idempotency-Key`; unique when present (migration `0003`) |
| `user_id` | uuid | References `auth.users`; `ON DELETE CASCADE` from migration `0007`; indexed |

Classifier columns (applied):

| Column | Type | Notes |
|---|---|---|
| `classifier_score` | double precision | Jev `noul`, null on fail-open |
| `classifier_model` | text | Jev model/version |

Status `rejected` is in use.

Images are never stored in Supabase. The image exists only in the Redis job payload.

### 9.2 Redis keys

| Key | Type | Status | Purpose |
|---|---|---|---|
| `receipt:queue` | list | Current | Gemini extraction jobs |
| `receipt:classify` | list | Current | Jev classification jobs |
| `rate_limit:{api_key}` | string (INCR) | Current | 60-second rate-limit counter |

Redis is configured with AOF and a named volume in Compose. It is a queue, not durable job history.

### 9.3 Migrations

Migrations live in `supabase/migrations/` and are applied manually to the Supabase project. Compose
does not run migrations. Every schema change needs a new numbered migration and an architecture
update.

The remote migration history currently contains timestamped versions that are not present in the
local migration directory. `0002_add_classifier_columns.sql` was applied directly with
`supabase db query` after the columns were missing; reconcile the history with `supabase db pull`
or `supabase migration repair` before relying on `supabase db push`.

### 9.4 Supabase: `profiles` (subscriptions)

| Column | Type | Notes |
|---|---|---|
| `user_id` | uuid | Primary key, references `auth.users` |
| `is_pro` | boolean | Current entitlement, written by the webhook and the sync |
| `pro_source` | text | `revenuecat` for a store-backed entitlement |
| `pro_expires_at` | timestamptz | Entitlement expiry |
| `pro_will_renew` | boolean | Renewal state from the latest store event or sync |
| `pro_synced_at` | timestamptz | Last successful entitlement sync (migration `0006`) |

`profiles.is_pro` is a cache of RevenueCat, not an independent grant. The scan path reads only this
row; it never calls RevenueCat.

---

## 10. AI Provider Integrations

### 10.1 Gemini extraction

- Transport: `litellm.completion` with model `gemini/<GEMINI_MODEL>`.
- Model: `gemini-3.1-flash-lite` by default.
- Key: `GEMINI_API_KEY`.
- Output: strict JSON matching `ReceiptDraft`, using standard JSON Schema.
- Errors: mapped to `INTERNAL`; provider details never reach the client.
- Owner: `app/services/gemini.py`.
- Prompt/schema owner: `app/services/gemini.py`.

### 10.2 Jev classification

- Transport: `litellm.systemone` with model `openrouter/<OPENROUTER_JEV_MODEL>`.
- Model: `typesafe/jev-1.14` by default.
- Key: `OPENROUTER_JEV_API_KEY`, passed explicitly.
- Image: embedded in `state` as an OpenRouter `image_url` data URL. Do not use LiteLLM's separate
  `images` parameter; it is marked unsupported for OpenRouter. This path was verified live.
- Answer: `response.answers["is_receipt"].noul`.
- Threshold: `RECEIPT_CLASSIFIER_THRESHOLD`, default `0.3`.
- Timeout: `OPENROUTER_TIMEOUT_SECONDS`, default `5.0`.
- Failure: `ClassifierUnavailable` → fail open to Gemini.
- Owner: `app/services/jev.py`.
- Worker: `app/workers/classifier.py`.

### 10.3 Receipt auto-categorization (implemented)

- The frontend will send its expense categories (`id`, `name`, `description` from `notes`) with the
  scan, plus an `autoCategorize` flag.
- The backend uses the same Gemini extraction call to return a short category key and confidence.
- The backend maps the key to the real category ID and accepts it only at or above
  `RECEIPT_CATEGORY_CONFIDENCE_THRESHOLD` (default `0.7`).
- Completed results may include `categoryId` and `categoryConfidence`; no backend DB migration.
- Backend verification: a Food receipt returned `categoryId=cat-food` / confidence `1.0`; a
  bookstore receipt with no matching category returned no `categoryId`.
- The frontend owns the Uncategorized fallback, profile toggle, and category edit UI.
- Spec: `docs/specs/02-ai-providers/2026-10-24-auto-categorization-design.md`.

### 10.4 Fallbacks

Not configured. LiteLLM's `completion` supports fallbacks, but `systemone` does not. Future Gemini
fallbacks can use `completion(fallbacks=[...])`; future Jev fallbacks need a Router or a custom
wrapper. Any fallback design must be a separate spec.

### 10.5 LLM observability (PostHog)

- Transport: `posthog` Python client, server-side only.
- One `$ai_generation` event per real Gemini/Jev call, emitted by the worker.
- Events include provider, model, token counts, cost/source, latency, success/error, job ID,
  `auto_categorize`, and environment.
- Cost: LiteLLM hidden/response cost first, then model price table, then `null`; never silently 0.
- No receipt image, prompt, OCR, merchant, amount, or item values are sent.
- `receipt_job_id` is the trace/session ID. `user_id` is null and `attribution="job_only"` until JWT
  auth provides a user ID.
- Analytics is disabled by default; missing key or `POSTHOG_ENABLED=false` is a no-op.
- PostHog failures are logged and never fail a scan.
- The frontend synthetic `$ai_generation` event was removed.
- Owner: `app/services/analytics.py`; instrumented in both workers/provider clients.

### 10.6 RevenueCat entitlement read

- Transport: `httpx`, `GET https://api.revenuecat.com/v1/subscribers/{app_user_id}`,
  `X-Platform: android`.
- Authentication: the public Google Play SDK key (`goog_...`). The secret key is never used.
- Budget: two attempts of 1.5 s with a 250 ms backoff (3 s total).
- Called by `QuotaService.entitlement(..., sync=True)` only when `profiles.pro_synced_at` is null or
  older than `REVENUECAT_SYNC_TTL_SECONDS`.
- Parsing: RevenueCat v1 entitlement objects carry `expires_date` and `product_identifier`, not
  `is_active`/`will_renew`. Activity is derived from expiry/grace (or explicit fields when present);
  renewal is derived from the matching subscription's `unsubscribe_detected_at` and
  `billing_issues_detected_at`.
- Fail open: timeout, transport error, 5xx, or invalid JSON keeps the stored row and backs off this
  worker for the TTL. A 201 with an empty entitlement or a 404 clears Pro.
- The write compares `pro_synced_at` with the value that was read, so a webhook that lands during
  the RevenueCat request wins instead of being overwritten by stale data.
- The RevenueCat webhook remains the primary writer. The scan path never calls RevenueCat.
- Owner: `app/services/revenuecat.py`.

---

## 11. Configuration

| Var | Current default | Required | Owner |
|---|---|---|---|
| `GEMINI_API_KEY` | none | Yes | Gemini |
| `GEMINI_MODEL` | `gemini-3.1-flash-lite` | No | Gemini |
| `VISION_API_KEY` | none | Yes | Inbound auth |
| `REDIS_URL` | none | Yes | Queue/rate limit |
| `SUPABASE_URL` | none | Yes | Job store |
| `SUPABASE_SERVICE_ROLE_KEY` | none | Yes | Job store |
| `SUPABASE_ANON_KEY` | empty | No (page disabled if empty) | Browser Supabase Auth/Edge Function client |
| `ACCOUNT_DELETION_WEB_ENABLED` | `false` | No | Enables the final immediate delete action |
| `RATE_LIMIT_PER_MINUTE` | `30` | No | Rate limit |
| `MAX_IMAGE_BYTES` | `10485760` | No | Image validation |
| `MAX_IMAGE_DIMENSION` | `1600` | No | Image downscale |
| `LOG_LEVEL` | `INFO` | No | Logging |
| `OPENROUTER_JEV_API_KEY` | empty | No (fail-open) | Jev |
| `OPENROUTER_JEV_MODEL` | `typesafe/jev-1.14` | No | Jev |
| `RECEIPT_CLASSIFIER_THRESHOLD` | `0.3` | No | Jev decision |
| `OPENROUTER_TIMEOUT_SECONDS` | `5.0` | No | Jev timeout |
| `RECEIPT_CATEGORY_CONFIDENCE_THRESHOLD` | `0.7` | No | Gemini category decision |
| `POSTHOG_ENABLED` | `false` | No | LLM observability |
| `POSTHOG_PROJECT_API_KEY` | empty | No | PostHog server key |
| `POSTHOG_HOST` | `https://us.i.posthog.com` | No | PostHog host |
| `ENVIRONMENT` | `development` | No | PostHog event property |
| `REVENUECAT_API_KEY` | empty | No (sync disabled) | RevenueCat read; must start with `goog_` |
| `REVENUECAT_SYNC_TTL_SECONDS` | `300` | No | Stale-entitlement threshold |
| `REVENUECAT_TIMEOUT_SECONDS` | `3.0` | No | RevenueCat total budget |
| `METRICS_PORT` | `0` (disabled) | No | Internal `/metrics` listener port |
| `METRICS_ADDR` | `127.0.0.1` | No | Internal `/metrics` bind address |

> `OPENROUTER_JEV_API_KEY`, `OPENROUTER_JEV_MODEL`, `RECEIPT_CLASSIFIER_THRESHOLD`,
> `OPENROUTER_TIMEOUT_SECONDS`, `RECEIPT_CATEGORY_CONFIDENCE_THRESHOLD`, the PostHog settings, and
> the RevenueCat sync settings are implemented in `app/core/config.py`. PostHog is disabled unless
> `POSTHOG_ENABLED=true` and a project API key are present. Entitlement sync is disabled unless
> `REVENUECAT_API_KEY` starts with `goog_`.
>
> `METRICS_PORT` and `METRICS_ADDR` gate the internal `/metrics` listener. Compose sets
> `METRICS_PORT` per service and `METRICS_ADDR=0.0.0.0` inside each container; host bindings are
> published on `127.0.0.1` only. Native runs default to loopback with the listener disabled.

Rules:

- Configuration is loaded only through `app/core/config.py`.
- No `os.getenv()` calls outside config.
- Keys are server-side only and must never appear in logs, errors, or client responses.
- `.env` is gitignored. `.env.example` must contain placeholders only.

---

## 12. Deployment

- Docker Compose (`docker-compose.yaml` at the repository root) runs `api`, `classifier`, `worker`,
  and `redis`.
- The `classifier` service uses the same image and consumes `receipt:classify`.
- Supabase is external.
- The API health endpoint is `GET /api/v1/health`.
- The API image also serves `GET /privacy` from `app/static/privacy.html` and `GET /delete-account`
  plus `/delete-account/assets/*` from `app/static/delete-account.html`. `GET /` returns the
  plain-text placeholder `PrettyCash`. Cloudflare routes `prettycash.app` to port 8000;
  `api.prettycash.app` stays routed to the same service until the mobile app ships the new base URL.
- The Docker image installs runtime dependencies with `uv sync --frozen --no-dev`.
- Adding a runtime dependency requires rebuilding the image and refreshing `uv.lock`.
- Metrics: every process serves an internal `/metrics` listener (`9270` API, `9271` classifier,
  `9272` `worker` (extractor)). Compose sets `METRICS_ADDR=0.0.0.0` inside each container and
  publishes only loopback host bindings (`127.0.0.1:9270:9270`, `127.0.0.1:9271:9271`,
  `127.0.0.1:9272:9272`), so the listeners are published on the host loopback. Cloudflare must
  never route these ports, and the public API has no `/metrics` route.
- Docker host-port allocation is fail-fast: a busy `9270`-`9272` prevents that container from
  starting. The deploy workflow preflights those ports before `docker compose down` and verifies
  the metrics endpoints after `up`.
- No secrets are baked into the image.

---

## 13. Testing

- Framework: pytest, `httpx.AsyncClient` + `ASGITransport` for API tests, `fakeredis` for Redis.
- Provider clients use injected fake callables (`completion_fn` / `systemone_fn`).
- Fakes live in `tests/conftest.py` or the relevant test module.
- Unit tests never call external providers.
- Commands: `uv run pytest` and `uv run ruff check .`.
- Live smoke tests are manual and require real credentials. Both providers were verified live:
  Gemini returned a parsed receipt, and Jev returned `noul=0.01` for a non-receipt and `0.99` for
  a receipt.
- Auto-categorization was verified live: a Food receipt returned `categoryId=cat-food` /
  confidence `1.0`; a bookstore receipt with no matching category returned no `categoryId`; an API
  scan with `autoCategorize: false` returned no category fields.
- PostHog tests use an injected fake client and assert the `$ai_generation` payload, cost/token
  extraction, error events, no receipt content, and failure isolation. Real Gemini/Jev calls were
  verified to produce usage/cost metadata; no live PostHog project key is configured locally.
- Metrics tests read `prometheus_client.generate_latest()` for exported names/labels and use
  `REGISTRY.get_sample_value(...)` with before/after deltas because the default registry is
  process-global. `METRICS_PORT=0` keeps the metrics listener off under pytest.
- Metrics coverage asserts metric names, bounded labels (full route templates, normalized
  methods, status classes, and known outcome enums), and that raw job IDs, user data, and receipt
  content never appear in labels.
- The Pi rollout checklist (rebuild the stack, scrape `9270`-`9272`, confirm Prometheus targets
  `UP`, run one scan, and confirm public `/metrics` is not served) is manual and is not
  automated coverage.
- Compose changes are validated with `docker compose -f docker-compose.yaml config -q`.

Every behavior change needs a test at its layer. Worker tests use fake services; API tests do not
call real Redis/Supabase/providers.

---

## 14. Security

- Inbound auth: constant-time Bearer comparison against `VISION_API_KEY`.
- Rate limiting: Redis counter per API key.
- Image limits: max bytes and max dimension; unsupported/failed decode → `INVALID_IMAGE`.
- Provider errors are sanitized; raw provider bodies and keys never reach clients.
- Supabase uses the service-role key only server-side; RLS does not protect backend access.
- `.env` is gitignored.
- `.env.example` now contains placeholders only. Any keys previously committed to git history must
  still be rotated; history is not erased by replacing the file.
- The public deletion page uses PKCE magic links, `shouldCreateUser=false`, an MFA guard, and
  approval before the final action. It never renders the service-role key, uses `no-store` and a
  strict CSP, and does not delete on a GET.
- The external `delete-account` Edge Function CORS must be restricted to the production and local
  web origins before the page's final delete action is enabled.
- Workers skip a queued job when its `receipt_jobs` row no longer exists, so a purge cannot be
  followed by provider calls or analytics for that job.
- Metrics listeners are published on the host loopback only: native runs default to
  `METRICS_ADDR=127.0.0.1`, Compose sets `METRICS_ADDR=0.0.0.0` only inside the container and
  publishes `127.0.0.1:9270-9272`, and `/metrics` is never routed through Cloudflare or the public
  API.
- Metric labels contain no user ID, job ID, email, IP, receipt content, prompt text, or raw
  provider error messages.
- Existing host exposure of Redis (`6379:6379` without auth) and the API port is a pre-existing
  follow-up, separate from the metrics work; it is not evidence of a full host-exposure audit.

---

## 15. Change Process (Mandatory)

Before creating, writing, or implementing any spec:

1. Read `AGENT.md` first, then this file.
2. Read the relevant existing spec/plan and check the current-vs-target state.
3. Add an **Architecture alignment** section to the spec that lists:
   - layers/components touched,
   - new dependencies or boundaries,
   - data/queue/schema changes,
   - current behavior vs target behavior.
4. If the spec introduces a new component, dependency, queue, table, provider, or layer boundary,
   update this file **before** implementation.
5. Write the implementation plan in `docs/plans/<NN-section>/` and link it from the section MOC.
6. Implement with tests.
7. After implementation, update this file:
   - move the change from "Approved Target" to "Current Runtime",
   - update diagrams, API contract, data storage, config, deployment, and testing,
   - update the spec/plan index,
   - append an architecture change-log entry,
   - update `README.md` if user-facing behavior changed.
8. Run `uv run pytest` and `uv run ruff check .`.

A spec must never silently change the architecture. If the architecture must change, this document
changes with the spec, not after the fact.

---

## 16. Known Debt and Deviations

| Item | Impact | Resolution |
|---|---|---|
| API schema imports `ReceiptDraft` from a provider-coupled service | API loads service module; future tight coupling | Move shared schemas to a dedicated module |
| Remote migration history does not match local versions | `supabase db push` refuses until reconciled | `supabase db pull` or `supabase migration repair` |
| No retries/dead-letter queue | Provider failures end as `failed` | Future reliability spec |
| One Gemini worker | Serial extraction throughput | Scale or add workers when needed |
| Migrations are manual | Deployment can drift from code | Add a migration step/runbook |
| Keys may remain in git history | Credential exposure | Rotate keys independently of the file cleanup |
| Frontend auto-categorization on-device verification is pending | Automated frontend/backend coverage passes | Run the sibling spec §11.2 checklist |
| PostHog user attribution is job-only | No per-user cost attribution until JWT auth | Subscription/API-auth spec |
| PostHog is disabled by default | No production events until configured | Set `POSTHOG_ENABLED=true` and a project key |
| Live account-deletion Edge Functions/schema are not vendored here | The web flow calls the live `delete-now`; this checkout cannot reproduce the purge | Reconcile with `supabase db pull` and vendor the functions before enabling web deletion |
| Web deletion is feature-flagged off | Play submission still needs the live URL and Data deletion field | Complete the cross-repo prerequisites, enable the flag, verify, then submit |
| No post-deletion email or branded support address | Users rely on the on-screen confirmation; support is Gmail | Add a transactional email provider and branded support in a follow-up |

---

## 17. Spec and Plan Index

### Section maps (Obsidian)

Every spec/plan/MOC uses YAML frontmatter and `[[wiki-links]]`. Open the repository root as an
Obsidian vault; these notes are the graph entry points.

- [[SPECS]] / [[PLANS]] — top-level maps of content.
- [[API]] / [[API-PLANS]] — API contract and initial receipt analysis.
- [[AI-PROVIDERS]] / [[AI-PROVIDERS-PLANS]] — Gemini, Jev, and LiteLLM.
- [[QUEUES-AND-WORKERS]] / [[QUEUES-AND-WORKERS-PLANS]] — queues, workers, job lifecycle, and
  storage changes.
- [[WEB-CONTENT]] / [[WEB-CONTENT-PLANS]] — public, non-API pages served by the API.
- [[SUBSCRIPTIONS]] — RevenueCat entitlement source, webhook, and lazy sync.
- [[OBSERVABILITY]] / [[OBSERVABILITY-PLANS]] — Prometheus metrics and operational visibility.

Only sections with actual documents have folders. Folders use a two-digit ordinal (`01-` through
`06-`) so specs and plans sort in the same order. Data storage, deployment, configuration,
testing, and security currently live in this architecture note and are linked from the section MOCs;
they do not have separate spec folders yet.

| Folder | Architecture section |
|---|---|
| `docs/specs/01-api/` / `docs/plans/01-api/` | §8 API Contract |
| `docs/specs/02-ai-providers/` / `docs/plans/02-ai-providers/` | §10 AI Provider Integrations |
| `docs/specs/03-queues-and-workers/` / `docs/plans/03-queues-and-workers/` | §5 Queue/Worker layers, §7 Request and Data Flow, §9 Data Storage |
| `docs/specs/04-web-content/` / `docs/plans/04-web-content/` | §8 API Contract, §12 Deployment |
| `docs/specs/05-subscriptions/` / `docs/plans/05-subscriptions/` | §8 API Contract, §9 Data Storage, §10 AI Provider Integrations, §11 Configuration |
| `docs/specs/06-observability/` / `docs/plans/06-observability/` | §3 Current Runtime, §11 Configuration, §12 Deployment, §13 Testing, §14 Security |

### Documents

| Document | Type | Status | Architecture impact |
|---|---|---|---|
| `docs/specs/01-api/2026-09-13-prettycash-backend-receipt-analysis-design.md` | Spec | Implemented; Gemini transport migrated to LiteLLM | Initial API + Gemini extraction |
| `docs/specs/01-api/2026-10-24-receipt-analysis-idempotency-design.md` | Spec | Implemented | `Idempotency-Key`, `request_id`, duplicate-job reuse |
| `docs/specs/03-queues-and-workers/2026-09-13-prettycash-backend-redis-queue-design.md` | Spec | Implemented | Async queue + Supabase job store |
| `docs/specs/02-ai-providers/2026-10-22-receipt-classification-design.md` | Spec | Implemented and verified | Classifier queue/worker, `rejected`, Jev score |
| `docs/specs/02-ai-providers/2026-10-22-litellm-migration-design.md` | Spec | Implemented and verified | Provider calls via LiteLLM |
| `docs/specs/02-ai-providers/2026-10-24-auto-categorization-design.md` | Spec | Implemented | Gemini category selection, queue fields, confidence threshold |
| `docs/specs/02-ai-providers/2026-10-31-posthog-llm-observability-design.md` | Spec | Implemented (job-only attribution) | `$ai_generation` events, usage/cost, latency, failure isolation |
| `docs/specs/04-web-content/2026-11-15-privacy-policy-page-design.md` | Spec | In progress | Public `GET /privacy` HTML page and plain-text `GET /` placeholder |
| `docs/specs/04-web-content/2026-12-12-public-account-deletion-page-design.md` | Spec | In progress | Public `GET /delete-account`, real magic-link email, feature-flagged `delete-now` |
| `docs/specs/05-subscriptions/2026-12-12-revenuecat-entitlement-sync-design.md` | Spec | Implemented | Lazy RevenueCat entitlement sync and `profiles.pro_synced_at` |
| `docs/specs/06-observability/2026-12-14-prometheus-metrics-design.md` | Spec | Implemented | Prometheus metrics on host-loopback-published listeners for the API and both workers |
| `docs/plans/01-api/2026-09-13-prettycash-backend-receipt-analysis.md` | Plan | Implemented | Initial API + Gemini extraction |
| `docs/plans/01-api/2026-10-24-receipt-analysis-idempotency.md` | Plan | Implemented | `Idempotency-Key`, `request_id`, duplicate-job reuse |
| `docs/plans/03-queues-and-workers/2026-09-13-prettycash-backend-redis-queue.md` | Plan | Implemented | Async queue + Supabase job store |
| `docs/plans/02-ai-providers/2026-10-22-receipt-classification.md` | Plan | Implemented | Classifier queue/worker, `rejected`, Jev score |
| `docs/plans/02-ai-providers/2026-10-22-litellm-migration.md` | Plan | Implemented | Provider calls via LiteLLM |
| `docs/plans/02-ai-providers/2026-10-24-auto-categorization.md` | Plan | Implemented | Gemini category selection, queue fields, confidence threshold |
| `docs/plans/02-ai-providers/2026-10-31-posthog-llm-observability.md` | Plan | Implemented | `$ai_generation` events, usage/cost, latency, failure isolation |
| `docs/plans/04-web-content/2026-11-16-privacy-policy-page.md` | Plan | In progress | Public `GET /privacy` HTML page and plain-text `GET /` placeholder |
| `docs/plans/04-web-content/2026-12-12-public-account-deletion-page.md` | Plan | In progress | Milestone 1 page + real email verification; worker guard; cascade migration |
| `docs/plans/05-subscriptions/2026-12-12-revenuecat-entitlement-sync.md` | Plan | Implemented | Lazy RevenueCat entitlement sync and `profiles.pro_synced_at` |
| `docs/plans/06-observability/2026-12-14-prometheus-metrics.md` | Plan | Implemented | Implementation plan for Prometheus metrics, listeners, and tests |

The Prometheus metrics implementation is complete. The Pi rollout checklist in the spec/plan is
manual, is not automated coverage, and remains outstanding until it is run on the Pi.

The frontend synthetic `$ai_generation` event was removed as part of the PostHog observability
implementation. The frontend auto-categorization spec in the sibling repo is implemented; on-device
manual checks are outstanding:
`PrettyCash/docs/superpowers/specs/2026-10-24-auto-categorization-design.md`.

---

## 18. Architecture Change Log

| Date | Change | Spec/Plan |
|---|---|---|
| 2026-10-22 | Initial architecture document; records current runtime and approved target | This document |
| 2026-10-22 | Approved classifier architecture (not implemented) | `2026-10-22-receipt-classification-design.md` |
| 2026-10-22 | Approved LiteLLM migration (not implemented) | `2026-10-22-litellm-migration-design.md` |
| 2026-10-22 | Docs restructured by architecture section; `AGENT.md` moved to repo root; Obsidian MOCs added | This document |
| 2026-10-22 | Section folders numbered `01-`, `02-`, `03-` in specs and plans | This document |
| 2026-10-22 | Implemented classifier queue/worker, `rejected` status, classifier columns; verified end-to-end | `2026-10-22-receipt-classification-design.md` |
| 2026-10-22 | Implemented LiteLLM migration for Gemini and Jev; verified both providers live | `2026-10-22-litellm-migration-design.md` |
| 2026-10-22 | Applied `0002_add_classifier_columns.sql` directly; remote migration history mismatch noted | This document |
| 2026-10-24 | Approved Gemini receipt auto-categorization (not implemented) | `2026-10-24-auto-categorization-design.md` |
| 2026-10-24 | Implemented backend auto-categorization (queue fields, Gemini key/confidence, threshold); verified live | `2026-10-24-auto-categorization-design.md` |
| 2026-10-24 | Implemented frontend auto-categorization (profile toggle, category payload, Uncategorized fallback, category edit); migration applied; on-device checks pending | Sibling `PrettyCash` auto-categorization spec |
| 2026-10-24 | Added `Idempotency-Key` support, `receipt_jobs.request_id` unique index, and duplicate-job reuse; migration applied | `2026-10-24-receipt-analysis-idempotency-design.md` |
| 2026-10-31 | Implemented PostHog `$ai_generation` observability for Gemini/Jev with job-only attribution; removed frontend synthetic event | `2026-10-31-posthog-llm-observability-design.md` |
| 2026-11-16 | Added public `GET /privacy` serving the static privacy policy from the API image | `2026-11-15-privacy-policy-page-design.md` |
| 2026-11-16 | Added plain-text `GET /` placeholder so the bare domain no longer returns the JSON 404 envelope | `2026-11-15-privacy-policy-page-design.md` |
| 2026-12-12 | Implemented lazy RevenueCat entitlement sync on `GET /billing/entitlement`: `profiles.pro_synced_at`, 300 s TTL, 3 s budget, fail-open; webhook resets the TTL | `2026-12-12-revenuecat-entitlement-sync-design.md` |
| 2026-12-12 | Added public `GET /delete-account` with the PrettyCash brand, real Supabase PKCE magic-link email, MFA guard, CSP/`no-store`, and feature-flagged `delete-now` | `2026-12-12-public-account-deletion-page-design.md` |
| 2026-12-12 | Workers skip queued jobs whose `receipt_jobs` row was deleted; added `receipt_jobs.user_id` cascade/index migration | `2026-12-12-public-account-deletion-page-design.md` |
| 2026-12-12 | Privacy policy now discloses immediate web deletion, the 30-day in-app grace period, and retained records | `2026-12-12-public-account-deletion-page-design.md` |
| 2026-12-14 | Implemented Prometheus metrics for the API, classifier, and `worker` (extractor): internal `/metrics` listeners on `9270`-`9272`, HTTP/queue/job/LLM/Supabase/RevenueCat instrumentation, worker heartbeat, Compose loopback bindings, and deploy preflight | `2026-12-14-prometheus-metrics-design.md`, `2026-12-14-prometheus-metrics.md` |

Append a new row for every implemented architectural change. Do not rewrite history.

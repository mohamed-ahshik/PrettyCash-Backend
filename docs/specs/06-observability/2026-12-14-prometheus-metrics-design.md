---
title: "Prometheus Metrics for the Backend"
type: spec
status: implemented
date: 2026-12-14
section: observability
tags:
  - prettycash
  - spec
  - observability
  - prometheus
  - metrics
---

# PrettyCash Backend — Prometheus Metrics (Design)

**Date:** 2026-12-14
**Status:** Implemented 2026-12-14
**Implementation status:** Implemented 2026-12-14; manual Pi rollout checklist pending.

---

## Related

- Architecture: [[ARCHITECTURE#3. Current Runtime (Implemented)|Current Runtime]],
  [[ARCHITECTURE#5. Layer Responsibilities and Dependency Rules|Layer Responsibilities]],
  [[ARCHITECTURE#10.5 LLM observability (PostHog)|LLM observability]],
  [[ARCHITECTURE#11. Configuration|Configuration]],
  [[ARCHITECTURE#12. Deployment|Deployment]],
  [[ARCHITECTURE#13. Testing|Testing]],
  [[ARCHITECTURE#14. Security|Security]],
  [[ARCHITECTURE#16. Known Debt and Deviations|Known Debt]]
- Section: [[OBSERVABILITY]]
- Plan: `docs/plans/06-observability/2026-12-14-prometheus-metrics.md`
- Related specs: PostHog LLM observability
  (`docs/specs/02-ai-providers/2026-10-31-posthog-llm-observability-design.md`),
  Redis queue design (`docs/specs/03-queues-and-workers/2026-09-13-prettycash-backend-redis-queue-design.md`),
  RevenueCat entitlement sync (`docs/specs/05-subscriptions/2026-12-12-revenuecat-entitlement-sync-design.md`)

## Architecture Alignment

Read `docs/prettycash-backend-architecture/ARCHITECTURE.md` before implementation.

- **Layers touched:** `app/core/` (metric definitions, scrape-server helper, primitive record
  helpers), `app/api/` (HTTP middleware, route-template resolver, route counters, exception
  counters), `app/workers/` (job and LLM instrumentation, heartbeat), `app/services/revenuecat.py`
  (outbound timing/outcomes), `app/store/supabase.py` and `app/services/quota.py` (Supabase
  operation timing/outcomes), `app/queue/base.py` and `app/queue/redis.py` (additive
  `enqueued_at` queue field), `app/main.py` (middleware, lifespan, queue-depth binding),
  `app/core/config.py` (`METRICS_PORT`, `METRICS_ADDR`), Compose, deploy workflow,
  `.env.example`, tests, README, and this architecture note.
- **New runtime dependency:** `prometheus-client`. No new container: the host already runs
  Prometheus and `node_exporter`.
- **New listeners:** one internal HTTP metrics port per process (`9270` API, `9271`
  classifier, `9272` `worker` (extractor)). `9100` is avoided because `node_exporter` owns it;
  `9200` is avoided because it is Elasticsearch's default. Compose publishes each port on the
  host loopback only; the in-container listener binds `0.0.0.0` via `METRICS_ADDR`.
- **New config:** `METRICS_PORT` (`int`, default `0` = disabled, validated `0..65535`) and
  `METRICS_ADDR` (default `127.0.0.1`). Compose sets `METRICS_ADDR=0.0.0.0` inside the
  containers and hardcodes one port per service.
- **Queue message change:** additive optional `enqueued_at` and `queue_entered_at`
  epoch-seconds fields. `enqueued_at` is the original API enqueue time (end-to-end latency);
  `queue_entered_at` is refreshed by every queue producer (per-stage wait). Old messages
  without either field are accepted and simply do not produce those latency samples. No
  status or API contract change.
- **Current behavior vs target (approval-time context):** before implementation, the only
  application-level observability was PostHog `$ai_generation` events (disabled by default) and
  logs. The implemented target is Prometheus-visible API, queue, job, LLM, external-call,
  worker-liveness, and process metrics from all three backend processes.
- **Boundary preserved:** metric definitions and primitive recording live in
  `app/core/metrics.py`; queue keys and Redis clients stay in `app/main.py`/workers, which pass
  primitives or callbacks into core. No business logic moves into the metrics module and
  metrics never change request/job behavior.

## 1. Problem

The host is monitored (`node_exporter` + Prometheus), but the backend is opaque:

- No request rate, error rate, or latency by route.
- No queue backlog for `receipt:classify` or `receipt:queue`.
- No job outcomes, processing duration, queue wait, end-to-end latency, or classifier
  fallback reasons.
- No worker liveness signal; a hung worker still serves `/metrics`.
- No LLM latency/error/token/cost metrics outside optional PostHog events.
- No RevenueCat or Supabase call latency/error visibility.
- No process metrics for the API or either worker.

`ARCHITECTURE.md` previously recorded "No general application metrics/dashboards" as known debt.

## 2. Goals

- Instrument the API, classifier worker, and extractor worker with `prometheus-client`.
- Expose a standard `/metrics` endpoint per process for the existing Prometheus to scrape.
- Cover HTTP, queue depth/health, jobs, queue wait, end-to-end latency, classifier
  decisions/fallbacks, LLM calls, RevenueCat, Supabase client calls, worker liveness, and
  process/runtime metrics.
- Keep the public API and Cloudflare surface unchanged.
- Keep labels bounded and free of user data, job IDs, and receipt content.
- Add tests that assert metric names, labels, outcomes, and increments.

## 3. Non-goals

- Grafana dashboards or alert-rule files in this repository. The design includes example
  PromQL; dashboard JSON is a follow-up.
- `redis_exporter` and host exporters. `node_exporter` already runs on the Pi.
- Distributed tracing (OpenTelemetry), log aggregation, or Sentry.
- Pushgateway or a metrics sidecar.
- Multiprocess metrics for `uvicorn --workers`. The backend runs one process per container
  today; this constraint is documented for the future.
- Stale-row detection for jobs orphaned by a crash after `BRPOP`/`mark_processing` and before
  a terminal write. Worker heartbeat, queue depth, `start_failed`, and `write_failed` make
  most failures visible, but a dedicated `receipt_jobs` stale-status gauge is a follow-up.
- A containerized Prometheus deployment. The supported deployment is the existing host
  Prometheus scraping loopback ports.
- Cloudflare edge analytics or Supabase server-internal metrics.

## 4. Approaches Considered

1. **`/metrics` on the public FastAPI port (8000), scraped through `prettycash.app`.**
   Rejected: it publishes internals to the internet, and the workers still have no HTTP
   surface.
2. **A sidecar exporter that inspects Redis/Supabase and the API.** Rejected: duplicate
   sources of truth, extra container, and no process-level data from the workers.
3. **Chosen: `prometheus-client` in every process with a dedicated internal metrics port.**
   Each process serves its own default registry with `start_http_server`; Compose publishes
   the ports on `127.0.0.1` for the host Prometheus. Queue depth is a scrape-time gauge owned
   by the API. This covers every metric the process can observe without changing the public
   surface.

## 5. Design

### 5.1 Dependency and module layout

- Add `prometheus-client` as a runtime dependency; refresh `uv.lock`.
- Create `app/core/metrics.py`:
  - all `Counter`, `Gauge`, `Histogram`, and `Info`/build-gauge definitions;
  - `start_metrics_server(port, addr)`;
  - `record_llm_call(...)` taking primitive values (no `app.services` import);
  - `track_supabase(operation)` context manager yielding a mutable `SupabaseOperation`;
  - `set_build_info(service, version, environment)`;
  - queue-depth binding that receives primitive provider callables and **lazily registers**
    the queue gauges on first bind, so worker processes never export them.
- Create `app/api/middleware.py`:
  - pure ASGI `MetricsMiddleware`;
  - route-template resolver built once per app.
- Queue ownership stays in `app/main.py` and workers: core never imports
  `app.queue.*` or `app.services.*`.
- Workers adapt `LLMCallRecord` to `record_llm_call(...)` primitives; the adapter lives in
  `app/workers/` or `app/services/analytics.py`, both of which may import core.

### 5.2 Exposure and configuration

- `Settings.metrics_port: int = Field(default=0, ge=0, le=65535)` (`METRICS_PORT`). `0`
  disables the listener. Metric definitions and instrumentation remain active; only the HTTP
  listener is gated.
- `Settings.metrics_addr: str = "127.0.0.1"` (`METRICS_ADDR`). Native runs bind loopback by
  default; Compose sets `0.0.0.0` because Docker forwards to the container interface.
- API: start the listener from the FastAPI lifespan when the port is non-zero; store the
  server handle in `app.state` and shut it down in lifespan teardown. Tests use
  `httpx.ASGITransport` (no lifespan) and pin `METRICS_PORT=0`.
- Workers: call `start_metrics_server(settings.metrics_port, settings.metrics_addr)` in
  `main()` before the dequeue loop.
- Compose hardcodes each service, with no `${METRICS_PORT}` interpolation:

  | Service | `METRICS_PORT` | `METRICS_ADDR` | Host binding |
  |---|---|---|---|
  | `api` | `9270` | `0.0.0.0` | `127.0.0.1:9270:9270` |
  | `classifier` | `9271` | `0.0.0.0` | `127.0.0.1:9271:9271` |
  | `worker` | `9272` | `0.0.0.0` | `127.0.0.1:9272:9272` |

- **Docker port allocation is fail-fast.** The in-process listener is fail-open, but Docker
  reserves host ports before the container starts. A busy `9270`–`9272` prevents that
  container from starting. The deploy workflow gets a preflight check (`ss -ltn`) before
  `docker compose down`, so a collision cannot take the product down.
- Do not add a Cloudflare route for these ports.
- README gets a ready-to-paste scrape block:

  ```yaml
  scrape_configs:
    - job_name: prettycash-api
      static_configs:
        - targets: ["127.0.0.1:9270"]
    - job_name: prettycash-classifier
      static_configs:
        - targets: ["127.0.0.1:9271"]
    - job_name: prettycash-worker
      static_configs:
        - targets: ["127.0.0.1:9272"]
  ```

- The containerized-Prometheus topology is unsupported for now: it would require a fixed
  Compose network that survives `docker compose down`/`up`. Documented as a follow-up.

### 5.3 HTTP metrics

`MetricsMiddleware` is a pure ASGI middleware. It records after the downstream app returns
and also handles unhandled exceptions:

- Route labels use the **full** template, resolved from the app's route tree at creation.
  FastAPI/Starlette `scope["route"].path` is only `/health`, not `/api/v1/health`, and
  `/docs` has no `scope["route"]`, so the middleware must not rely on it directly.
- The resolver walks included routers (their prefixes), `APIRoute`s, plain `Route`s, and
  `Mount`s once per app, and maps the matched route object to a full template. A compiled
  path-regex fallback covers 405 responses and routes that do not set `scope["route"]`.
  Exact app-level paths (`/`, `/privacy`, `/delete-account`, `/docs`, `/openapi.json`,
  `/redoc`) and the `/delete-account/assets/{path}` mount are covered. Anything else is
  `route="unmatched"`.
- `method` is normalized to `GET`, `POST`, `PUT`, `PATCH`, `DELETE`, `HEAD`, `OPTIONS`, or
  `other` so a client cannot create unbounded series.
- Unhandled exceptions are recorded as `status="500"` and re-raised so Starlette's
  `ServerErrorMiddleware` still produces the response. `asyncio.CancelledError` is re-raised
  without being counted as a 5xx. `in_flight` is decremented in `finally`.
- `prettycash_api_errors_total` remains **AppError-only**. 404/405/500 status coverage comes
  from `prettycash_http_requests_total`.

| Metric | Type | Labels |
|---|---|---|
| `prettycash_http_requests_total` | counter | `method`, `route`, `status` |
| `prettycash_http_request_duration_seconds` | histogram | `method`, `route`, `status_class` |
| `prettycash_http_requests_in_flight` | gauge | none |

- HTTP histogram buckets: `0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10`.
- `status_class` is `1xx`–`5xx` (six bounded values), not the full status, keeping cardinality
  lower while separating success from failure latency.

Error counters are incremented in the existing exception handlers:

| Metric | Type | Labels |
|---|---|---|
| `prettycash_api_errors_total` | counter | `code` (`AppError` code) |
| `prettycash_validation_failures_total` | counter | none |
| `prettycash_unhandled_errors_total` | counter | none |

### 5.4 API operation metrics

| Metric | Type | Labels | Source |
|---|---|---|---|
| `prettycash_job_requests_total` | counter | `result=created\|duplicate` | analyze route |
| `prettycash_image_processing_seconds` | histogram | `outcome=success\|error` | around `decode_and_process` |
| `prettycash_enqueue_errors_total` | counter | `queue=classify\|extract` | analyze route and classifier `_forward` |
| `prettycash_revenuecat_webhook_events_total` | counter | `type`, `outcome` | webhook route |

- Image buckets: `0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5`.
- Webhook `type` is a known RevenueCat event (`INITIAL_PURCHASE`, `RENEWAL`,
  `UNCANCELLATION`, `PRODUCT_CHANGE`, `CANCELLATION`, `EXPIRATION`,
  `SUBSCRIPTION_PAUSED`) or `other`; pre-parse outcomes use `type="none"`.
- Webhook outcomes: `applied` (a profile row was updated), `no_profile` (update matched no
  row), `ignored` (unknown type or missing `app_user_id`), `unauthorized`, `invalid`
  (unparseable JSON), `error` (the profile update raised). Failure outcomes are recorded
  immediately before the existing exception or 204 behavior is preserved.

### 5.5 Queue metrics

The **API process is the sole owner** of queue-depth metrics. Workers never bind them and do
not export them: `bind_queue_depth` lazily registers the queue gauges on its first call, which
only the API lifespan makes. Each queue therefore has exactly one series and the backlog
remains visible when a worker dies.

- `prettycash_queue_depth{queue="classify"|"extract"}` gauge, evaluated at scrape time with
  `LLEN receipt:classify` and `LLEN receipt:queue` through a dedicated Redis client with
  short connect/read timeouts.
- `prettycash_redis_up` gauge: `1` when both reads succeed, `0` otherwise.
- On a Redis error the depth sample is `NaN` and `prettycash_redis_up` is `0`; alerts must
  use `prettycash_redis_up`/`absent()`, not only `prettycash_queue_depth`.
- `prettycash_queue_depth_read_errors_total` counter.
- `prettycash_dequeue_errors_total{stage="classifier"|"extract"}` counter in each worker loop.

### 5.6 Job metrics

| Metric | Type | Labels |
|---|---|---|
| `prettycash_job_processing_seconds` | histogram | `stage`, `outcome` |
| `prettycash_jobs_total` | counter | `stage`, `outcome` |
| `prettycash_job_failures_total` | counter | `stage`, `code` |
| `prettycash_job_queue_wait_seconds` | histogram | `stage` |
| `prettycash_job_e2e_seconds` | histogram | `stage`, `outcome` |
| `prettycash_classifier_decisions_total` | counter | `decision=accept\|reject` |
| `prettycash_classifier_noul` | histogram | none |
| `prettycash_classifier_fallbacks_total` | counter | `reason` |
| `prettycash_worker_last_activity_timestamp_seconds` | gauge | `stage` |

- Job outcomes: `completed`, `failed`, `rejected`, `forwarded`, `skipped_deleted`,
  `start_failed`, `write_failed`.
  - `completed`/`failed`/`rejected` mean the terminal write succeeded.
  - `forwarded` means the classifier republished the job.
  - `skipped_deleted` means `mark_processing` returned `False`.
  - `start_failed` means `mark_processing` raised; the row may remain `pending`.
  - `write_failed` means a terminal write raised; the row may remain `processing`.
  - A crash after dequeue before any of these is not counted; see Non-goals.
- Job duration is recorded for every outcome, so failure latency is not mixed with success.
- Queue wait is measured from `Job.queue_entered_at` to `mark_processing`; end-to-end latency
  is measured from `enqueued_at` to the terminal write. Missing timestamps skip the sample.
  `queue_entered_at` is refreshed by every queue producer, so classifier time is not counted
  as extractor queue wait.
- `worker_last_activity` is set after every dequeue attempt (including empty polls) and after
  each job. A worker hung inside a provider call stops updating it. Alert with
  `time() - prettycash_worker_last_activity_timestamp_seconds > 300`.
- Job buckets: `0.1, 0.25, 0.5, 1, 2.5, 5, 10, 20, 30, 60, 120`.
- Queue-wait buckets: `0.1, 0.5, 1, 2.5, 5, 10, 30, 60, 120, 300`.
- E2E buckets: `1, 2.5, 5, 10, 20, 30, 60, 120, 300, 600`.
- `noul` buckets: `0.01, 0.05, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9,
  0.95, 0.99, 1.0`.
- `reason` values come from the existing bounded fallback strings (for example
  `invalid_base64`, `Jev request failed`, `Unexpected Jev response`, exception class names).
- A classifier forward-enqueue failure increments `prettycash_enqueue_errors_total{
  queue="extract"}` and records the existing `failed` outcome.

### 5.7 LLM metrics

Workers always install an `on_llm_call` callback. It records Prometheus metrics and, when
analytics is enabled, forwards the same record to PostHog. Metrics do not depend on PostHog
being enabled. The existing `test_process_job_passes_category_fields` expectation changes
from `on_llm_call=None` to a callable.

| Metric | Type | Labels |
|---|---|---|
| `prettycash_llm_calls_total` | counter | `provider`, `model`, `outcome`, `error` |
| `prettycash_llm_call_duration_seconds` | histogram | `provider`, `model`, `outcome` |
| `prettycash_llm_tokens_total` | counter | `provider`, `model`, `kind=input\|output\|total` |
| `prettycash_llm_cost_usd_total` | counter | `provider`, `model` |

- `outcome` is `success` or `error`; `error` is `none`, `provider_unavailable`,
  `invalid_response`, `invalid_score`, or `other`.
- Token and cost samples are recorded only when `LLMCallRecord` has values. When only
  `total_tokens` is present, record `kind="total"`; when input/output are present, record
  both and also total.
- LLM buckets: `0.1, 0.25, 0.5, 1, 2.5, 5, 10, 20, 30, 60`.
- `provider` and `model` are bounded by configuration; an unexpected error string maps to
  `other`.

### 5.8 External call metrics

| Metric | Type | Labels |
|---|---|---|
| `prettycash_revenuecat_requests_total` | counter | `outcome` |
| `prettycash_revenuecat_request_duration_seconds` | histogram | `outcome` |
| `prettycash_supabase_operations_total` | counter | `operation`, `outcome` |
| `prettycash_supabase_operation_duration_seconds` | histogram | `operation`, `outcome` |

- RevenueCat outcomes: `success`, `not_found`, `http_4xx`, `http_5xx`, `transport_error`,
  `invalid_response`.
- RevenueCat samples are **per HTTP attempt**, so a 5xx followed by a successful retry
  records `http_5xx` then `success`. A 2xx response with an empty or missing entitlement is
  `success` (the client treats it as not-Pro), not `invalid_response`.
- RevenueCat buckets: `0.05, 0.1, 0.25, 0.5, 1, 1.5, 3`.
- Supabase outcomes: `success`, `conflict`, `rejected`, `no_profile`, `error`.
  - `jobs.create` records `conflict` for a handled duplicate-key `23505`, not `error`.
  - `auth.get_user` records `rejected` for a 401/403 auth failure and `error` for a
    transport/other failure.
  - `profiles.webhook_update` records `no_profile` when the update returns no row.
  - Everything else is `success` or `error`.
- Supabase samples are **per actual client call**; composite store methods are not wrapped
  twice. `jobs.create` measures the insert attempt and `jobs.find_by_request_id` measures the
  idempotency lookup separately.
- `operation` values are a fixed enum owned by `app/core/metrics.py`:
  `auth.get_user`, `jobs.create`, `jobs.find_by_request_id`, `jobs.mark_processing`,
  `jobs.record_classification`, `jobs.reject`, `jobs.complete`, `jobs.fail`, `jobs.get`,
  `profiles.select`, `profiles.sync_update`, `profiles.webhook_update`.
- Supabase buckets: `0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5`.

### 5.9 Runtime metrics

- `prometheus-client` default collectors provide `process_*` and `python_*` metrics.
- `prettycash_build_info` is a **Gauge** set to `1` with labels `service`, `version`,
  `environment` (not an `Info` object, which would export `..._info`). Version comes from
  `importlib.metadata.version("prettycash-backend")` with a `0.1.0` fallback; the API and
  workers use the same helper.
- Worker heartbeat is defined in 5.6.

### 5.10 Label rules

- `route` is the full route template; never `request.url.path` and never a partial path.
- `method` is one of the fixed set plus `other`.
- `status_class` is `1xx`–`5xx`; `status` on the request counter is numeric.
- Never label with user ID, job ID, email, IP, receipt content, prompt text, or raw error
  messages.
- `model` comes from configuration. `code`, `reason`, and `error` come from bounded enums or
  the existing bounded fallback strings.
- A new label value that can grow with user input is a design change and needs review.

### 5.11 Failure isolation

- Metric recording must never change behavior. `record_llm_call`, queue-depth callbacks, and
  Supabase tracking catch and log metric errors without raising into request/job code.
- Metrics listeners are daemon threads; container exit ends them. The API stores the server
  handle and shuts it down in lifespan teardown.
- Listener startup is fail-open for runtime bind errors: `start_metrics_server` catches
  `OSError`, `ValueError`, and `OverflowError`, logs the address/port at ERROR, and returns
  `None`. The API and workers keep serving; Prometheus reports the target `DOWN`.
- An invalid `METRICS_PORT` value fails pydantic settings validation (a deployment config
  error), not the metrics helper.
- **Docker host-port allocation is separate and fail-fast**: see 5.2 and the deploy preflight.

## 6. Testing

- New `tests/test_metrics.py` checks `prometheus_client.generate_latest()` output as text for
  exported names/labels and uses `REGISTRY.get_sample_value(...)` with before/after deltas
  because the default registry is process-global.
- Tests create apps with `fakeredis` and re-bind the queue provider in each test so no test
  can scrape the real Redis client created by another fixture.
- API tests:
  - a health request increments `prettycash_http_requests_total` with
    `route="/api/v1/health"` and `status="200"`;
  - a job request with a real-looking ID records `route="/api/v1/jobs/{job_id}"` and never
    the raw ID;
  - `/docs`, `/privacy`, `/delete-account`, a static asset, 404, and 405 resolve to their
    expected labels;
  - an arbitrary method such as `FOOBAR` is labelled `other`;
  - a missing-auth request increments `prettycash_api_errors_total{code="UNAUTHORIZED"}`;
  - analyze returns created/duplicate counts, and an enqueue failure increments
    `prettycash_enqueue_errors_total{queue="classify"}`;
  - a deliberately raising route records `status="500"` and still returns the existing 500
    envelope;
  - `GET /metrics` on the public ASGI app returns 404;
  - the default `METRICS_PORT=0` does not start a listener;
  - a lifespan test (with `start_http_server` monkeypatched) asserts the configured port is
    started and shut down;
  - a deliberately occupied port makes `start_metrics_server` log and return `None` without
    raising.
- Worker tests:
  - extraction success → `completed`; provider failure → `failed` with the error code;
  - deleted job → `skipped_deleted`; `mark_processing` exception → `start_failed`;
  - a terminal write that raises → `write_failed`;
  - classifier accept/reject/fallback → decision, noul histogram, fallback reason;
  - forward-enqueue failure → `prettycash_enqueue_errors_total{queue="extract"}`;
  - dequeue exception → `prettycash_dequeue_errors_total`;
  - `worker_last_activity` updates on an empty poll and after a job;
  - queue-wait/e2e samples appear when `queue_entered_at`/`enqueued_at` are present and are
    skipped when absent.
- Webhook tests cover `applied`, `no_profile`, `ignored` (missing user and unknown type),
  `unauthorized`, `invalid` JSON, and `error` when the profile update raises.
- RevenueCat tests assert per-attempt samples, including 5xx-then-success; a 2xx empty
  entitlement is `success`.
- Supabase tests assert operation names, `auth.get_user`, `jobs.create` conflict handling,
  `no_profile`, and that composite store methods are not double-counted.
- LLM tests call the callback with successful and error records and assert calls, duration,
  tokens (including total-only), cost, and `error` labels; another test confirms PostHog also
  receives the record when analytics is enabled.
- Queue tests seed `fakeredis` and assert both `prettycash_queue_depth` values and
  `prettycash_redis_up`; a failing provider yields `up=0` and a `NaN` depth.
- Build-info tests assert the exported name is `prettycash_build_info`.
- Existing `test_process_job_passes_category_fields` is updated to expect a callable.
- Full verification: `uv run pytest`, `uv run ruff check .`, and
  `docker compose -f docker-compose.yaml config -q` (the Compose file is at the repository
  root; the architecture note's `docker/compose.yaml` reference is stale and is corrected as
  part of the docs update).
- Manual rollout checklist (not automated coverage; run on the Pi):
  1. Rebuild and start the stack on the Pi.
  2. Confirm `curl 127.0.0.1:9270/metrics` returns `prettycash_*` metrics and not
     `node_exporter`; repeat for `9271` and `9272`.
  3. Confirm Prometheus marks `prettycash-api`, `prettycash-classifier`, and
     `prettycash-worker` as `UP`.
  4. Run one scan and confirm queue depth, job outcomes, queue wait, e2e latency, and LLM series
     change.
  5. Confirm `GET https://prettycash.app/metrics` is not served by the API (404/Cloudflare,
     never a metrics payload).

## 7. Rollout

1. Merge instrumentation with listeners disabled by default outside Compose.
2. Update `ARCHITECTURE.md` **before** implementation: runtime, layer responsibilities,
   directory map, configuration, deployment, testing, security, debt row, spec/plan index,
   and change log. Also create the plan and its section MOC, update `PLANS.md`, fix the stale
   `docker/compose.yaml` reference, and add `METRICS_PORT`/`METRICS_ADDR` to `.env.example`.
3. Deploy; Compose sets `METRICS_PORT`/`METRICS_ADDR` per service and publishes loopback
   ports. The deploy workflow preflights `9270`–`9272` before `docker compose down` and
   checks the API health endpoint and the three metrics endpoints after `up`.
4. Add the three scrape jobs to the Pi Prometheus config and reload.
5. Verify targets `UP` and the first scan produces expected series.
6. Add dashboards and alerts as a follow-up.
7. Remove the "No general application metrics/dashboards" debt row and append the change log
   entry in `ARCHITECTURE.md` (done with the implementation, not after it).

## 8. Risks and Trade-offs

- **Public exposure is avoided by design.** The public API has no `/metrics` route; Compose
  publishes metrics only on loopback. Native runs default to `127.0.0.1`.
- **Docker port publishing is fail-fast.** A busy host port prevents that container from
  starting; the deploy preflight checks before stopping the running stack. Documented.
- **Route-template resolver uses FastAPI's included-router structure.** FastAPI 0.141 wraps
  included routers; the resolver is covered by regression tests and must be revisited on a
  FastAPI upgrade.
- **Scrape-time Redis call.** A dedicated Redis client with ~1s timeouts bounds it; failures
  set `prettycash_redis_up=0` and `NaN` depth. No request path is affected.
- **Global registry.** One process per container keeps the default registry correct. If
  `uvicorn --workers` is introduced, use `PROMETHEUS_MULTIPROC_DIR` or a separate listener per
  worker; document this in the deployment section.
- **Cardinality.** Full route templates, normalized methods, status classes, providers/models,
  and bounded reasons/errors keep the series count small on a Raspberry Pi.
- **Stuck jobs after a crash.** A job orphaned in `processing`/`pending` by a crash is not
  counted by this design; worker heartbeat plus queue depth catches a dead worker, but a
  stale-row gauge is a follow-up.
- **Existing Redis exposure is out of scope.** `docker-compose.yaml` publishes Redis on
  `6379:6379` without auth. This predates the metrics work and should be fixed separately
  (remove the host publish or bind loopback); it is noted here so the new security claim is
  not mistaken for a full audit.
- **Overhead.** `prometheus-client` and one daemon thread per process add a few MB of memory
  and negligible CPU.

## 9. Security and Privacy

- Metric labels contain no user, job, receipt, or provider-secret data.
- `METRICS_ADDR` defaults to `127.0.0.1`; Compose sets `0.0.0.0` only inside containers and
  publishes host ports on `127.0.0.1`. Metrics are never routed through Cloudflare.
- The public API contract, CSP, auth, and CORS are unchanged.
- If metrics are ever exposed beyond loopback, add authentication or a private network
  allowlist first.
- Existing Redis/API host exposure is tracked as a separate security follow-up (see Risks).

## 10. Example PromQL

```promql
# Request rate by route
sum by (route) (rate(prettycash_http_requests_total[5m]))

# 5xx ratio
sum(rate(prettycash_http_requests_total{status=~"5.."}[5m]))
  / sum(rate(prettycash_http_requests_total[5m]))

# p95 API latency
histogram_quantile(0.95,
  sum by (le, route) (rate(prettycash_http_request_duration_seconds_bucket[5m])))

# Queue backlog and Redis health (API target only)
max by (queue) (prettycash_queue_depth)
prettycash_redis_up == 0

# Job outcomes in the last hour
sum by (stage, outcome) (increase(prettycash_jobs_total[1h]))

# p95 end-to-end job latency
histogram_quantile(0.95,
  sum by (le, stage) (rate(prettycash_job_e2e_seconds_bucket[5m])))

# Worker liveness (fires when a worker stops polling)
time() - prettycash_worker_last_activity_timestamp_seconds > 300

# LLM p95 latency and error ratio
histogram_quantile(0.95,
  sum by (le, provider, model) (rate(prettycash_llm_call_duration_seconds_bucket[5m])))
sum by (provider, model) (rate(prettycash_llm_calls_total{outcome="error"}[5m]))
  / sum by (provider, model) (rate(prettycash_llm_calls_total[5m]))
```

## 11. Open Decisions

None blocking. The supported deployment is the existing host Prometheus scraping loopback
ports; containerized Prometheus and stale-row detection are explicit follow-ups.

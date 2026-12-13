---
title: "Prometheus Metrics Implementation"
type: plan
status: implemented
date: 2026-12-14
section: observability
tags:
  - prettycash
  - plan
  - observability
  - prometheus
  - metrics
---

# Prometheus Metrics — Implementation Plan

**Status:** Implemented 2026-12-14; manual Pi rollout checklist pending (not automated
coverage).

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Instrument the API, classifier, and extractor with `prometheus-client`, expose each process on a host-loopback-published metrics port for the existing Pi Prometheus, and keep the public API unchanged.

**Architecture:** A new `app/core/metrics.py` owns all metric objects and primitive record helpers. `app/api/middleware.py` records HTTP requests with full route templates. `app/main.py` starts the API listener in lifespan, binds a dedicated Redis queue-depth provider, and the workers start their own listeners. Compose publishes `127.0.0.1:9270-9272`; Cloudflare never routes them.

**Tech Stack:** Python 3.12, FastAPI 0.141 / Starlette 1.6, `prometheus-client`, Redis, Supabase, Docker Compose, pytest, ruff, uv.

**Spec:** `docs/specs/06-observability/2026-12-14-prometheus-metrics-design.md`

## Global Constraints

- Add `prometheus-client>=0.21` as a runtime dependency; refresh `uv.lock` with `uv add`.
- `METRICS_PORT` default `0`, validated `0..65535`; `METRICS_ADDR` default `127.0.0.1`.
- Compose ports: API `9270`, classifier `9271`, worker `9272`; host bindings are `127.0.0.1:*`.
- Never add `/metrics` to the public FastAPI app or Cloudflare.
- Labels are bounded: full route templates, normalized methods, status classes, known enums. No user IDs, job IDs, emails, IPs, receipt content, prompts, or raw errors.
- `app/core/metrics.py` must not import `app.services.*` or `app.queue.*`.
- Metric recording and listener bind failures must never change request/job behavior; Docker host-port allocation is separately fail-fast and gets a deploy preflight.
- One uvicorn process per container; do not add multiprocess mode.
- The Compose file is `docker-compose.yaml` at the repository root.
- Update `ARCHITECTURE.md` before implementation, as `AGENT.md` requires.
- Existing API responses, status codes, auth, and queue statuses do not change.

## Review Focus

- A route that raises an unhandled exception still records `status="500"` and returns the existing error envelope; a cancellation is not counted as 5xx.
- Arbitrary paths and methods cannot create unbounded series; `/docs`, static assets, 404, and 405 get correct labels.
- A busy Docker host port cannot silently take the stack down during deploy; the preflight runs before `docker compose down`.
- A Redis outage makes `prettycash_redis_up` 0 while the API keeps serving; queue depth has exactly one owner.
- Supabase 23505 conflicts, auth 401s, and webhook updates matching no profile row are not reported as errors.

---

### Task 1: Architecture, plan index, and config docs baseline

**Files:**
- Modify: `docs/specs/06-observability/2026-12-14-prometheus-metrics-design.md` (status)
- Modify: `docs/prettycash-backend-architecture/ARCHITECTURE.md`
- Modify: `docs/plans/PLANS.md`
- Create: `docs/plans/06-observability/OBSERVABILITY-PLANS.md`
- Modify: `AGENT.md`
- Modify: `.env.example`

**Interfaces:**
- Produces: the approved spec, plan MOC, and architecture/config entries every later task assumes.
- No code interfaces.

- [x] **Step 1: Mark the spec approved**

Change the spec frontmatter `status: in-progress` to `status: approved` and the body status line to
`**Status:** Approved 2026-12-14`.

- [x] **Step 2: Update `ARCHITECTURE.md` for the approved target**

Add or update:
- §3/§4: the metrics listeners and `prometheus-client` as an approved target.
- §5: `app/core/metrics.py` ownership and the core-only rule.
- §6: `app/core/metrics.py` and `app/api/middleware.py` in the directory map; add the
  `06-observability/` spec/plan folders.
- §11: `METRICS_PORT` (default `0`) and `METRICS_ADDR` (default `127.0.0.1`).
- §12: ports `9270-9272`, loopback host bindings, and fix the stale `docker/compose.yaml`
  reference to `docker-compose.yaml`.
- §13: metrics testing expectations.
- §14: loopback-only metrics and the existing Redis/API host-exposure follow-up.
- §16: replace the "No general application metrics/dashboards" debt row with a note that it is
  being implemented (remove it in Task 11).
- §17: add the spec and plan to the index.

Do not add the change-log row yet; Task 11 adds it after implementation.

- [x] **Step 3: Create the plan MOC and update the plan index**

Create `docs/plans/06-observability/OBSERVABILITY-PLANS.md` with frontmatter
(`title: Observability Plans`, `type: moc`, `status: active`, `section: observability`) and a
link to `[[2026-12-14-prometheus-metrics|Prometheus Metrics]]`. Add the `06-observability/`
row to `docs/plans/PLANS.md`.

- [x] **Step 4: Add the config placeholders and refresh AGENT's section list**

Append to `.env.example`:

```dotenv
METRICS_PORT=0
METRICS_ADDR=127.0.0.1
```

Add `05-subscriptions` and `06-observability` to `AGENT.md` §6's current-sections list.

- [x] **Step 5: Verify and commit**

Run:

```bash
git diff --check
grep -n "METRICS_PORT\|METRICS_ADDR\|9270" docs/prettycash-backend-architecture/ARCHITECTURE.md .env.example
```

Expected: no whitespace errors; both variables and the port appear.

```bash
git add docs AGENT.md .env.example
git commit -m "docs: approve prometheus metrics design"
```

---

### Task 2: Dependency, settings, and core metrics foundation

**Files:**
- Modify: `pyproject.toml`, `uv.lock`
- Modify: `app/core/config.py`
- Create: `app/core/metrics.py`
- Test: `tests/test_core.py`, `tests/test_metrics.py`, `tests/conftest.py`

**Interfaces:**
- Produces:
  ```python
  SERVICE_API = "api"
  SERVICE_CLASSIFIER = "classifier"
  SERVICE_WORKER = "worker"

  def package_version() -> str: ...
  def start_metrics_server(port: int, addr: str) -> Any | None: ...
  def set_build_info(service: str, version: str, environment: str) -> None: ...
  def normalize_method(method: str) -> str: ...
  def normalize_error(error: str | None) -> str: ...

  @contextmanager
  def track_supabase(operation: str) -> Iterator[SupabaseOperation]: ...

  class SupabaseOperation:
      outcome: str  # "success" | "conflict" | "rejected" | "no_profile" | "error"

  def record_llm_call(
      *,
      provider: str,
      model: str,
      outcome: str,
      error: str | None,
      duration_seconds: float,
      input_tokens: int | None,
      output_tokens: int | None,
      total_tokens: int | None,
      cost_usd: float | None,
  ) -> None: ...

  def bind_queue_depth(
      provider: Callable[[], Mapping[str, int]] | None
  ) -> None: ...
  ```
- Produces every metric object named in spec §5.3-§5.9.
- Settings gains `metrics_port: int` and `metrics_addr: str`.

- [x] **Step 1: Add the dependency**

Run:

```bash
uv add "prometheus-client>=0.21"
```

Expected: `pyproject.toml` and `uv.lock` update; `uv run python -c "import prometheus_client"` succeeds.

- [x] **Step 2: Write the failing settings and helper tests**

Add to `tests/test_core.py`:

```python
def test_metrics_settings_defaults():
    s = Settings(
        _env_file=None,
        gemini_api_key="g",
        vision_api_key="v",
        redis_url="redis://localhost:6379/0",
        supabase_url="https://example.supabase.co",
        supabase_service_role_key="key",
    )
    assert s.metrics_port == 0
    assert s.metrics_addr == "127.0.0.1"
```

Add a fixture to `tests/conftest.py`:

```python
@pytest.fixture
def metric_value():
    from prometheus_client import REGISTRY

    def value(name: str, labels: dict[str, str] | None = None) -> float | None:
        return REGISTRY.get_sample_value(name, labels or {})

    return value
```

Every test below that asserts a metric takes `metric_value` as a parameter.

Add to the new `tests/test_metrics.py`:

```python
from prometheus_client import REGISTRY, generate_latest

from app.core.metrics import (
    bind_queue_depth,
    normalize_method,
    package_version,
    set_build_info,
    start_metrics_server,
)

def test_package_version_is_non_empty():
    assert package_version()

def test_build_info_exports_without_info_suffix():
    set_build_info("api", "0.1.0", "test")
    text = generate_latest().decode()
    assert 'prettycash_build_info{environment="test",service="api",version="0.1.0"} 1.0' in text
    assert "prettycash_build_info_info" not in text

def test_metrics_port_zero_disables_listener():
    assert start_metrics_server(0, "127.0.0.1") is None

def test_arbitrary_method_is_normalized():
    assert normalize_method("FOOBAR") == "other"
    assert normalize_method("get") == "GET"
```

- [x] **Step 3: Run the tests to verify they fail**

Run:

```bash
uv run pytest tests/test_core.py::test_metrics_settings_defaults tests/test_metrics.py -v
```

Expected: FAIL because the settings fields and metrics module do not exist.

- [x] **Step 4: Implement settings and `app/core/metrics.py`**

Add to `Settings`:

```python
metrics_port: int = Field(default=0, ge=0, le=65535)
metrics_addr: str = "127.0.0.1"
```

Define all metric objects exactly as spec §5.3-§5.9 names and labels them. Use the buckets
listed in the spec. Implement:

- `package_version()` using `importlib.metadata.version("prettycash-backend")`, falling back
  to `"0.1.0"` on `PackageNotFoundError`.
- `start_metrics_server(port, addr)` returning `None` for `port == 0` and on
  `(OSError, ValueError, OverflowError)`, logging the address/port at ERROR.
- `set_build_info(...)` setting the `prettycash_build_info` gauge to `1`.
- `normalize_method(...)` for `GET/POST/PUT/PATCH/DELETE/HEAD/OPTIONS`, else `other`.
- `normalize_error(...)` mapping `None` to `none`, the known set to itself, else `other`.
- `record_llm_call(...)` recording calls/duration/tokens/cost; treat input/output present as
  two samples plus `kind="total"` when total is present; record `kind="total"` when only total
  is present.
- `track_supabase(operation)` yielding a mutable `SupabaseOperation`; on exception set
  `error` and re-raise; always record counter and duration with the final outcome.
- `bind_queue_depth(provider)` with a 1-second snapshot cache and a lock. On first bind it
  creates and registers `prettycash_queue_depth`, `prettycash_redis_up`, and
  `prettycash_queue_depth_read_errors_total`; workers never call it, so those series exist
  only on the API target. The depth gauge returns `float("nan")` and increments
  `prettycash_queue_depth_read_errors_total` when the provider raises or returns `None`;
  `prettycash_redis_up` is `1` only on a successful snapshot. `bind_queue_depth(None)` clears
  the provider but does not re-register or remove the gauges. Use a normal `Counter` for
  `prettycash_job_requests_total`; do not use a private `_NoCreatedCounter` or any
  `prometheus_client.metrics_core` internal.

- [x] **Step 5: Run the tests to verify they pass**

Run:

```bash
uv run pytest tests/test_core.py tests/test_metrics.py -v
uv run ruff check app/core tests/test_metrics.py tests/test_core.py
```

Expected: PASS and clean lint.

- [x] **Step 6: Commit**

```bash
git add pyproject.toml uv.lock app/core/config.py app/core/metrics.py tests/test_core.py tests/test_metrics.py tests/conftest.py
git commit -m "feat: add prometheus metric foundation"
```

---

### Task 3: HTTP middleware, route templates, exception counters, lifespan

**Files:**
- Create: `app/api/middleware.py`
- Modify: `app/main.py`
- Test: `tests/test_metrics.py`

**Interfaces:**
- Consumes: Task 2 metric objects, `normalize_method`, `start_metrics_server`,
  `set_build_info`.
- Produces:
  ```python
  class RouteTemplateResolver:
      def __init__(self, app: FastAPI) -> None: ...
      def label(self, scope: Mapping[str, Any]) -> str: ...

  class MetricsMiddleware:
      def __init__(self, app: ASGIApp, resolver: RouteTemplateResolver) -> None: ...
      async def __call__(self, scope, receive, send) -> None: ...
  ```

- [x] **Step 1: Write the failing middleware tests**

Use the `metric_value` fixture added to `tests/conftest.py` in Task 2. Add
`import httpx`, `import pytest`, and
`from prometheus_client import generate_latest` to `tests/test_metrics.py`. Add tests that
create the app with the existing `client` fixture and assert deltas:

```python
async def test_health_uses_full_route_template(client, metric_value):
    await client.get("/api/v1/health")
    assert metric_value(
        "prettycash_http_requests_total",
        {"method": "GET", "route": "/api/v1/health", "status": "200"},
    ) >= 1

async def test_job_route_never_contains_the_raw_id(client):
    await client.get("/api/v1/jobs/abc123")
    text = generate_latest().decode()
    assert 'route="/api/v1/jobs/{job_id}"' in text
    assert "abc123" not in text

async def test_docs_static_404_and_405_labels(client):
    await client.get("/docs")
    await client.post("/api/v1/health")
    await client.get("/delete-account/assets/delete-account.css")
    await client.get("/nope")
    text = generate_latest().decode()
    assert 'route="/docs"' in text
    assert 'route="/api/v1/health"' in text
    assert 'route="/delete-account/assets/{path}"' in text
    assert 'route="unmatched"' in text

async def test_arbitrary_method_is_labelled_other(client):
    await client.request("FOOBAR", "/api/v1/health")
    text = generate_latest().decode()
    assert 'method="other"' in text
    assert 'method="FOOBAR"' not in text

async def test_unhandled_exception_records_500_then_re_raises(client, metric_value):
    app = client._transport.app

    async def boom():
        raise RuntimeError("boom")

    app.add_api_route("/boom", boom)
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as raw:
        response = await raw.get("/boom")
    assert response.status_code == 500
    assert metric_value(
        "prettycash_http_requests_total",
        {"method": "GET", "route": "unmatched", "status": "500"},
    ) >= 1

async def test_public_metrics_route_is_404(client):
    response = await client.get("/metrics")
    assert response.status_code == 404


class StubResolver:
    def label(self, scope):
        return "unmatched"


async def test_cancellation_is_not_counted(metric_value):
    import asyncio

    from app.api.middleware import MetricsMiddleware

    async def cancelled_app(scope, receive, send):
        raise asyncio.CancelledError

    labels = {"method": "GET", "route": "unmatched", "status": "500"}
    before = metric_value("prettycash_http_requests_total", labels) or 0
    middleware = MetricsMiddleware(cancelled_app, StubResolver())
    scope = {"type": "http", "method": "GET", "path": "/x", "headers": []}
    with pytest.raises(asyncio.CancelledError):
        await middleware(scope, None, None)
    assert (metric_value("prettycash_http_requests_total", labels) or 0) == before
```

- [x] **Step 2: Run the tests to verify they fail**

Run:

```bash
uv run pytest tests/test_metrics.py -v
```

Expected: FAIL because the middleware and resolver do not exist.

- [x] **Step 3: Implement the resolver and middleware**

Implement `RouteTemplateResolver`:

- Walk `app.router.routes` recursively. Duck-type included routers with
  `original_router` and prepend `original_router.prefix`.
- Map `id(route) -> full template` for `APIRoute`s.
- Add exact labels for plain routes (`/`, `/privacy`, `/delete-account`, `/docs`,
  `/openapi.json`, `/redoc`).
- Add a `Mount` label `prefix + route.path + "/{path}"` (display label) and compile its
  matcher from `prefix + route.path + "/{path:path}"` so nested assets match.
- Compile every template with `starlette.routing.compile_path`; keep
  `(regex, template)` patterns sorted most-specific first. `label(scope)` uses
  `scope["route"]` first, then an exact path map, then regex matching, else `unmatched`.

Implement `MetricsMiddleware` as pure ASGI:

- Skip non-HTTP scopes.
- Increment in-flight; decrement in `finally`.
- Wrap `send` to capture `http.response.start` status.
- On `asyncio.CancelledError`, re-raise without recording.
- On any other exception, record `status="500"`, observe duration with `5xx`, and re-raise.
- On success, record the captured status and `status_class` (`1xx`..`5xx`).
- Use `normalize_method` and `resolver.label(scope)`.

- [x] **Step 4: Wire `app/main.py`**

- Add `metrics_port`/`metrics_addr` wiring through a FastAPI lifespan:
  - `server = start_metrics_server(...)`; store in `app.state.metrics_server`.
  - Shut the server down in teardown.
  - Task 6 adds the dedicated Redis client and queue-depth binding to this same lifespan.
- Call `set_build_info(SERVICE_API, package_version(), settings.environment)` in `create_app`.
- Add `MetricsMiddleware` after the routers are included so the resolver sees them.
- Increment `prettycash_api_errors_total{code=...}` in the `AppError` handler,
  `prettycash_validation_failures_total` in the validation handler, and
  `prettycash_unhandled_errors_total` in the generic handler.
- Keep `GET /metrics` unregistered; the public app must return 404.

- [x] **Step 5: Add the lifespan test**

Add to `tests/test_metrics.py`:

```python
def test_lifespan_starts_and_stops_metrics_server(settings, monkeypatch):
    import app.main as main_module

    class FakeServer:
        def __init__(self):
            self.shutdown_called = False
        def shutdown(self):
            self.shutdown_called = True

    fake = FakeServer()
    calls = []
    monkeypatch.setattr(main_module, "start_metrics_server", lambda port, addr: calls.append((port, addr)) or fake)
    settings = settings.model_copy(update={"metrics_port": 9270})
    app = main_module.create_app(settings, job_store=object(), redis_client=fakeredis.FakeRedis())

    from fastapi.testclient import TestClient
    with TestClient(app):
        assert calls == [(9270, "127.0.0.1")]
    assert fake.shutdown_called is True
```

Use the same `settings` shape as `tests/conftest.py`; import `fakeredis`.

- [x] **Step 6: Run the tests and commit**

Run:

```bash
uv run pytest tests/test_metrics.py tests/test_api_receipt.py tests/test_api_privacy.py tests/test_api_delete_account.py -v
uv run ruff check app tests
```

Expected: PASS and clean lint.

```bash
git add app/api/middleware.py app/main.py tests/test_metrics.py
git commit -m "feat: add HTTP metrics middleware"
```

---

### Task 4: API operation metrics

**Files:**
- Modify: `app/api/v1/receipt.py`
- Test: `tests/test_api_receipt.py`, `tests/test_metrics.py`

**Interfaces:**
- Consumes: Task 2 metric objects.
- Produces: `prettycash_job_requests_total`, `prettycash_image_processing_seconds`,
  `prettycash_enqueue_errors_total`.

- [x] **Step 1: Write the failing tests**

Extend `tests/test_api_receipt.py` using its existing `_payload()` and `AUTH` helpers. Add
`import pytest` to that module:

```python
async def test_analyze_records_created_and_duplicate(client, metric_value):
    headers = {**AUTH, "Idempotency-Key": "metrics-idem"}
    first = await client.post("/api/v1/analyze-receipt", json=_payload(), headers=headers)
    second = await client.post("/api/v1/analyze-receipt", json=_payload(), headers=headers)
    assert first.status_code == 202
    assert second.status_code == 202
    assert metric_value("prettycash_job_requests_total", {"result": "created"}) >= 1
    assert metric_value("prettycash_job_requests_total", {"result": "duplicate"}) >= 1
```

Extend the existing `test_analyze_receipt_invalid_image` test with the `metric_value` fixture
and this assertion:

```python
    assert metric_value(
        "prettycash_image_processing_seconds_count", {"outcome": "error"}
    ) >= 1
```

Add the enqueue-failure test:

```python
async def test_enqueue_failure_records_error(client, metric_value, monkeypatch):
    app = client._transport.app

    def boom(job):
        raise RuntimeError("redis down")

    monkeypatch.setattr(app.state.queue, "enqueue", boom)
    with pytest.raises(RuntimeError):
        await client.post("/api/v1/analyze-receipt", json=_payload(), headers=AUTH)
    assert metric_value(
        "prettycash_enqueue_errors_total", {"queue": "classify"}
    ) >= 1
```

- [x] **Step 2: Run the tests to verify they fail**

Run:

```bash
uv run pytest tests/test_api_receipt.py -v
```

Expected: FAIL because the counters are not recorded.

- [x] **Step 3: Implement the metrics**

In `analyze_receipt`:

- Around `decode_and_process`, time with `time.perf_counter()` and observe
  `prettycash_image_processing_seconds{outcome="success"|"error"}`.
- After `job_store.create`, increment `prettycash_job_requests_total{result="created"|"duplicate"}`.
- Wrap `queue.enqueue` in `try/except Exception`; increment
  `prettycash_enqueue_errors_total{queue="classify"}` then re-raise.

Do not change responses or status codes.

- [x] **Step 4: Run the tests and commit**

```bash
uv run pytest tests/test_api_receipt.py tests/test_metrics.py -v
uv run ruff check app/api tests
git add app/api/v1/receipt.py tests/test_api_receipt.py tests/test_metrics.py
git commit -m "feat: add API operation metrics"
```

---

### Task 5: Supabase operation metrics and webhook outcomes

**Files:**
- Modify: `app/store/supabase.py`
- Modify: `app/api/deps.py`
- Modify: `app/services/quota.py`
- Modify: `app/api/v1/billing.py`
- Test: `tests/test_store.py`, `tests/test_quota.py`, `tests/test_billing.py`, `tests/test_metrics.py`

**Interfaces:**
- Consumes: `track_supabase`, `prettycash_revenuecat_webhook_events_total`.
- Produces: `prettycash_supabase_operations_total`,
  `prettycash_supabase_operation_duration_seconds`, and webhook event outcomes.

- [x] **Step 1: Write the failing tests**

In `tests/test_store.py`, add the `metric_value` fixture parameter and:

```python
def test_create_conflict_is_not_an_error(metric_value):
    before = metric_value(
        "prettycash_supabase_operations_total",
        {"operation": "jobs.create", "outcome": "error"},
    ) or 0
    store = SupabaseJobStore(UniqueViolationClient())
    result = store.create(request_id="idem")
    assert result.created is False
    assert metric_value(
        "prettycash_supabase_operations_total",
        {"operation": "jobs.create", "outcome": "conflict"},
    ) >= 1
    assert (
        metric_value(
            "prettycash_supabase_operations_total",
            {"operation": "jobs.create", "outcome": "error"},
        )
        or 0
    ) == before
```

In `tests/test_billing.py`, first let the fakes carry response data:

```python
class FakeTable:
    def __init__(self, data=None):
        self.updated = None
        self.data = [] if data is None else data

    def execute(self):
        return SimpleNamespace(data=self.data)


class FakeSupabase:
    def __init__(self, data=None):
        self.table_obj = FakeTable(data)
```

Then add:

```python
async def test_webhook_applied_records_applied(metric_value):
    supabase = FakeSupabase(data=[{"user_id": "test-user"}])
    async with await _client(_settings(), supabase) as client:
        response = await _post_webhook(client, "RENEWAL")
    assert response.status_code == 204
    assert metric_value(
        "prettycash_revenuecat_webhook_events_total",
        {"type": "RENEWAL", "outcome": "applied"},
    ) >= 1


async def test_webhook_no_profile_records_no_profile(metric_value):
    async with await _client(_settings(), FakeSupabase()) as client:
        response = await _post_webhook(client, "RENEWAL")
    assert response.status_code == 204
    assert metric_value(
        "prettycash_revenuecat_webhook_events_total",
        {"type": "RENEWAL", "outcome": "no_profile"},
    ) >= 1


async def test_webhook_unauthorized_records_type_none(metric_value):
    async with await _client(_settings(), FakeSupabase()) as client:
        response = await client.post(
            "/api/v1/billing/revenuecat/webhook", json={"event": {}}
        )
    assert response.status_code == 401
    assert metric_value(
        "prettycash_revenuecat_webhook_events_total",
        {"type": "none", "outcome": "unauthorized"},
    ) >= 1


async def test_webhook_invalid_json_records_invalid(metric_value):
    async with await _client(_settings(), FakeSupabase()) as client:
        with pytest.raises(ValueError):
            await client.post(
                "/api/v1/billing/revenuecat/webhook",
                content=b"not json",
                headers={"Authorization": "Bearer secret"},
            )
    assert metric_value(
        "prettycash_revenuecat_webhook_events_total",
        {"type": "none", "outcome": "invalid"},
    ) >= 1


async def test_webhook_unknown_type_records_ignored(metric_value):
    async with await _client(_settings(), FakeSupabase()) as client:
        response = await _post_webhook(client, "BILLING_ISSUE")
    assert response.status_code == 204
    assert metric_value(
        "prettycash_revenuecat_webhook_events_total",
        {"type": "other", "outcome": "ignored"},
    ) >= 1


async def test_webhook_missing_user_records_ignored(metric_value):
    async with await _client(_settings(), FakeSupabase()) as client:
        response = await client.post(
            "/api/v1/billing/revenuecat/webhook",
            headers={"Authorization": "Bearer secret"},
            json={"event": {"type": "RENEWAL"}},
        )
    assert response.status_code == 204
    assert metric_value(
        "prettycash_revenuecat_webhook_events_total",
        {"type": "RENEWAL", "outcome": "ignored"},
    ) >= 1


class FailingTable(FakeTable):
    def execute(self):
        raise RuntimeError("db down")


class FailingSupabase(FakeSupabase):
    def __init__(self):
        super().__init__()
        self.table_obj = FailingTable()


async def test_webhook_update_error_records_error(metric_value):
    async with await _client(_settings(), FailingSupabase()) as client:
        with pytest.raises(RuntimeError):
            await _post_webhook(client, "RENEWAL")
    assert metric_value(
        "prettycash_revenuecat_webhook_events_total",
        {"type": "RENEWAL", "outcome": "error"},
    ) >= 1
```

- [x] **Step 2: Run the tests to verify they fail**

```bash
uv run pytest tests/test_store.py tests/test_billing.py tests/test_quota.py -v
```

Expected: FAIL because the metrics and outcomes are absent.

- [x] **Step 3: Instrument the Supabase call sites**

Wrap each actual Supabase call, not composite methods:

- `SupabaseJobStore.create`: wrap the insert attempt in `track_supabase("jobs.create")`; set
  `op.outcome = "conflict"` in the handled `23505` branch.
- `_find_by_request_id`: `jobs.find_by_request_id`.
- `mark_processing`, `record_classification`, `reject`, `complete`, `fail`, `get`: matching
  operation names.
- `QuotaService._profile`: `profiles.select`.
- `QuotaService._sync` update: `profiles.sync_update`.
- `require_user`'s `client.auth.get_user(token)`: `auth.get_user`; set `outcome="rejected"`
  for a 401/403 auth error and `error` for other exceptions; re-raise the existing
  `UnauthorizedError` behavior unchanged.
- `revenuecat_webhook`: wrap `profiles` update in `track_supabase("profiles.webhook_update")`;
  if `response.data` is empty set `op.outcome = "no_profile"`.

- [x] **Step 4: Instrument webhook events**

In `revenuecat_webhook`:

- Missing/invalid authorization: `type="none", outcome="unauthorized"` before raising.
- `request.json()` failure: `type="none", outcome="invalid"` then re-raise (existing 500).
- Missing `app_user_id`: known type or `other`, `outcome="ignored"`.
- Unknown event type: `type="other", outcome="ignored"`.
- Applied update: known type, `outcome="applied"` when `response.data` is non-empty;
  `outcome="no_profile"` when empty.
- Update exception: known type, `outcome="error"` then re-raise.

- [x] **Step 5: Run the tests and commit**

```bash
uv run pytest tests/test_store.py tests/test_billing.py tests/test_quota.py tests/test_metrics.py -v
uv run ruff check app tests
git add app/store/supabase.py app/api/deps.py app/services/quota.py app/api/v1/billing.py tests
git commit -m "feat: add supabase and webhook metrics"
```

---

### Task 6: `enqueued_at` and queue-depth metrics

**Files:**
- Modify: `app/queue/base.py`, `app/queue/redis.py`
- Modify: `app/api/v1/receipt.py`
- Modify: `app/main.py`
- Test: `tests/test_queue.py`, `tests/test_metrics.py`

**Interfaces:**
- Consumes: `bind_queue_depth`.
- Produces: `Job.enqueued_at: float | None` and `Job.queue_entered_at: float | None`;
  `prettycash_queue_depth`, `prettycash_redis_up`,
  `prettycash_queue_depth_read_errors_total`.

- [x] **Step 1: Write the failing tests**

Add to `tests/test_queue.py`:

```python
def test_redis_queue_roundtrips_timestamps():
    r = fakeredis.FakeRedis(decode_responses=True)
    q = RedisQueue(r)
    job = Job(
        job_id="abc",
        image_base64="aGk=",
        mime_type="image/jpeg",
        enqueued_at=1234.5,
        queue_entered_at=1235.5,
    )
    q.enqueue(job)
    dequeued = q.dequeue()
    assert dequeued.enqueued_at == 1234.5
    assert dequeued.queue_entered_at is not None
    assert dequeued.queue_entered_at >= 1235.5

def test_redis_queue_accepts_legacy_payload_without_timestamps():
    r = fakeredis.FakeRedis(decode_responses=True)
    r.lpush("receipt:queue", '{"job_id": "old", "image_base64": "aGk=", "mime_type": "image/jpeg"}')
    job = RedisQueue(r).dequeue()
    assert job.enqueued_at is None
    assert job.queue_entered_at is None
```

Add to `tests/test_metrics.py`:

```python
def test_queue_depth_and_redis_up_are_scrape_time_gauges(metric_value):
    bind_queue_depth(lambda: {"classify": 3, "extract": 5})
    try:
        assert metric_value("prettycash_queue_depth", {"queue": "classify"}) == 3.0
        assert metric_value("prettycash_queue_depth", {"queue": "extract"}) == 5.0
        assert metric_value("prettycash_redis_up") == 1.0
    finally:
        bind_queue_depth(None)


def test_queue_depth_provider_error_sets_up_zero(metric_value):
    def broken():
        raise RuntimeError("redis down")

    bind_queue_depth(broken)
    try:
        assert metric_value("prettycash_redis_up") == 0.0
        assert math.isnan(metric_value("prettycash_queue_depth", {"queue": "classify"}))
    finally:
        bind_queue_depth(None)
```

- [x] **Step 2: Run the tests to verify they fail**

```bash
uv run pytest tests/test_queue.py tests/test_metrics.py -v
```

Expected: FAIL because `enqueued_at` and the binding do not exist.

- [x] **Step 3: Implement the queue field and gauges**

- Add `enqueued_at: float | None = None` and `queue_entered_at: float | None = None` to
  `Job`.
- `RedisQueue.enqueue` sets `job.queue_entered_at = time.time()` before serializing both
  fields; `dequeue` parses `data.get("enqueued_at")` / `data.get("queue_entered_at")`.
- In `analyze_receipt`, set `enqueued_at=time.time()` on the new `Job`.
- In `create_app`'s lifespan, create the dedicated Redis client and call
  `bind_queue_depth` with a provider that reads both lists. Reuse `CLASSIFY_QUEUE` and
  `EXTRACT_QUEUE`.
- `bind_queue_depth` owns the 1-second snapshot cache, `prettycash_redis_up`, and the
  read-error counter from Task 2.

- [x] **Step 4: Run the tests and commit**

```bash
uv run pytest tests/test_queue.py tests/test_metrics.py tests/test_api_receipt.py -v
uv run ruff check app tests
git add app/queue app/api/v1/receipt.py app/main.py tests
git commit -m "feat: expose queue depth and enqueue timestamps"
```

---

### Task 7: Worker job metrics, heartbeat, queue wait, and e2e latency

**Files:**
- Modify: `app/workers/worker.py`, `app/workers/classifier.py`
- Test: `tests/test_workers.py`, `tests/test_workers_classifier.py`

**Interfaces:**
- Consumes: `Job.enqueued_at`, `Job.queue_entered_at`, Task 2 job metrics.
- Produces: `prettycash_jobs_total`, `prettycash_job_processing_seconds`,
  `prettycash_job_failures_total`, `prettycash_job_queue_wait_seconds`,
  `prettycash_job_e2e_seconds`, `prettycash_classifier_decisions_total`,
  `prettycash_classifier_noul`, `prettycash_classifier_fallbacks_total`,
  `prettycash_worker_last_activity_timestamp_seconds`, `prettycash_dequeue_errors_total`.

- [x] **Step 1: Write the failing worker tests**

Add to `tests/test_workers.py` (use the `metric_value` helper):

```python
def test_extraction_records_completed_and_e2e(job_store, metric_value):
    job = Job(
        job_id="job-1",
        image_base64="aGk=",
        mime_type="image/jpeg",
        enqueued_at=time.time() - 2,
        queue_entered_at=time.time() - 1,
    )
    process_job(job, FakeAnalyzer(), job_store)
    assert metric_value("prettycash_jobs_total",
                        {"stage": "extract", "outcome": "completed"}) >= 1
    assert metric_value("prettycash_job_e2e_seconds_count",
                        {"stage": "extract", "outcome": "completed"}) >= 1
    assert metric_value("prettycash_job_queue_wait_seconds_count",
                        {"stage": "extract"}) >= 1

def test_extraction_records_failed(job_store, metric_value):
    job = Job(job_id="job-1", image_base64="aGk=", mime_type="image/jpeg")
    with pytest.raises(RuntimeError):
        process_job(job, FailingAnalyzer(), job_store)
    assert metric_value("prettycash_jobs_total",
                        {"stage": "extract", "outcome": "failed"}) >= 1
```

Add the terminal-write and start-failure tests:

```python
class FailingCompleteStore:
    def mark_processing(self, job_id):
        return True

    def complete(self, job_id, result):
        raise RuntimeError("db down")

    def fail(self, job_id, code, message):
        raise AssertionError("fail should not be called")


class FailingStartStore:
    def mark_processing(self, job_id):
        raise RuntimeError("db down")


def test_extraction_terminal_write_failure_is_visible(metric_value):
    job = Job(job_id="job-1", image_base64="aGk=", mime_type="image/jpeg")
    with pytest.raises(RuntimeError):
        process_job(job, FakeAnalyzer(), FailingCompleteStore())
    assert metric_value(
        "prettycash_jobs_total", {"stage": "extract", "outcome": "write_failed"}
    ) >= 1


def test_extraction_start_failure_is_visible(metric_value):
    job = Job(job_id="job-1", image_base64="aGk=", mime_type="image/jpeg")
    with pytest.raises(RuntimeError):
        process_job(job, FakeAnalyzer(), FailingStartStore())
    assert metric_value(
        "prettycash_jobs_total", {"stage": "extract", "outcome": "start_failed"}
    ) >= 1
```

Add to `tests/test_workers_classifier.py`:

```python
def test_classifier_records_decision_and_noul(job_store, metric_value):
    process_job(_job(), FakeClassifier(noul=0.9), SyncQueue(), job_store, threshold=0.3)
    assert metric_value("prettycash_classifier_decisions_total", {"decision": "accept"}) >= 1
    assert metric_value("prettycash_classifier_noul_count", {}) >= 1

def test_classifier_forward_failure_records_enqueue_error(job_store, metric_value):
    process_job(_job(), FakeClassifier(noul=0.9), FailingQueue(), job_store, threshold=0.3)
    assert metric_value("prettycash_enqueue_errors_total", {"queue": "extract"}) >= 1
```

Add the heartbeat test to `tests/test_workers.py`:

```python
class StoppingQueue(SyncQueue):
    def __init__(self, event):
        super().__init__()
        self.event = event

    def dequeue(self):
        self.event.set()
        return None


def test_worker_heartbeat_updates_on_empty_poll(job_store, metric_value):
    event = threading.Event()
    run_worker(
        StoppingQueue(event),
        FakeAnalyzer(),
        job_store,
        stop_event=event,
        poll_interval=0,
    )
    assert metric_value(
        "prettycash_worker_last_activity_timestamp_seconds", {"stage": "extract"}
    ) > 0
```

Import `threading`, `SyncQueue`, and `run_worker` in that module (and `pytest`, `time`
where the snippets need them).

- [x] **Step 2: Run the tests to verify they fail**

```bash
uv run pytest tests/test_workers.py tests/test_workers_classifier.py -v
```

Expected: FAIL because the metrics are not recorded.

- [x] **Step 3: Instrument the extractor worker**

In `process_job`:

- Start a timer and determine the stage as `extract`.
- Wrap `mark_processing`; on exception record `start_failed` plus duration and re-raise.
- If it returns `False`, record `skipped_deleted` plus duration and return `None`.
- Record queue wait from `job.queue_entered_at` when present; record e2e from
  `job.enqueued_at` when present.
- On analysis failure: call `job_store.fail`; if that raises, record `write_failed` and
  re-raise; otherwise record `failed`, failure code, and re-raise the original exception.
- On completion: if `complete` raises, record `write_failed` and re-raise; otherwise record
  `completed` and e2e latency.
- Use one helper to record `jobs_total`, processing duration, and e2e exactly once per
  attempt.

- [x] **Step 4: Instrument the classifier worker**

- Wrap `mark_processing`; on exception record `start_failed` plus duration and re-raise.
- Record queue wait and duration as above.
- After a successful classification, observe `prettycash_classifier_noul`.
- Record `prettycash_classifier_decisions_total{decision="accept"|"reject"}`.
- `_log_fallback` increments `prettycash_classifier_fallbacks_total{reason=...}`.
- `reject` success → `rejected`; `reject` failure → `write_failed`.
- Forward success → `forwarded`; forward failure → `failed` if `job_store.fail` succeeds,
  `write_failed` otherwise, and increment `prettycash_enqueue_errors_total{queue="extract"}`.
  A forward failure that marks the job failed also records
  `prettycash_job_failures_total{stage="classifier", code="INTERNAL"}`.
- `record_classification` failures remain logged and do not change the outcome.
- Record e2e latency for `rejected` and `write_failed`; `forwarded` does not end the job, so
  the extractor records its e2e sample later.

- [x] **Step 5: Add listeners, heartbeats, and dequeue errors**

In both worker `main()` functions, before `run_worker`:

- Call `start_metrics_server(settings.metrics_port, settings.metrics_addr)`.
- Classifier `main()` calls
  `set_build_info(SERVICE_CLASSIFIER, package_version(), settings.environment)`.
- Worker `main()` calls
  `set_build_info(SERVICE_WORKER, package_version(), settings.environment)`.

In both `run_worker` loops:

- On every dequeue return (job or `None`) and after processing, set
  `prettycash_worker_last_activity_timestamp_seconds{stage}` to `time.time()`.
- On `queue.dequeue()` exceptions increment `prettycash_dequeue_errors_total{stage}` before
  the existing log/sleep behavior.

- [x] **Step 6: Run the tests and commit**

```bash
uv run pytest tests/test_workers.py tests/test_workers_classifier.py tests/test_metrics.py -v
uv run ruff check app tests
git add app/workers tests
git commit -m "feat: add worker job and liveness metrics"
```

---

### Task 8: LLM metrics

**Files:**
- Modify: `app/workers/worker.py`, `app/workers/classifier.py`
- Modify: `app/services/analytics.py` (shared callback factory)
- Test: `tests/test_workers.py`, `tests/test_workers_classifier.py`, `tests/test_metrics.py`

**Interfaces:**
- Consumes: `record_llm_call`.
- Produces: `make_on_llm_call(...)` used by both workers; LLM metrics from spec §5.7.

- [x] **Step 1: Write the failing tests**

Update `test_process_job_passes_category_fields` to expect a callable:

```python
assert callable(analyzer.kwargs["on_llm_call"])
```

Add to `tests/test_workers.py`:

```python
LLM_MODEL = "gemini/gemini-3.1-flash-lite"
LLM_LABELS = {"provider": "google", "model": LLM_MODEL}


def test_llm_record_feeds_metrics_and_analytics(job_store, metric_value):
    analytics = FakeAnalytics()
    job = Job(job_id="job-llm", image_base64="aGk=", mime_type="image/jpeg")
    before = metric_value(
        "prettycash_llm_calls_total",
        {**LLM_LABELS, "outcome": "success", "error": "none"},
    ) or 0
    process_job(job, EmittingAnalyzer(), job_store, analytics)
    after = metric_value(
        "prettycash_llm_calls_total",
        {**LLM_LABELS, "outcome": "success", "error": "none"},
    ) or 0
    assert after - before == 1
    assert len(analytics.calls) == 1


def test_llm_record_metrics_without_analytics(job_store, metric_value):
    job = Job(job_id="job-llm-2", image_base64="aGk=", mime_type="image/jpeg")
    calls = {**LLM_LABELS, "outcome": "success", "error": "none"}
    before_calls = metric_value("prettycash_llm_calls_total", calls) or 0
    before_duration = metric_value(
        "prettycash_llm_call_duration_seconds_count", {**LLM_LABELS, "outcome": "success"}
    ) or 0
    before_input = metric_value(
        "prettycash_llm_tokens_total", {**LLM_LABELS, "kind": "input"}
    ) or 0
    before_output = metric_value(
        "prettycash_llm_tokens_total", {**LLM_LABELS, "kind": "output"}
    ) or 0
    before_total = metric_value(
        "prettycash_llm_tokens_total", {**LLM_LABELS, "kind": "total"}
    ) or 0
    before_cost = metric_value("prettycash_llm_cost_usd_total", LLM_LABELS) or 0

    process_job(job, EmittingAnalyzer(), job_store, None)

    assert (metric_value("prettycash_llm_calls_total", calls) or 0) - before_calls == 1
    assert (
        metric_value(
            "prettycash_llm_call_duration_seconds_count",
            {**LLM_LABELS, "outcome": "success"},
        )
        or 0
    ) - before_duration == 1
    assert (
        metric_value("prettycash_llm_tokens_total", {**LLM_LABELS, "kind": "input"}) or 0
    ) - before_input == 10
    assert (
        metric_value("prettycash_llm_tokens_total", {**LLM_LABELS, "kind": "output"}) or 0
    ) - before_output == 2
    assert (
        metric_value("prettycash_llm_tokens_total", {**LLM_LABELS, "kind": "total"}) or 0
    ) - before_total == 12
    assert (
        metric_value("prettycash_llm_cost_usd_total", LLM_LABELS) or 0
    ) - before_cost == pytest.approx(0.001)
```

- [x] **Step 2: Run the tests to verify they fail**

```bash
uv run pytest tests/test_workers.py -v
```

Expected: FAIL because the callback is still `None` when analytics is absent and no metrics are recorded.

- [x] **Step 3: Add the shared callback factory**

In `app/services/analytics.py`, add:

```python
def make_on_llm_call(
    analytics: Analytics | None,
    *,
    job_id: str,
    span_name: str,
    user_id: str | None,
    auto_categorize: bool,
) -> Callable[[LLMCallRecord], None]:
    def on_llm_call(record: LLMCallRecord) -> None:
        metrics.record_llm_call(
            provider=record.provider,
            model=record.model,
            outcome="error" if record.is_error else "success",
            error=record.error,
            duration_seconds=record.latency_seconds,
            input_tokens=record.input_tokens,
            output_tokens=record.output_tokens,
            total_tokens=record.total_tokens,
            cost_usd=record.cost_usd,
        )
        if analytics is not None:
            analytics.capture_generation(
                record,
                job_id=job_id,
                span_name=span_name,
                user_id=user_id,
                auto_categorize=auto_categorize,
            )
    return on_llm_call
```

Keep the existing analytics failure isolation. `record_llm_call` must not raise.

- [x] **Step 4: Use the factory in both workers**

Replace the conditional callback construction with `make_on_llm_call(...)` for every job,
regardless of whether analytics is enabled.

- [x] **Step 5: Run the tests and commit**

```bash
uv run pytest tests/test_workers.py tests/test_workers_classifier.py tests/test_metrics.py -v
uv run ruff check app tests
git add app/workers app/services/analytics.py tests
git commit -m "feat: add LLM call metrics"
```

---

### Task 9: RevenueCat metrics

**Files:**
- Modify: `app/services/revenuecat.py`
- Test: `tests/test_revenuecat.py`

**Interfaces:**
- Consumes: Task 2 RevenueCat metrics.
- Produces: `prettycash_revenuecat_requests_total`,
  `prettycash_revenuecat_request_duration_seconds` with per-attempt outcomes.

- [x] **Step 1: Write the failing tests**

Add to `tests/test_revenuecat.py`, with a small delta helper so each test is independent of
process-global counter state:

```python
def _outcome_count(metric_value, outcome):
    return metric_value(
        "prettycash_revenuecat_requests_total", {"outcome": outcome}
    ) or 0


@respx.mock
def test_5xx_then_success_records_both_attempts(metric_value):
    before_5xx = _outcome_count(metric_value, "http_5xx")
    before_success = _outcome_count(metric_value, "success")
    respx.get(URL).mock(side_effect=[
        httpx.Response(500),
        httpx.Response(200, json=_active_payload()),
    ])
    assert RevenueCatClient("goog_live").fetch_entitlement("user-1") is not None
    assert _outcome_count(metric_value, "http_5xx") - before_5xx == 1
    assert _outcome_count(metric_value, "success") - before_success == 1
    assert respx.calls.call_count == 2


@respx.mock
def test_invalid_json_records_invalid_response(metric_value):
    before = _outcome_count(metric_value, "invalid_response")
    respx.get(URL).mock(return_value=httpx.Response(200, text="not json"))
    assert RevenueCatClient("goog_live").fetch_entitlement("user-1") is None
    assert _outcome_count(metric_value, "invalid_response") - before == 1
```

Add the remaining outcome tests:

```python
@respx.mock
def test_404_records_not_found(metric_value):
    before = _outcome_count(metric_value, "not_found")
    respx.get(URL).mock(return_value=httpx.Response(404))
    assert RevenueCatClient("goog_live").fetch_entitlement("user-1") is not None
    assert _outcome_count(metric_value, "not_found") - before == 1


@respx.mock
def test_401_records_http_4xx(metric_value):
    before = _outcome_count(metric_value, "http_4xx")
    respx.get(URL).mock(return_value=httpx.Response(401))
    assert RevenueCatClient("goog_live").fetch_entitlement("user-1") is None
    assert _outcome_count(metric_value, "http_4xx") - before == 1


@respx.mock
def test_empty_entitlement_records_success(metric_value):
    before = _outcome_count(metric_value, "success")
    respx.get(URL).mock(
        return_value=httpx.Response(201, json={"subscriber": {"entitlements": {}}})
    )
    assert RevenueCatClient("goog_live").fetch_entitlement("user-1") is not None
    assert _outcome_count(metric_value, "success") - before == 1
```

- [x] **Step 2: Run the tests to verify they fail**

```bash
uv run pytest tests/test_revenuecat.py -v
```

Expected: FAIL because no metrics are recorded.

- [x] **Step 3: Implement per-attempt metrics**

Add a small `_observe(outcome, started)` helper in `fetch_entitlement` that increments the
counter and observes the duration. Call it in each branch:

- transport exception → `transport_error` (each attempt)
- 404 → `not_found`
- 5xx → `http_5xx` (each attempt)
- other 4xx → `http_4xx`
- invalid JSON / malformed payload → `invalid_response`
- 2xx success (including empty/missing entitlement) → `success`

Do not change return values, retry counts, or timeouts.

- [x] **Step 4: Run the tests and commit**

```bash
uv run pytest tests/test_revenuecat.py tests/test_quota.py -v
uv run ruff check app tests
git add app/services/revenuecat.py tests/test_revenuecat.py
git commit -m "feat: add RevenueCat call metrics"
```

---

### Task 10: Compose, deploy preflight, and README

**Files:**
- Modify: `docker-compose.yaml`
- Modify: `.github/workflows/deploy.yaml`
- Modify: `README.md`
- Test: configuration checks only

**Interfaces:**
- Consumes: `METRICS_PORT`, `METRICS_ADDR`, ports `9270-9272`.
- Produces: a deployable stack with loopback-only metrics.

- [x] **Step 1: Update Compose**

For each service add:

```yaml
    environment:
      METRICS_PORT: "9270"   # 9271 classifier, 9272 worker
      METRICS_ADDR: "0.0.0.0"
    ports:
      - "127.0.0.1:9270:9270"  # 9271/9272 respectively
```

Keep the existing `env_file: .env` and `8000:8000` mapping.

- [x] **Step 2: Add the deploy preflight and health checks**

Before `docker compose down`, add:

```bash
command -v ss >/dev/null 2>&1 || { echo "ss is required for the metrics port preflight"; exit 1; }
PROJECT=$(docker compose config --format json | python3 -c 'import json, sys; print(json.load(sys.stdin)["name"])')
for port in 9270 9271 9272; do
  owner=$(docker ps --filter "publish=$port" --format '{{.Label "com.docker.compose.project"}}' | head -n 1)
  if [ -n "$owner" ]; then
    if [ "$owner" != "$PROJECT" ]; then
      echo "Metrics port $port is held by compose project '$owner'; aborting before downtime."
      exit 1
    fi
    continue
  fi
  if ss -ltn "sport = :$port" | grep -q LISTEN; then
    echo "Metrics port $port is held by a non-Compose process; aborting before downtime."
    exit 1
  fi
done
```

The `owner == PROJECT` branch is important: on a redeploy, the running stack's own
`docker-proxy` already holds 9270–9272, and `docker compose down` will free them. Only a
foreign Compose project or a non-Compose process should abort before downtime.

After `docker compose up --build -d`, wait for the API health endpoint and verify each metrics
endpoint:

```bash
healthy=0
for attempt in $(seq 1 30); do
  if curl -fsS --max-time 2 http://127.0.0.1:8000/api/v1/health >/dev/null; then
    healthy=1
    break
  fi
  sleep 2
done
if [ "$healthy" -ne 1 ]; then
  echo "API health check failed after deploy."
  exit 1
fi
for port in 9270 9271 9272; do
  metrics_ready=0
  for attempt in $(seq 1 10); do
    if curl -fsS --max-time 2 "http://127.0.0.1:$port/metrics" >/dev/null; then
      metrics_ready=1
      break
    fi
    sleep 1
  done
  if [ "$metrics_ready" -ne 1 ]; then
    echo "Metrics endpoint $port did not come up after deploy."
    exit 1
  fi
done
```

- [x] **Step 3: Update the README**

Document:
- the three ports and loopback binding;
- the scrape block from spec §5.2;
- that `METRICS_PORT=0` disables the listener for native runs;
- that Docker host-port allocation is fail-fast and the deploy preflight runs first;
- that `/metrics` is not available on `prettycash.app`.

- [x] **Step 4: Verify and commit**

```bash
docker compose -f docker-compose.yaml config -q
python3 -c "import yaml; yaml.safe_load(open('.github/workflows/deploy.yaml'))"
python3 - <<'PY'
text = open(".github/workflows/deploy.yaml").read()
assert text.index("for port in 9270 9271 9272") < text.index("docker compose down")
PY
git diff --check
git add docker-compose.yaml .github/workflows/deploy.yaml README.md
git commit -m "chore: expose loopback metrics in compose and deploy"
```

Manual verification (not automated): rebuild on the Pi and confirm all three targets are `UP`.

---

### Task 11: Final docs, changelog, and full verification

**Files:**
- Modify: `docs/prettycash-backend-architecture/ARCHITECTURE.md`
- Modify: `docs/specs/06-observability/2026-12-14-prometheus-metrics-design.md`
- Modify: `docs/plans/06-observability/2026-12-14-prometheus-metrics.md`
- Modify: section MOCs if needed

**Interfaces:**
- No new code interfaces.

- [x] **Step 1: Move the change into the current runtime**

In `ARCHITECTURE.md`:
- move the metrics listener/instrumentation from the approved target to §3 current runtime;
- confirm §5/§6/§11/§12/§13/§14 match the implementation;
- remove the "No general application metrics/dashboards" debt row;
- append a §18 change-log row dated 2026-12-14 referencing this spec/plan.

- [x] **Step 2: Mark the documents implemented**

Set the spec and plan frontmatter/status lines to `implemented`, and update the MOCs/indices
with the final status.

- [x] **Step 3: Run the full verification**

```bash
uv run pytest
uv run ruff check .
docker compose -f docker-compose.yaml config -q
git diff --check
```

Expected: all tests pass, ruff is clean, Compose config is valid, and no whitespace errors.

- [x] **Step 4: Commit**

```bash
git add docs
git commit -m "docs: record implemented prometheus metrics"
```

- [x] **Step 5: Capture the manual rollout checklist (manual, not automated coverage)**

Record in the plan/spec, not as automated coverage:

1. Rebuild and start the stack on the Pi.
2. Confirm `curl 127.0.0.1:9270/metrics` returns `prettycash_*` metrics and not
   `node_exporter`.
3. Confirm Prometheus marks `prettycash-api`, `prettycash-classifier`, and
   `prettycash-worker` as `UP`.
4. Run one scan and confirm queue depth, job outcomes, queue wait, e2e latency, and LLM series
   change.
5. Confirm `GET https://prettycash.app/metrics` is not served by the API (404/Cloudflare,
   never a metrics payload).

Executing this checklist on the Pi is manual and is not automated coverage. It was not run as part
of the repository implementation task; the checklist is recorded here for rollout.

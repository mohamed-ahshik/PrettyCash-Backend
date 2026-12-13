import math
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import fakeredis
import httpx
import pytest
from prometheus_client import generate_latest
from supabase_auth.errors import AuthApiError

import app.api.middleware as middleware_module
import app.core.metrics as metrics_module
import app.main as main_module
from app.api.deps import require_user
from app.core.errors import UnauthorizedError
from app.core.metrics import (
    bind_queue_depth,
    normalize_error,
    normalize_method,
    package_version,
    record_llm_call,
    set_build_info,
    start_metrics_server,
    track_supabase,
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


def test_start_metrics_server_is_fail_open(monkeypatch, caplog):
    def explode(port, addr):
        raise OSError("address already in use")

    monkeypatch.setattr(metrics_module, "start_http_server", explode)
    with caplog.at_level("ERROR", logger="app.core.metrics"):
        assert start_metrics_server(9270, "127.0.0.1") is None
    assert "127.0.0.1" in caplog.text
    assert "9270" in caplog.text


def test_start_metrics_server_returns_httpd_handle(monkeypatch):
    class FakeHttpd:
        def __init__(self):
            self.shutdown_called = False

        def shutdown(self):
            self.shutdown_called = True

    httpd = FakeHttpd()
    monkeypatch.setattr(
        metrics_module,
        "start_http_server",
        lambda port, addr: (httpd, object()),
    )

    server = start_metrics_server(9270, "127.0.0.1")
    assert server is httpd
    server.shutdown()
    assert httpd.shutdown_called is True


def test_arbitrary_method_is_normalized():
    assert normalize_method("FOOBAR") == "other"
    assert normalize_method("get") == "GET"
    assert normalize_method("delete") == "DELETE"


def test_normalize_error_maps_known_and_unknown_values():
    assert normalize_error(None) == "none"
    assert normalize_error("provider_unavailable") == "provider_unavailable"
    assert normalize_error("invalid_response") == "invalid_response"
    assert normalize_error("invalid_score") == "invalid_score"
    assert normalize_error("raw provider text") == "other"


def test_job_requests_counter_uses_the_renamed_metric():
    metrics_module.JOB_REQUESTS_TOTAL.labels(result="created").inc()
    text = generate_latest().decode()
    assert 'prettycash_job_requests_total{result="created"}' in text
    assert "prettycash_jobs_created_total" not in text


def test_record_llm_call_records_all_samples(metric_value):
    call_labels = {
        "provider": "google",
        "model": "gemini/test",
        "outcome": "success",
        "error": "none",
    }
    duration_labels = {"provider": "google", "model": "gemini/test", "outcome": "success"}
    input_labels = {"provider": "google", "model": "gemini/test", "kind": "input"}
    output_labels = {"provider": "google", "model": "gemini/test", "kind": "output"}
    total_labels = {"provider": "google", "model": "gemini/test", "kind": "total"}
    cost_labels = {"provider": "google", "model": "gemini/test"}

    before = {
        "calls": metric_value("prettycash_llm_calls_total", call_labels) or 0,
        "duration": metric_value("prettycash_llm_call_duration_seconds_count", duration_labels)
        or 0,
        "input": metric_value("prettycash_llm_tokens_total", input_labels) or 0,
        "output": metric_value("prettycash_llm_tokens_total", output_labels) or 0,
        "total": metric_value("prettycash_llm_tokens_total", total_labels) or 0,
        "cost": metric_value("prettycash_llm_cost_usd_total", cost_labels) or 0,
    }

    record_llm_call(
        provider="google",
        model="gemini/test",
        outcome="success",
        error=None,
        duration_seconds=0.5,
        input_tokens=10,
        output_tokens=20,
        total_tokens=30,
        cost_usd=0.001,
    )

    assert metric_value("prettycash_llm_calls_total", call_labels) == before["calls"] + 1
    assert (
        metric_value("prettycash_llm_call_duration_seconds_count", duration_labels)
        == before["duration"] + 1
    )
    assert metric_value("prettycash_llm_tokens_total", input_labels) == before["input"] + 10
    assert metric_value("prettycash_llm_tokens_total", output_labels) == before["output"] + 20
    assert metric_value("prettycash_llm_tokens_total", total_labels) == before["total"] + 30
    assert metric_value("prettycash_llm_cost_usd_total", cost_labels) == pytest.approx(
        before["cost"] + 0.001
    )


def test_record_llm_call_total_only_tokens(metric_value):
    labels = {"provider": "google", "model": "gemini/test", "kind": "total"}
    before = metric_value("prettycash_llm_tokens_total", labels) or 0
    record_llm_call(
        provider="google",
        model="gemini/test",
        outcome="error",
        error="invalid_response",
        duration_seconds=1.0,
        input_tokens=None,
        output_tokens=None,
        total_tokens=7,
        cost_usd=None,
    )
    assert metric_value("prettycash_llm_tokens_total", labels) == before + 7
    assert (
        metric_value(
            "prettycash_llm_calls_total",
            {
                "provider": "google",
                "model": "gemini/test",
                "outcome": "error",
                "error": "invalid_response",
            },
        )
        >= 1
    )


class _ExplodingMetric:
    def labels(self, **kwargs):
        raise RuntimeError("metric registry failure")


def test_record_llm_call_never_raises(monkeypatch):
    monkeypatch.setattr(metrics_module, "LLM_CALLS_TOTAL", _ExplodingMetric())
    record_llm_call(
        provider="google",
        model="gemini/test",
        outcome="success",
        error=None,
        duration_seconds=0.1,
        input_tokens=None,
        output_tokens=None,
        total_tokens=None,
        cost_usd=None,
    )


def test_track_supabase_records_final_outcome_and_duration(metric_value):
    count_labels = {"operation": "jobs.create", "outcome": "conflict"}
    duration_labels = {"operation": "jobs.create", "outcome": "conflict"}
    before_count = metric_value("prettycash_supabase_operations_total", count_labels) or 0
    before_duration = (
        metric_value("prettycash_supabase_operation_duration_seconds_count", duration_labels)
        or 0
    )

    with track_supabase("jobs.create") as operation:
        operation.outcome = "conflict"

    assert (
        metric_value("prettycash_supabase_operations_total", count_labels) == before_count + 1
    )
    assert (
        metric_value("prettycash_supabase_operation_duration_seconds_count", duration_labels)
        == before_duration + 1
    )


def test_track_supabase_records_error_and_reraises(metric_value):
    labels = {"operation": "jobs.create", "outcome": "error"}
    before = metric_value("prettycash_supabase_operations_total", labels) or 0

    with pytest.raises(RuntimeError):
        with track_supabase("jobs.create"):
            raise RuntimeError("database unavailable")

    assert metric_value("prettycash_supabase_operations_total", labels) == before + 1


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


def test_bind_queue_depth_exports_scrape_time_values(metric_value):
    bind_queue_depth(lambda: {"classify": 3, "extract": 5})
    try:
        assert metric_value("prettycash_queue_depth", {"queue": "classify"}) == 3.0
        assert metric_value("prettycash_queue_depth", {"queue": "extract"}) == 5.0
        assert metric_value("prettycash_redis_up") == 1.0
        assert metric_value("prettycash_queue_depth_read_errors_total") is not None
    finally:
        bind_queue_depth(None)


def test_bind_queue_depth_caches_snapshot(metric_value):
    calls = []

    def provider():
        calls.append(1)
        return {"classify": 1, "extract": 2}

    bind_queue_depth(provider)
    try:
        assert metric_value("prettycash_queue_depth", {"queue": "classify"}) == 1.0
        assert metric_value("prettycash_queue_depth", {"queue": "extract"}) == 2.0
        assert len(calls) == 1
    finally:
        bind_queue_depth(None)


def test_bind_queue_depth_failure_sets_nan_and_up_zero(metric_value):
    def healthy():
        return {"classify": 0, "extract": 0}

    def broken():
        raise RuntimeError("redis down")

    bind_queue_depth(healthy)
    try:
        errors_before = metric_value("prettycash_queue_depth_read_errors_total")
        assert errors_before is not None
        bind_queue_depth(broken)
        depth = metric_value("prettycash_queue_depth", {"queue": "classify"})
        assert depth is not None and math.isnan(depth)
        assert metric_value("prettycash_redis_up") == 0.0
        assert (
            metric_value("prettycash_queue_depth_read_errors_total")
            == errors_before + 1
        )
    finally:
        bind_queue_depth(None)


def test_bind_queue_depth_none_snapshot_is_a_read_error(metric_value):
    def healthy():
        return {"classify": 0, "extract": 0}

    bind_queue_depth(healthy)
    try:
        errors_before = metric_value("prettycash_queue_depth_read_errors_total")
        assert errors_before is not None
        bind_queue_depth(lambda: None)
        depth = metric_value("prettycash_queue_depth", {"queue": "classify"})
        assert depth is not None and math.isnan(depth)
        assert metric_value("prettycash_redis_up") == 0.0
        assert (
            metric_value("prettycash_queue_depth_read_errors_total")
            == errors_before + 1
        )
    finally:
        bind_queue_depth(None)


def test_fresh_process_does_not_export_queue_metrics():
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            (
                "import app.core.metrics; "
                "from prometheus_client import generate_latest; "
                "print(generate_latest().decode())"
            ),
        ],
        capture_output=True,
        text=True,
        check=True,
        cwd=root,
    )
    assert "prettycash_queue_depth" not in result.stdout
    assert "prettycash_redis_up" not in result.stdout
    assert "prettycash_queue_depth_read_errors_total" not in result.stdout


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


async def test_docs_static_404_and_405_labels(client, metric_value):
    not_found_before = metric_value(
        "prettycash_http_requests_total",
        {"method": "GET", "route": "unmatched", "status": "404"},
    ) or 0
    method_not_allowed_before = metric_value(
        "prettycash_http_requests_total",
        {"method": "POST", "route": "/api/v1/health", "status": "405"},
    ) or 0

    await client.get("/docs")
    method_not_allowed = await client.post("/api/v1/health")
    await client.get("/delete-account/assets/delete-account.css")
    await client.get("/nope")

    assert method_not_allowed.status_code == 405
    assert (
        metric_value(
            "prettycash_http_requests_total",
            {"method": "POST", "route": "/api/v1/health", "status": "405"},
        )
        == method_not_allowed_before + 1
    )
    assert (
        metric_value(
            "prettycash_http_requests_total",
            {"method": "GET", "route": "unmatched", "status": "404"},
        )
        == not_found_before + 1
    )
    text = generate_latest().decode()
    assert 'route="/docs"' in text
    assert 'route="/api/v1/health"' in text
    assert 'route="/delete-account/assets/{path}"' in text
    assert 'route="unmatched"' in text


async def test_privacy_and_delete_account_use_exact_route_labels(client, metric_value):
    privacy_before = metric_value(
        "prettycash_http_requests_total",
        {"method": "GET", "route": "/privacy", "status": "200"},
    ) or 0
    delete_account_before = metric_value(
        "prettycash_http_requests_total",
        {"method": "GET", "route": "/delete-account", "status": "200"},
    ) or 0

    privacy = await client.get("/privacy")
    delete_account = await client.get("/delete-account")

    assert privacy.status_code == 200
    assert delete_account.status_code == 200
    assert (
        metric_value(
            "prettycash_http_requests_total",
            {"method": "GET", "route": "/privacy", "status": "200"},
        )
        == privacy_before + 1
    )
    assert (
        metric_value(
            "prettycash_http_requests_total",
            {"method": "GET", "route": "/delete-account", "status": "200"},
        )
        == delete_account_before + 1
    )


async def test_error_duration_and_in_flight_metrics(client, metric_value):
    unauthorized_before = metric_value(
        "prettycash_api_errors_total", {"code": "UNAUTHORIZED"}
    ) or 0
    validation_before = metric_value("prettycash_validation_failures_total") or 0
    duration_before = metric_value(
        "prettycash_http_request_duration_seconds_count",
        {"method": "GET", "route": "/api/v1/health", "status_class": "2xx"},
    ) or 0

    health = await client.get("/api/v1/health")
    unauthorized = await client.get("/api/v1/jobs/abc123")
    validation = await client.post(
        "/api/v1/analyze-receipt",
        json={"image": {"mimeType": "image/png"}},
        headers={"X-API-Key": "test-vision-key", "Authorization": "Bearer test-user"},
    )

    assert health.status_code == 200
    assert unauthorized.status_code == 401
    assert unauthorized.json()["error"]["code"] == "UNAUTHORIZED"
    assert validation.status_code == 422
    assert (
        metric_value("prettycash_api_errors_total", {"code": "UNAUTHORIZED"})
        == unauthorized_before + 1
    )
    assert metric_value("prettycash_validation_failures_total") == validation_before + 1
    assert (
        metric_value(
            "prettycash_http_request_duration_seconds_count",
            {"method": "GET", "route": "/api/v1/health", "status_class": "2xx"},
        )
        == duration_before + 1
    )
    assert metric_value("prettycash_http_requests_in_flight") == 0.0


async def test_arbitrary_method_is_labelled_other(client):
    await client.request("FOOBAR", "/api/v1/health")
    text = generate_latest().decode()
    assert 'method="other"' in text
    assert 'method="FOOBAR"' not in text


async def test_unhandled_exception_records_500_then_re_raises(client, metric_value):
    before = metric_value("prettycash_unhandled_errors_total") or 0
    app = client._transport.app

    async def boom():
        raise RuntimeError("boom")

    app.add_api_route("/boom", boom)
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as raw:
        response = await raw.get("/boom")
    assert response.status_code == 500
    assert response.json() == {
        "error": {"code": "INTERNAL", "message": "Internal server error"}
    }
    assert metric_value("prettycash_unhandled_errors_total") == before + 1
    assert metric_value(
        "prettycash_http_requests_total",
        {"method": "GET", "route": "unmatched", "status": "500"},
    ) >= 1


async def test_health_still_succeeds_when_request_counter_raises(client, monkeypatch):
    monkeypatch.setattr(middleware_module, "HTTP_REQUESTS_TOTAL", _ExplodingMetric())
    response = await client.get("/api/v1/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_missing_auth_still_returns_401_when_app_error_counter_raises(
    client, monkeypatch
):
    monkeypatch.setattr(main_module, "API_ERRORS_TOTAL", _ExplodingMetric())
    response = await client.get("/api/v1/jobs/abc123")
    assert response.status_code == 401
    assert response.json() == {
        "error": {"code": "UNAUTHORIZED", "message": "Invalid API key"}
    }


async def test_validation_still_returns_422_when_validation_counter_raises(
    client, monkeypatch
):
    monkeypatch.setattr(main_module, "VALIDATION_FAILURES_TOTAL", _ExplodingMetric())
    response = await client.post(
        "/api/v1/analyze-receipt",
        json={"image": {"mimeType": "image/png"}},
        headers={"X-API-Key": "test-vision-key", "Authorization": "Bearer test-user"},
    )
    assert response.status_code == 422
    assert response.json() == {
        "error": {"code": "UNPROCESSABLE", "message": "Invalid request"}
    }


async def test_unhandled_route_still_returns_500_envelope_when_counter_raises(
    client, monkeypatch
):
    monkeypatch.setattr(main_module, "UNHANDLED_ERRORS_TOTAL", _ExplodingMetric())
    app = client._transport.app

    async def boom():
        raise RuntimeError("boom")

    app.add_api_route("/boom", boom)
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as raw:
        response = await raw.get("/boom")
    assert response.status_code == 500
    assert response.json() == {
        "error": {"code": "INTERNAL", "message": "Internal server error"}
    }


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


class _AuthClient:
    def __init__(self, user=None, error=None):
        self._user = user
        self._error = error

    def get_user(self, token):
        if self._error is not None:
            raise self._error
        return SimpleNamespace(user=self._user)


def _auth_request(auth):
    state = SimpleNamespace(supabase=SimpleNamespace(auth=auth))
    return SimpleNamespace(
        headers={"Authorization": "Bearer token"},
        app=SimpleNamespace(state=state),
    )


def _supabase_count(metric_value, outcome):
    return metric_value(
        "prettycash_supabase_operations_total",
        {"operation": "auth.get_user", "outcome": outcome},
    ) or 0


def test_require_user_records_success(metric_value):
    before = _supabase_count(metric_value, "success")
    user = SimpleNamespace(id="user-1")

    result = require_user(_auth_request(_AuthClient(user=user)))

    assert result is user
    assert _supabase_count(metric_value, "success") == before + 1


def test_require_user_records_auth_rejection(metric_value):
    before = _supabase_count(metric_value, "rejected")
    error = AuthApiError("bad jwt", 401, "bad_jwt")

    with pytest.raises(UnauthorizedError):
        require_user(_auth_request(_AuthClient(error=error)))

    assert _supabase_count(metric_value, "rejected") == before + 1


def test_require_user_records_missing_user_as_rejected(metric_value):
    before = _supabase_count(metric_value, "rejected")

    with pytest.raises(UnauthorizedError):
        require_user(_auth_request(_AuthClient()))

    assert _supabase_count(metric_value, "rejected") == before + 1


def test_require_user_records_transport_error(metric_value):
    before = _supabase_count(metric_value, "error")

    with pytest.raises(UnauthorizedError):
        require_user(_auth_request(_AuthClient(error=RuntimeError("network down"))))

    assert _supabase_count(metric_value, "error") == before + 1


def test_lifespan_starts_and_stops_metrics_server(settings, monkeypatch):
    import app.main as main_module

    class FakeServer:
        def __init__(self):
            self.shutdown_called = False

        def shutdown(self):
            self.shutdown_called = True

    fake = FakeServer()
    calls = []
    monkeypatch.setattr(
        main_module,
        "start_metrics_server",
        lambda port, addr: calls.append((port, addr)) or fake,
    )
    settings = settings.model_copy(update={"metrics_port": 9270})
    app = main_module.create_app(
        settings, job_store=object(), redis_client=fakeredis.FakeRedis()
    )

    from fastapi.testclient import TestClient

    with TestClient(app):
        assert calls == [(9270, "127.0.0.1")]
    assert fake.shutdown_called is True


def test_lifespan_binds_and_clears_queue_depth(settings, monkeypatch):
    import app.main as main_module

    class FakeQueueRedis:
        def __init__(self):
            self.keys = []
            self.closed = False

        def llen(self, key):
            self.keys.append(key)
            return {"receipt:classify": 1, "receipt:queue": 2}[key]

        def close(self):
            self.closed = True

    redis_client = FakeQueueRedis()
    created = []
    monkeypatch.setattr(
        main_module.Redis,
        "from_url",
        classmethod(
            lambda cls, url, **kwargs: created.append((url, kwargs)) or redis_client
        ),
    )
    bound = []
    monkeypatch.setattr(main_module, "bind_queue_depth", bound.append)
    app = main_module.create_app(
        settings, job_store=object(), redis_client=fakeredis.FakeRedis()
    )

    from fastapi.testclient import TestClient

    with TestClient(app):
        assert created
        assert created[0][1]["socket_connect_timeout"] == 1.0
        assert created[0][1]["socket_timeout"] == 1.0
        provider = bound[-1]
        assert provider() == {"classify": 1, "extract": 2}
        assert redis_client.keys == ["receipt:classify", "receipt:queue"]
    assert bound[-1] is None
    assert redis_client.closed is True

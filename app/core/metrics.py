"""Prometheus metric definitions and primitive recording helpers.

This module is the shared metrics foundation for the API and workers. It must
stay dependency-light: standard library plus ``prometheus-client`` only. It
never imports ``app.services.*`` or ``app.queue.*``; call sites adapt their
records to the primitive helpers here.
"""

import importlib.metadata
import logging
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from functools import partial
from typing import Any

from prometheus_client import Counter, Gauge, Histogram, start_http_server

logger = logging.getLogger(__name__)

SERVICE_API = "api"
SERVICE_CLASSIFIER = "classifier"
SERVICE_WORKER = "worker"

# HTTP buckets from spec §5.3.
HTTP_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10)
# API operation buckets from spec §5.4.
IMAGE_BUCKETS = (0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5)
# Job buckets from spec §5.6.
JOB_BUCKETS = (0.1, 0.25, 0.5, 1, 2.5, 5, 10, 20, 30, 60, 120)
QUEUE_WAIT_BUCKETS = (0.1, 0.5, 1, 2.5, 5, 10, 30, 60, 120, 300)
E2E_BUCKETS = (1, 2.5, 5, 10, 20, 30, 60, 120, 300, 600)
NOUL_BUCKETS = (0.01, 0.05, 0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 0.95, 0.99, 1.0)
# LLM buckets from spec §5.7.
LLM_BUCKETS = (0.1, 0.25, 0.5, 1, 2.5, 5, 10, 20, 30, 60)
# External call buckets from spec §5.8.
REVENUECAT_BUCKETS = (0.05, 0.1, 0.25, 0.5, 1, 1.5, 3)
SUPABASE_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5)

# --- HTTP metrics (spec §5.3) -------------------------------------------------

HTTP_REQUESTS_TOTAL = Counter(
    "prettycash_http_requests_total",
    "Total HTTP requests.",
    ["method", "route", "status"],
)
HTTP_REQUEST_DURATION_SECONDS = Histogram(
    "prettycash_http_request_duration_seconds",
    "HTTP request duration in seconds.",
    ["method", "route", "status_class"],
    buckets=HTTP_BUCKETS,
)
HTTP_REQUESTS_IN_FLIGHT = Gauge(
    "prettycash_http_requests_in_flight",
    "HTTP requests currently being processed.",
)
API_ERRORS_TOTAL = Counter(
    "prettycash_api_errors_total",
    "Total application errors handled by the API.",
    ["code"],
)
VALIDATION_FAILURES_TOTAL = Counter(
    "prettycash_validation_failures_total",
    "Total request validation failures.",
)
UNHANDLED_ERRORS_TOTAL = Counter(
    "prettycash_unhandled_errors_total",
    "Total unhandled exceptions.",
)

# --- API operation metrics (spec §5.4) ---------------------------------------

JOB_REQUESTS_TOTAL = Counter(
    "prettycash_job_requests_total",
    "Total analysis job requests created or deduplicated.",
    ["result"],
)
IMAGE_PROCESSING_SECONDS = Histogram(
    "prettycash_image_processing_seconds",
    "Image decoding and processing duration in seconds.",
    ["outcome"],
    buckets=IMAGE_BUCKETS,
)
ENQUEUE_ERRORS_TOTAL = Counter(
    "prettycash_enqueue_errors_total",
    "Total queue enqueue failures.",
    ["queue"],
)
REVENUECAT_WEBHOOK_EVENTS_TOTAL = Counter(
    "prettycash_revenuecat_webhook_events_total",
    "Total RevenueCat webhook events by type and outcome.",
    ["type", "outcome"],
)

# --- Queue metrics (spec §5.5) ------------------------------------------------
#
# The API owns queue-depth metrics, so these three are registered lazily by
# ``bind_queue_depth``. Workers never call it and therefore never export them.

QUEUE_DEPTH: Gauge | None = None
REDIS_UP: Gauge | None = None
QUEUE_DEPTH_READ_ERRORS_TOTAL: Counter | None = None

DEQUEUE_ERRORS_TOTAL = Counter(
    "prettycash_dequeue_errors_total",
    "Total dequeue failures.",
    ["stage"],
)

# --- Job metrics (spec §5.6) --------------------------------------------------

JOB_PROCESSING_SECONDS = Histogram(
    "prettycash_job_processing_seconds",
    "Job processing duration in seconds.",
    ["stage", "outcome"],
    buckets=JOB_BUCKETS,
)
JOBS_TOTAL = Counter(
    "prettycash_jobs_total",
    "Total processed jobs by stage and outcome.",
    ["stage", "outcome"],
)
JOB_FAILURES_TOTAL = Counter(
    "prettycash_job_failures_total",
    "Total failed jobs by stage and error code.",
    ["stage", "code"],
)
JOB_QUEUE_WAIT_SECONDS = Histogram(
    "prettycash_job_queue_wait_seconds",
    "Time spent waiting in a queue before processing started, in seconds.",
    ["stage"],
    buckets=QUEUE_WAIT_BUCKETS,
)
JOB_E2E_SECONDS = Histogram(
    "prettycash_job_e2e_seconds",
    "End-to-end job latency in seconds.",
    ["stage", "outcome"],
    buckets=E2E_BUCKETS,
)
CLASSIFIER_DECISIONS_TOTAL = Counter(
    "prettycash_classifier_decisions_total",
    "Total classifier decisions.",
    ["decision"],
)
CLASSIFIER_NOUL = Histogram(
    "prettycash_classifier_noul",
    "Classifier negative-log-likelihood score distribution.",
    buckets=NOUL_BUCKETS,
)
CLASSIFIER_FALLBACKS_TOTAL = Counter(
    "prettycash_classifier_fallbacks_total",
    "Total classifier fallbacks by reason.",
    ["reason"],
)
WORKER_LAST_ACTIVITY_TIMESTAMP_SECONDS = Gauge(
    "prettycash_worker_last_activity_timestamp_seconds",
    "Unix timestamp of the last worker activity.",
    ["stage"],
)

# --- LLM metrics (spec §5.7) --------------------------------------------------

LLM_CALLS_TOTAL = Counter(
    "prettycash_llm_calls_total",
    "Total LLM calls.",
    ["provider", "model", "outcome", "error"],
)
LLM_CALL_DURATION_SECONDS = Histogram(
    "prettycash_llm_call_duration_seconds",
    "LLM call duration in seconds.",
    ["provider", "model", "outcome"],
    buckets=LLM_BUCKETS,
)
LLM_TOKENS_TOTAL = Counter(
    "prettycash_llm_tokens_total",
    "Total LLM tokens by kind.",
    ["provider", "model", "kind"],
)
LLM_COST_USD_TOTAL = Counter(
    "prettycash_llm_cost_usd_total",
    "Total LLM cost in US dollars.",
    ["provider", "model"],
)

# --- External call metrics (spec §5.8) ---------------------------------------

REVENUECAT_REQUESTS_TOTAL = Counter(
    "prettycash_revenuecat_requests_total",
    "Total RevenueCat HTTP attempts by outcome.",
    ["outcome"],
)
REVENUECAT_REQUEST_DURATION_SECONDS = Histogram(
    "prettycash_revenuecat_request_duration_seconds",
    "RevenueCat HTTP attempt duration in seconds.",
    ["outcome"],
    buckets=REVENUECAT_BUCKETS,
)
SUPABASE_OPERATIONS_TOTAL = Counter(
    "prettycash_supabase_operations_total",
    "Total Supabase client operations.",
    ["operation", "outcome"],
)
SUPABASE_OPERATION_DURATION_SECONDS = Histogram(
    "prettycash_supabase_operation_duration_seconds",
    "Supabase client operation duration in seconds.",
    ["operation", "outcome"],
    buckets=SUPABASE_BUCKETS,
)

# --- Runtime metrics (spec §5.9) ---------------------------------------------

BUILD_INFO = Gauge(
    "prettycash_build_info",
    "Build information for the running service.",
    ["service", "version", "environment"],
)

SUPABASE_OPERATIONS = (
    "auth.get_user",
    "jobs.create",
    "jobs.find_by_request_id",
    "jobs.mark_processing",
    "jobs.record_classification",
    "jobs.reject",
    "jobs.complete",
    "jobs.fail",
    "jobs.get",
    "profiles.select",
    "profiles.sync_update",
    "profiles.webhook_update",
)

_KNOWN_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"})
_KNOWN_ERRORS = frozenset(
    {"none", "provider_unavailable", "invalid_response", "invalid_score", "other"}
)

QUEUE_NAMES = ("classify", "extract")
_QUEUE_SNAPSHOT_TTL_SECONDS = 1.0

QueueDepthProvider = Callable[[], Mapping[str, int]]

_queue_depth_provider: QueueDepthProvider | None = None
_queue_snapshot_lock = threading.Lock()
_queue_snapshot_expires_at = 0.0
_queue_snapshot_values: Mapping[str, int] | None = None
_queue_snapshot_ok = False


def package_version() -> str:
    """Return the installed PrettyCash version, falling back to ``0.1.0``."""
    try:
        return importlib.metadata.version("prettycash-backend")
    except importlib.metadata.PackageNotFoundError:
        return "0.1.0"


def start_metrics_server(port: int, addr: str) -> Any | None:
    """Start the Prometheus HTTP listener, failing open on bind errors."""
    if port == 0:
        return None
    try:
        httpd, _thread = start_http_server(port, addr=addr)
        return httpd
    except (OSError, ValueError, OverflowError):
        logger.error(
            "Failed to start metrics server on %s:%s", addr, port, exc_info=True
        )
        return None


def set_build_info(service: str, version: str, environment: str) -> None:
    BUILD_INFO.labels(
        service=service, version=version, environment=environment
    ).set(1)


def normalize_method(method: str) -> str:
    normalized = method.upper()
    return normalized if normalized in _KNOWN_METHODS else "other"


def normalize_error(error: str | None) -> str:
    if error is None:
        return "none"
    return error if error in _KNOWN_ERRORS else "other"


def safe_record(operation: Callable[[], Any]) -> None:
    """Run one metric recording operation, logging and swallowing failures.

    Metric recording must never change request behavior (spec §5.11), so API
    call sites use this helper instead of touching metric objects directly.
    """
    try:
        operation()
    except Exception:
        logger.warning("Failed to record metrics; continuing", exc_info=True)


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
) -> None:
    """Record one LLM call. Metric failures are logged, never raised."""
    try:
        LLM_CALLS_TOTAL.labels(
            provider=provider,
            model=model,
            outcome=outcome,
            error=normalize_error(error),
        ).inc()
        LLM_CALL_DURATION_SECONDS.labels(
            provider=provider, model=model, outcome=outcome
        ).observe(duration_seconds)
        if input_tokens is not None:
            LLM_TOKENS_TOTAL.labels(
                provider=provider, model=model, kind="input"
            ).inc(input_tokens)
        if output_tokens is not None:
            LLM_TOKENS_TOTAL.labels(
                provider=provider, model=model, kind="output"
            ).inc(output_tokens)
        if total_tokens is not None:
            LLM_TOKENS_TOTAL.labels(
                provider=provider, model=model, kind="total"
            ).inc(total_tokens)
        if cost_usd is not None:
            LLM_COST_USD_TOTAL.labels(provider=provider, model=model).inc(cost_usd)
    except Exception:
        logger.warning("Failed to record LLM metrics; continuing", exc_info=True)


@dataclass
class SupabaseOperation:
    """Mutable outcome carrier yielded by :func:`track_supabase`."""

    operation: str
    outcome: str = "success"


@contextmanager
def track_supabase(operation: str) -> Iterator[SupabaseOperation]:
    """Time and count one Supabase client call.

    Callers may set ``operation.outcome`` to a bounded outcome such as
    ``conflict``, ``rejected``, or ``no_profile``. An exception forces the
    ``error`` outcome and is re-raised unchanged.
    """
    op = SupabaseOperation(operation=operation)
    started = time.perf_counter()
    try:
        yield op
    except BaseException:
        op.outcome = "error"
        raise
    finally:
        duration = time.perf_counter() - started
        try:
            SUPABASE_OPERATIONS_TOTAL.labels(
                operation=operation, outcome=op.outcome
            ).inc()
            SUPABASE_OPERATION_DURATION_SECONDS.labels(
                operation=operation, outcome=op.outcome
            ).observe(duration)
        except Exception:
            logger.warning(
                "Failed to record Supabase metrics; continuing", exc_info=True
            )


def _queue_depth_value(queue: str) -> float:
    values = _read_queue_snapshot()
    if values is None:
        return float("nan")
    return float(values.get(queue, 0))


def _redis_up_value() -> float:
    return 1.0 if _read_queue_snapshot() is not None else 0.0


def _read_queue_snapshot() -> Mapping[str, int] | None:
    """Return a cached queue snapshot, or ``None`` when it is unavailable."""
    global _queue_snapshot_expires_at, _queue_snapshot_ok, _queue_snapshot_values

    try:
        with _queue_snapshot_lock:
            provider = _queue_depth_provider
            if provider is None:
                return None

            now = time.monotonic()
            if now < _queue_snapshot_expires_at:
                return _queue_snapshot_values if _queue_snapshot_ok else None

            try:
                snapshot = provider()
            except Exception:
                logger.warning("Queue depth provider failed", exc_info=True)
                snapshot = None

            if snapshot is None:
                counter = QUEUE_DEPTH_READ_ERRORS_TOTAL
                if counter is not None:
                    counter.inc()
                _queue_snapshot_values = None
                _queue_snapshot_ok = False
            else:
                _queue_snapshot_values = {
                    str(queue): int(depth) for queue, depth in snapshot.items()
                }
                _queue_snapshot_ok = True

            _queue_snapshot_expires_at = now + _QUEUE_SNAPSHOT_TTL_SECONDS
            return _queue_snapshot_values if _queue_snapshot_ok else None
    except Exception:
        logger.warning("Failed to read queue depth snapshot", exc_info=True)
        return None


def _ensure_queue_metrics_locked() -> None:
    """Create and register the queue metrics once. Caller holds the lock."""
    global QUEUE_DEPTH, REDIS_UP, QUEUE_DEPTH_READ_ERRORS_TOTAL

    if QUEUE_DEPTH is not None:
        return

    QUEUE_DEPTH = Gauge(
        "prettycash_queue_depth",
        "Queue depth sampled at scrape time.",
        ["queue"],
    )
    for queue_name in QUEUE_NAMES:
        QUEUE_DEPTH.labels(queue=queue_name).set_function(
            partial(_queue_depth_value, queue_name)
        )
    REDIS_UP = Gauge(
        "prettycash_redis_up",
        "Whether the last queue-depth Redis snapshot succeeded.",
    )
    REDIS_UP.set_function(_redis_up_value)
    QUEUE_DEPTH_READ_ERRORS_TOTAL = Counter(
        "prettycash_queue_depth_read_errors_total",
        "Total queue-depth snapshot read failures.",
    )


def bind_queue_depth(provider: QueueDepthProvider | None) -> None:
    """Bind the scrape-time queue-depth provider (``None`` clears it)."""
    global _queue_depth_provider, _queue_snapshot_expires_at
    global _queue_snapshot_ok, _queue_snapshot_values

    with _queue_snapshot_lock:
        if provider is not None:
            _ensure_queue_metrics_locked()
        _queue_depth_provider = provider
        _queue_snapshot_expires_at = 0.0
        _queue_snapshot_values = None
        _queue_snapshot_ok = False

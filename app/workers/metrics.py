"""Worker-facing metric recording helpers.

Every helper swallows and logs metric errors so instrumentation can never
change job behavior (spec §5.11).
"""

import logging
import time

from app.core.metrics import (
    CLASSIFIER_DECISIONS_TOTAL,
    CLASSIFIER_FALLBACKS_TOTAL,
    CLASSIFIER_NOUL,
    DEQUEUE_ERRORS_TOTAL,
    ENQUEUE_ERRORS_TOTAL,
    JOB_E2E_SECONDS,
    JOB_FAILURES_TOTAL,
    JOB_PROCESSING_SECONDS,
    JOB_QUEUE_WAIT_SECONDS,
    JOBS_TOTAL,
    WORKER_LAST_ACTIVITY_TIMESTAMP_SECONDS,
)

logger = logging.getLogger(__name__)


def record_job_outcome(
    *,
    stage: str,
    outcome: str,
    started: float,
    enqueued_at: float | None,
    record_e2e: bool = True,
) -> None:
    """Record one attempt's counter, processing duration, and optional e2e."""
    try:
        JOBS_TOTAL.labels(stage=stage, outcome=outcome).inc()
        JOB_PROCESSING_SECONDS.labels(stage=stage, outcome=outcome).observe(
            time.monotonic() - started
        )
        if record_e2e and enqueued_at is not None:
            JOB_E2E_SECONDS.labels(stage=stage, outcome=outcome).observe(
                time.time() - enqueued_at
            )
    except Exception:
        logger.warning("Failed to record job outcome metrics; continuing", exc_info=True)


def record_job_failure(stage: str, code: str) -> None:
    """Record a failed job's existing bounded error code."""
    try:
        JOB_FAILURES_TOTAL.labels(stage=stage, code=code).inc()
    except Exception:
        logger.warning("Failed to record job failure metrics; continuing", exc_info=True)


def record_queue_wait(stage: str, queue_entered_at: float | None) -> None:
    """Observe queue wait when the producer stamped the job."""
    if queue_entered_at is None:
        return
    try:
        JOB_QUEUE_WAIT_SECONDS.labels(stage=stage).observe(
            time.time() - queue_entered_at
        )
    except Exception:
        logger.warning("Failed to record queue wait metrics; continuing", exc_info=True)


def mark_worker_activity(stage: str) -> None:
    """Stamp the worker heartbeat for a dequeue or processed job."""
    try:
        WORKER_LAST_ACTIVITY_TIMESTAMP_SECONDS.labels(stage=stage).set(time.time())
    except Exception:
        logger.warning("Failed to record worker activity; continuing", exc_info=True)


def record_dequeue_error(stage: str) -> None:
    """Count a failed dequeue attempt."""
    try:
        DEQUEUE_ERRORS_TOTAL.labels(stage=stage).inc()
    except Exception:
        logger.warning("Failed to record dequeue errors; continuing", exc_info=True)


def record_classifier_decision(decision: str) -> None:
    """Count one accept/reject classifier decision."""
    try:
        CLASSIFIER_DECISIONS_TOTAL.labels(decision=decision).inc()
    except Exception:
        logger.warning("Failed to record classifier decision; continuing", exc_info=True)


def observe_classifier_noul(noul: float) -> None:
    """Observe a successful classifier score."""
    try:
        CLASSIFIER_NOUL.observe(noul)
    except Exception:
        logger.warning("Failed to record classifier noul; continuing", exc_info=True)


def record_classifier_fallback(reason: str) -> None:
    """Count one fallback to extraction by bounded reason."""
    try:
        CLASSIFIER_FALLBACKS_TOTAL.labels(reason=reason).inc()
    except Exception:
        logger.warning("Failed to record classifier fallback; continuing", exc_info=True)


def record_enqueue_error(queue: str) -> None:
    """Count one queue enqueue failure."""
    try:
        ENQUEUE_ERRORS_TOTAL.labels(queue=queue).inc()
    except Exception:
        logger.warning("Failed to record enqueue error; continuing", exc_info=True)

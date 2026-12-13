import threading
import time

import pytest

from app.queue.base import Job
from app.queue.sync import SyncQueue
from app.services.analytics import LLMCallRecord
from app.services.receipt import ReceiptDraft
from app.workers.worker import process_job, run_worker


class FakeAnalyzer:
    def analyze(self, image_bytes: bytes, mime_type: str, **kwargs) -> ReceiptDraft:
        return ReceiptDraft(merchant="X", amount=1.0)


class FailingAnalyzer:
    def analyze(self, image_bytes: bytes, mime_type: str, **kwargs) -> ReceiptDraft:
        raise RuntimeError("boom")


class RecordingAnalyzer:
    def __init__(self):
        self.kwargs = None

    def analyze(self, image_bytes: bytes, mime_type: str, **kwargs) -> ReceiptDraft:
        self.kwargs = kwargs
        return ReceiptDraft(merchant="X", amount=1.0)


def test_process_job_completes(job_store):
    job = Job(job_id="job-1", image_base64="aGk=", mime_type="image/jpeg")
    draft = process_job(job, FakeAnalyzer(), job_store)
    assert draft.merchant == "X"
    assert job_store.get("job-1")["status"] == "completed"
    assert job_store.get("job-1")["result"]["merchant"] == "X"


def test_process_job_passes_category_fields(job_store):
    job = Job(
        job_id="job-1",
        image_base64="aGk=",
        mime_type="image/jpeg",
        auto_categorize=True,
        categories=[{"id": "cat-food", "name": "Food", "description": "Groceries"}],
    )
    analyzer = RecordingAnalyzer()

    process_job(job, analyzer, job_store)

    assert analyzer.kwargs["categories"] == [
        {"id": "cat-food", "name": "Food", "description": "Groceries"}
    ]
    assert analyzer.kwargs["auto_categorize"] is True
    assert analyzer.kwargs["job_id"] == "job-1"
    assert callable(analyzer.kwargs["on_llm_call"])


class FakeAnalytics:
    def __init__(self):
        self.calls = []

    def capture_generation(self, record, **kwargs):
        self.calls.append((record, kwargs))


class EmittingAnalyzer:
    def analyze(self, image_bytes: bytes, mime_type: str, **kwargs) -> ReceiptDraft:
        callback = kwargs.get("on_llm_call")
        if callback is not None:
            callback(
                LLMCallRecord(
                    model="gemini/gemini-3.1-flash-lite",
                    provider="google",
                    input_tokens=10,
                    output_tokens=2,
                    total_tokens=12,
                    cost_usd=0.001,
                    cost_source="litellm",
                    latency_seconds=0.5,
                )
            )
        return ReceiptDraft(merchant="X", amount=1.0)


def test_process_job_emits_extraction_event(job_store):
    job = Job(
        job_id="job-1",
        image_base64="aGk=",
        mime_type="image/jpeg",
        auto_categorize=True,
        user_id="user-1",
    )
    analytics = FakeAnalytics()

    process_job(job, EmittingAnalyzer(), job_store, analytics)

    assert len(analytics.calls) == 1
    record, kwargs = analytics.calls[0]
    assert record.model == "gemini/gemini-3.1-flash-lite"
    assert kwargs == {
        "job_id": "job-1",
        "span_name": "receipt_extraction",
        "user_id": "user-1",
        "auto_categorize": True,
    }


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


def test_process_job_fails_on_error(job_store):
    job = Job(job_id="job-1", image_base64="aGk=", mime_type="image/jpeg")
    with pytest.raises(RuntimeError):
        process_job(job, FailingAnalyzer(), job_store)
    assert job_store.get("job-1")["status"] == "failed"
    assert job_store.get("job-1")["error_code"] == "INTERNAL"
    assert job_store.get("job-1")["error_message"] == "Receipt analysis failed"


class MissingJobStore:
    def mark_processing(self, job_id: str) -> bool:
        return False


def test_process_job_skips_when_the_job_row_is_gone():
    analyzer = RecordingAnalyzer()
    result = process_job(
        Job(job_id="deleted", image_base64="aGk=", mime_type="image/jpeg"),
        analyzer,
        MissingJobStore(),
    )
    assert result is None
    assert analyzer.kwargs is None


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


class FailingFailStore:
    def mark_processing(self, job_id):
        return True

    def complete(self, job_id, result):
        raise AssertionError("complete should not be called")

    def fail(self, job_id, code, message):
        raise RuntimeError("db down")


def test_extraction_records_completed_and_e2e(job_store, metric_value):
    job = Job(
        job_id="job-1",
        image_base64="aGk=",
        mime_type="image/jpeg",
        enqueued_at=time.time() - 2,
        queue_entered_at=time.time() - 1,
    )
    process_job(job, FakeAnalyzer(), job_store)
    assert (
        metric_value("prettycash_jobs_total", {"stage": "extract", "outcome": "completed"})
        >= 1
    )
    assert (
        metric_value(
            "prettycash_job_processing_seconds_count",
            {"stage": "extract", "outcome": "completed"},
        )
        >= 1
    )
    assert (
        metric_value(
            "prettycash_job_e2e_seconds_count",
            {"stage": "extract", "outcome": "completed"},
        )
        >= 1
    )
    assert (
        metric_value("prettycash_job_queue_wait_seconds_count", {"stage": "extract"}) >= 1
    )


def test_extraction_records_failed(job_store, metric_value):
    job = Job(job_id="job-1", image_base64="aGk=", mime_type="image/jpeg")
    with pytest.raises(RuntimeError):
        process_job(job, FailingAnalyzer(), job_store)
    assert (
        metric_value("prettycash_jobs_total", {"stage": "extract", "outcome": "failed"})
        >= 1
    )
    assert (
        metric_value(
            "prettycash_job_failures_total", {"stage": "extract", "code": "INTERNAL"}
        )
        >= 1
    )


def test_extraction_terminal_write_failure_is_visible(metric_value):
    job = Job(job_id="job-1", image_base64="aGk=", mime_type="image/jpeg")
    with pytest.raises(RuntimeError):
        process_job(job, FakeAnalyzer(), FailingCompleteStore())
    assert (
        metric_value(
            "prettycash_jobs_total", {"stage": "extract", "outcome": "write_failed"}
        )
        >= 1
    )


def test_extraction_failure_write_failure_is_visible(metric_value):
    job = Job(job_id="job-1", image_base64="aGk=", mime_type="image/jpeg")
    with pytest.raises(RuntimeError, match="db down"):
        process_job(job, FailingAnalyzer(), FailingFailStore())
    assert (
        metric_value(
            "prettycash_jobs_total", {"stage": "extract", "outcome": "write_failed"}
        )
        >= 1
    )


def test_extraction_start_failure_is_visible(metric_value):
    job = Job(job_id="job-1", image_base64="aGk=", mime_type="image/jpeg")
    with pytest.raises(RuntimeError):
        process_job(job, FakeAnalyzer(), FailingStartStore())
    assert (
        metric_value(
            "prettycash_jobs_total", {"stage": "extract", "outcome": "start_failed"}
        )
        >= 1
    )


def test_extraction_records_skipped_deleted(metric_value):
    job = Job(job_id="job-1", image_base64="aGk=", mime_type="image/jpeg")
    assert process_job(job, FakeAnalyzer(), MissingJobStore()) is None
    assert (
        metric_value(
            "prettycash_jobs_total", {"stage": "extract", "outcome": "skipped_deleted"}
        )
        >= 1
    )


def test_extraction_skips_e2e_without_enqueued_at(job_store, metric_value):
    labels = {"stage": "extract", "outcome": "completed"}
    before = metric_value("prettycash_job_e2e_seconds_count", labels) or 0
    process_job(
        Job(job_id="job-1", image_base64="aGk=", mime_type="image/jpeg"),
        FakeAnalyzer(),
        job_store,
    )
    assert (metric_value("prettycash_job_e2e_seconds_count", labels) or 0) == before


def test_extraction_skips_queue_wait_without_queue_entered_at(job_store, metric_value):
    labels = {"stage": "extract"}
    before = metric_value("prettycash_job_queue_wait_seconds_count", labels) or 0
    process_job(
        Job(job_id="job-1", image_base64="aGk=", mime_type="image/jpeg"),
        FakeAnalyzer(),
        job_store,
    )
    assert (metric_value("prettycash_job_queue_wait_seconds_count", labels) or 0) == before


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
    assert (
        metric_value(
            "prettycash_worker_last_activity_timestamp_seconds", {"stage": "extract"}
        )
        > 0
    )


class FailingDequeueQueue(SyncQueue):
    def __init__(self, event):
        super().__init__()
        self.event = event

    def dequeue(self):
        self.event.set()
        raise RuntimeError("redis down")


def test_worker_records_dequeue_errors(job_store, metric_value):
    event = threading.Event()
    labels = {"stage": "extract"}
    before = metric_value("prettycash_dequeue_errors_total", labels) or 0
    run_worker(
        FailingDequeueQueue(event),
        FakeAnalyzer(),
        job_store,
        stop_event=event,
        poll_interval=0,
    )
    assert metric_value("prettycash_dequeue_errors_total", labels) == before + 1
    assert (
        metric_value(
            "prettycash_worker_last_activity_timestamp_seconds", {"stage": "extract"}
        )
        > 0
    )

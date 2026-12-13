import threading
import time

import pytest

from app.queue.base import Job
from app.queue.sync import SyncQueue
from app.services.analytics import LLMCallRecord
from app.services.jev import ClassificationResult, ClassifierUnavailable
from app.workers.classifier import NOT_A_RECEIPT_MESSAGE, process_job, run_worker


class FakeClassifier:
    def __init__(self, noul=0.9, error=None):
        self.noul = noul
        self.error = error

    def classify(self, image_bytes: bytes, on_call=None) -> ClassificationResult:
        if self.error is not None:
            raise self.error
        return ClassificationResult(noul=self.noul, model="typesafe/jev-1.14")


class FailingQueue:
    def enqueue(self, job: Job) -> None:
        raise RuntimeError("redis down")

    def dequeue(self) -> Job | None:
        return None

    def size(self) -> int:
        return 0


class RecordingStore:
    def __init__(self):
        self.rows = {}
        self.rejected = None

    def mark_processing(self, job_id: str) -> bool:
        self.rows.setdefault(job_id, {})["status"] = "processing"
        return True

    def record_classification(self, job_id: str, score: float, model: str) -> None:
        self.rows.setdefault(job_id, {}).update(
            {"classifier_score": score, "classifier_model": model}
        )

    def reject(self, job_id: str, code: str, message: str) -> None:
        self.rejected = (job_id, code, message)
        self.rows.setdefault(job_id, {}).update(
            {"status": "rejected", "error_code": code, "error_message": message}
        )

    def fail(self, job_id: str, code: str, message: str) -> None:
        self.rows.setdefault(job_id, {}).update(
            {"status": "failed", "error_code": code, "error_message": message}
        )

    def get(self, job_id: str):
        return self.rows.get(job_id)


class FailingRecordStore(RecordingStore):
    def record_classification(self, job_id: str, score: float, model: str) -> None:
        raise RuntimeError("db down")


class FailingRejectStore(RecordingStore):
    def reject(self, job_id: str, code: str, message: str) -> None:
        raise RuntimeError("db down")


def _job() -> Job:
    return Job(job_id="job-1", image_base64="aGk=", mime_type="image/jpeg")


def test_process_job_rejects_non_receipt(job_store):
    extract = SyncQueue()

    result = process_job(_job(), FakeClassifier(noul=0.1), extract, job_store, threshold=0.3)

    assert result is False
    row = job_store.get("job-1")
    assert row["status"] == "rejected"
    assert row["error_code"] == "NOT_A_RECEIPT"
    assert row["error_message"] == NOT_A_RECEIPT_MESSAGE
    assert row["classifier_score"] == 0.1
    assert row["classifier_model"] == "typesafe/jev-1.14"
    assert extract.size() == 0


def test_process_job_forwards_receipt(job_store):
    extract = SyncQueue()
    job = _job()

    result = process_job(job, FakeClassifier(noul=0.9), extract, job_store, threshold=0.3)

    assert result is True
    row = job_store.get("job-1")
    assert row["status"] == "processing"
    assert row["classifier_score"] == 0.9
    assert row["classifier_model"] == "typesafe/jev-1.14"
    assert extract.dequeue() == job


@pytest.mark.parametrize("error", [ClassifierUnavailable("down"), RuntimeError("boom")])
def test_process_job_fails_open_on_classifier_error(job_store, error):
    extract = SyncQueue()
    job = _job()

    result = process_job(job, FakeClassifier(error=error), extract, job_store, threshold=0.3)

    assert result is True
    row = job_store.get("job-1")
    assert row["status"] == "processing"
    assert "classifier_score" not in row
    assert extract.dequeue() == job


def test_process_job_fails_when_forwarding_fails(job_store):
    result = process_job(
        _job(), FakeClassifier(noul=0.9), FailingQueue(), job_store, threshold=0.3
    )

    assert result is False
    row = job_store.get("job-1")
    assert row["status"] == "failed"
    assert row["error_code"] == "INTERNAL"
    assert row["error_message"] == "Receipt processing failed"


class MissingJobStore(RecordingStore):
    def mark_processing(self, job_id: str) -> bool:
        return False


def test_process_job_skips_when_the_job_row_is_gone():
    extract = SyncQueue()
    result = process_job(
        _job(), FakeClassifier(noul=0.9), extract, MissingJobStore(), threshold=0.3
    )
    assert result is False
    assert extract.size() == 0


def test_process_job_forwards_category_fields(job_store):
    extract = SyncQueue()
    job = Job(
        job_id="job-1",
        image_base64="aGk=",
        mime_type="image/jpeg",
        auto_categorize=True,
        categories=[{"id": "cat-food", "name": "Food", "description": "Groceries"}],
        user_id="user-1",
    )

    result = process_job(job, FakeClassifier(noul=0.9), extract, job_store, threshold=0.3)

    assert result is True
    forwarded = extract.dequeue()
    assert forwarded is not None
    assert forwarded.auto_categorize is True
    assert forwarded.categories == [
        {"id": "cat-food", "name": "Food", "description": "Groceries"}
    ]
    assert forwarded.user_id == "user-1"


class FakeAnalytics:
    def __init__(self):
        self.calls = []

    def capture_generation(self, record, **kwargs):
        self.calls.append((record, kwargs))


class EmittingClassifier:
    def classify(self, image_bytes, on_call=None):
        if on_call is not None:
            on_call(
                LLMCallRecord(
                    model="openrouter/typesafe/jev-1.14",
                    provider="openrouter",
                    input_tokens=10,
                    output_tokens=1,
                    total_tokens=11,
                    cost_usd=0.0001,
                    cost_source="litellm",
                    latency_seconds=0.3,
                )
            )
        return ClassificationResult(noul=0.9, model="typesafe/jev-1.14")


def test_process_job_emits_classification_event(job_store):
    extract = SyncQueue()
    job = Job(
        job_id="job-1",
        image_base64="aGk=",
        mime_type="image/jpeg",
        auto_categorize=True,
        user_id="user-1",
    )
    analytics = FakeAnalytics()

    process_job(
        job,
        EmittingClassifier(),
        extract,
        job_store,
        threshold=0.3,
        analytics=analytics,
    )

    assert len(analytics.calls) == 1
    record, kwargs = analytics.calls[0]
    assert record.provider == "openrouter"
    assert kwargs == {
        "job_id": "job-1",
        "span_name": "receipt_classification",
        "user_id": "user-1",
        "auto_categorize": True,
    }


def test_record_failure_does_not_change_routing_to_reject():
    store = FailingRecordStore()
    extract = SyncQueue()

    result = process_job(_job(), FakeClassifier(noul=0.1), extract, store, threshold=0.3)

    assert result is False
    assert store.rejected == ("job-1", "NOT_A_RECEIPT", NOT_A_RECEIPT_MESSAGE)
    assert extract.size() == 0


def test_record_failure_does_not_prevent_forwarding_receipt():
    store = FailingRecordStore()
    extract = SyncQueue()
    job = _job()

    result = process_job(job, FakeClassifier(noul=0.9), extract, store, threshold=0.3)

    assert result is True
    assert extract.dequeue() == job


def test_reject_failure_does_not_forward_to_gemini():
    store = FailingRejectStore()
    extract = SyncQueue()

    result = process_job(_job(), FakeClassifier(noul=0.1), extract, store, threshold=0.3)

    assert result is False
    assert extract.size() == 0
    assert store.get("job-1")["status"] == "processing"


def test_classifier_records_decision_and_noul(job_store, metric_value):
    process_job(_job(), FakeClassifier(noul=0.9), SyncQueue(), job_store, threshold=0.3)
    assert (
        metric_value("prettycash_classifier_decisions_total", {"decision": "accept"}) >= 1
    )
    assert metric_value("prettycash_classifier_noul_count", {}) >= 1


def test_classifier_forward_failure_records_enqueue_error(job_store, metric_value):
    process_job(
        _job(), FakeClassifier(noul=0.9), FailingQueue(), job_store, threshold=0.3
    )
    assert metric_value("prettycash_enqueue_errors_total", {"queue": "extract"}) >= 1
    assert (
        metric_value(
            "prettycash_jobs_total", {"stage": "classifier", "outcome": "failed"}
        )
        >= 1
    )
    assert (
        metric_value(
            "prettycash_job_failures_total", {"stage": "classifier", "code": "INTERNAL"}
        )
        >= 1
    )


def test_classifier_reject_records_outcome_and_e2e(job_store, metric_value):
    job = Job(
        job_id="job-1",
        image_base64="aGk=",
        mime_type="image/jpeg",
        enqueued_at=time.time() - 2,
        queue_entered_at=time.time() - 1,
    )
    assert process_job(job, FakeClassifier(noul=0.1), SyncQueue(), job_store, 0.3) is False
    assert (
        metric_value("prettycash_classifier_decisions_total", {"decision": "reject"}) >= 1
    )
    assert (
        metric_value(
            "prettycash_jobs_total", {"stage": "classifier", "outcome": "rejected"}
        )
        >= 1
    )
    assert (
        metric_value(
            "prettycash_job_e2e_seconds_count",
            {"stage": "classifier", "outcome": "rejected"},
        )
        >= 1
    )
    assert (
        metric_value("prettycash_job_queue_wait_seconds_count", {"stage": "classifier"})
        >= 1
    )


def test_classifier_forward_success_records_forwarded_without_e2e(job_store, metric_value):
    job = Job(
        job_id="job-1",
        image_base64="aGk=",
        mime_type="image/jpeg",
        enqueued_at=time.time() - 2,
    )
    labels = {"stage": "classifier", "outcome": "forwarded"}
    before = metric_value("prettycash_job_e2e_seconds_count", labels) or 0
    assert process_job(job, FakeClassifier(noul=0.9), SyncQueue(), job_store, 0.3) is True
    assert metric_value("prettycash_jobs_total", labels) >= 1
    assert (metric_value("prettycash_job_e2e_seconds_count", labels) or 0) == before


def test_classifier_fallback_records_reason(job_store, metric_value):
    process_job(
        _job(),
        FakeClassifier(error=ClassifierUnavailable("Jev request failed")),
        SyncQueue(),
        job_store,
        threshold=0.3,
    )
    assert (
        metric_value(
            "prettycash_classifier_fallbacks_total", {"reason": "Jev request failed"}
        )
        >= 1
    )
    assert (
        metric_value("prettycash_jobs_total", {"stage": "classifier", "outcome": "forwarded"})
        >= 1
    )


def test_classifier_reject_write_failure_records_write_failed(metric_value):
    result = process_job(
        _job(), FakeClassifier(noul=0.1), SyncQueue(), FailingRejectStore(), threshold=0.3
    )
    assert result is False
    assert (
        metric_value(
            "prettycash_jobs_total", {"stage": "classifier", "outcome": "write_failed"}
        )
        >= 1
    )


class FailingFailStore(RecordingStore):
    def fail(self, job_id: str, code: str, message: str) -> None:
        raise RuntimeError("db down")


def test_classifier_forward_failure_write_failure_is_terminal(metric_value):
    job = Job(
        job_id="job-1",
        image_base64="aGk=",
        mime_type="image/jpeg",
        enqueued_at=time.time() - 2,
    )
    with pytest.raises(RuntimeError, match="db down"):
        process_job(
            job,
            FakeClassifier(noul=0.9),
            FailingQueue(),
            FailingFailStore(),
            threshold=0.3,
        )
    assert (
        metric_value(
            "prettycash_jobs_total", {"stage": "classifier", "outcome": "write_failed"}
        )
        >= 1
    )
    assert (
        metric_value(
            "prettycash_job_e2e_seconds_count",
            {"stage": "classifier", "outcome": "write_failed"},
        )
        >= 1
    )


class FailingStartStore(RecordingStore):
    def mark_processing(self, job_id: str) -> bool:
        raise RuntimeError("db down")


def test_classifier_start_failure_is_visible(metric_value):
    with pytest.raises(RuntimeError):
        process_job(_job(), FakeClassifier(noul=0.9), SyncQueue(), FailingStartStore(), 0.3)
    assert (
        metric_value(
            "prettycash_jobs_total", {"stage": "classifier", "outcome": "start_failed"}
        )
        >= 1
    )


def test_classifier_records_skipped_deleted(metric_value):
    assert (
        process_job(
            _job(), FakeClassifier(noul=0.9), SyncQueue(), MissingJobStore(), threshold=0.3
        )
        is False
    )
    assert (
        metric_value(
            "prettycash_jobs_total", {"stage": "classifier", "outcome": "skipped_deleted"}
        )
        >= 1
    )


class StoppingQueue(SyncQueue):
    def __init__(self, event):
        super().__init__()
        self.event = event

    def dequeue(self):
        self.event.set()
        return None


def test_classifier_worker_heartbeat_updates_on_empty_poll(job_store, metric_value):
    event = threading.Event()
    run_worker(
        StoppingQueue(event),
        SyncQueue(),
        FakeClassifier(),
        job_store,
        threshold=0.3,
        stop_event=event,
        poll_interval=0,
    )
    assert (
        metric_value(
            "prettycash_worker_last_activity_timestamp_seconds", {"stage": "classifier"}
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


def test_classifier_worker_records_dequeue_errors(job_store, metric_value):
    event = threading.Event()
    labels = {"stage": "classifier"}
    before = metric_value("prettycash_dequeue_errors_total", labels) or 0
    run_worker(
        FailingDequeueQueue(event),
        SyncQueue(),
        FakeClassifier(),
        job_store,
        threshold=0.3,
        stop_event=event,
        poll_interval=0,
    )
    assert metric_value("prettycash_dequeue_errors_total", labels) == before + 1
    assert (
        metric_value(
            "prettycash_worker_last_activity_timestamp_seconds", {"stage": "classifier"}
        )
        > 0
    )

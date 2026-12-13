from postgrest.exceptions import APIError

from app.store.base import JobStatus
from app.store.supabase import SupabaseJobStore


class FakeResponse:
    def __init__(self, data):
        self.data = data


class FakeQuery:
    def __init__(self, client):
        self._client = client

    def insert(self, data):
        self._client.calls.append(("insert", data))
        return self

    def update(self, data):
        self._client.calls.append(("update", data))
        return self

    def select(self, *cols):
        self._client.calls.append(("select", cols))
        return self

    def eq(self, col, val):
        self._client.calls.append(("eq", col, val))
        return self

    def limit(self, count):
        self._client.calls.append(("limit", count))
        return self

    def execute(self):
        if self._client.data_queue:
            return FakeResponse(self._client.data_queue.pop(0))
        return FakeResponse(self._client.next_data)


class FakeSupabaseClient:
    def __init__(self):
        self.calls = []
        self.next_data = []
        self.data_queue = []

    def table(self, name):
        return FakeQuery(self)


class UniqueViolationQuery(FakeQuery):
    def execute(self):
        if self._client.calls[-1][0] == "insert":
            raise APIError({"message": "duplicate key", "code": "23505"})
        self._client.selects += 1
        if self._client.selects == 1:
            return FakeResponse([])
        return FakeResponse([{"id": "winner"}])


class UniqueViolationClient(FakeSupabaseClient):
    def __init__(self):
        super().__init__()
        self.selects = 0

    def table(self, name):
        return UniqueViolationQuery(self)


def test_create_returns_created_job():
    client = FakeSupabaseClient()
    client.next_data = [{"id": "abc"}]
    store = SupabaseJobStore(client)
    result = store.create()
    assert result.job_id == "abc"
    assert result.created is True
    assert client.calls[0] == ("insert", {"status": JobStatus.PENDING.value})


def test_create_with_existing_request_id_returns_existing_job():
    client = FakeSupabaseClient()
    client.next_data = [{"id": "existing"}]
    store = SupabaseJobStore(client)
    result = store.create("request-1")
    assert result.job_id == "existing"
    assert result.created is False
    assert not any(call[0] == "insert" for call in client.calls)


def test_create_with_new_request_id_inserts_request_id():
    client = FakeSupabaseClient()
    client.data_queue = [[], [{"id": "abc"}]]
    store = SupabaseJobStore(client)
    result = store.create("request-1")
    assert result.job_id == "abc"
    assert result.created is True
    assert (
        "insert",
        {"status": JobStatus.PENDING.value, "request_id": "request-1"},
    ) in client.calls


def test_create_recovers_from_unique_violation():
    client = UniqueViolationClient()
    store = SupabaseJobStore(client)
    result = store.create("request-1")
    assert result.job_id == "winner"
    assert result.created is False


def test_mark_processing():
    client = FakeSupabaseClient()
    client.next_data = [{"id": "abc"}]
    store = SupabaseJobStore(client)
    result = store.mark_processing("abc")
    assert result is True
    assert client.calls[0] == ("update", {"status": JobStatus.PROCESSING.value})
    assert client.calls[1] == ("eq", "id", "abc")
    assert client.calls[2] == ("select", ("id",))


def test_mark_processing_returns_false_when_no_row():
    client = FakeSupabaseClient()
    client.next_data = []
    store = SupabaseJobStore(client)
    assert store.mark_processing("missing") is False


def test_complete_updates_result():
    client = FakeSupabaseClient()
    store = SupabaseJobStore(client)
    store.complete("abc", {"merchant": "X", "amount": 1.0})
    assert client.calls[0] == (
        "update",
        {"status": JobStatus.COMPLETED.value, "result": {"merchant": "X", "amount": 1.0}},
    )


def test_fail_updates_error():
    client = FakeSupabaseClient()
    store = SupabaseJobStore(client)
    store.fail("abc", "INTERNAL", "boom")
    assert client.calls[0] == (
        "update",
        {"status": JobStatus.FAILED.value, "error_code": "INTERNAL", "error_message": "boom"},
    )


def test_record_classification_updates_score_and_model():
    client = FakeSupabaseClient()
    store = SupabaseJobStore(client)
    store.record_classification("abc", 0.42, "typesafe/jev-1.14")
    assert client.calls[0] == (
        "update",
        {"classifier_score": 0.42, "classifier_model": "typesafe/jev-1.14"},
    )
    assert client.calls[1] == ("eq", "id", "abc")


def test_reject_updates_status_and_error():
    client = FakeSupabaseClient()
    store = SupabaseJobStore(client)
    store.reject(
        "abc", "NOT_A_RECEIPT", "This image doesn't look like a receipt or invoice."
    )
    assert client.calls[0] == (
        "update",
        {
            "status": JobStatus.REJECTED.value,
            "error_code": "NOT_A_RECEIPT",
            "error_message": "This image doesn't look like a receipt or invoice.",
        },
    )
    assert client.calls[1] == ("eq", "id", "abc")


def test_get_returns_row_or_none():
    client = FakeSupabaseClient()
    store = SupabaseJobStore(client)
    client.next_data = [{"id": "abc", "status": "completed"}]
    assert store.get("abc") == {"id": "abc", "status": "completed"}
    client.next_data = []
    assert store.get("abc") is None


def test_create_existing_request_id_counts_lookup_not_insert(metric_value):
    insert_labels = {"operation": "jobs.create", "outcome": "success"}
    lookup_labels = {"operation": "jobs.find_by_request_id", "outcome": "success"}
    insert_before = (
        metric_value("prettycash_supabase_operations_total", insert_labels) or 0
    )
    lookup_before = (
        metric_value("prettycash_supabase_operations_total", lookup_labels) or 0
    )

    client = FakeSupabaseClient()
    client.next_data = [{"id": "existing"}]
    result = SupabaseJobStore(client).create("request-1")

    assert result.created is False
    assert (
        metric_value("prettycash_supabase_operations_total", lookup_labels)
        == lookup_before + 1
    )
    assert (
        metric_value("prettycash_supabase_operations_total", insert_labels)
        == insert_before
    )


def test_store_operations_record_expected_operation_names(metric_value):
    operations = (
        "jobs.mark_processing",
        "jobs.record_classification",
        "jobs.reject",
        "jobs.complete",
        "jobs.fail",
        "jobs.get",
    )
    labels = {
        operation: {"operation": operation, "outcome": "success"}
        for operation in operations
    }
    before = {
        operation: metric_value("prettycash_supabase_operations_total", label) or 0
        for operation, label in labels.items()
    }

    client = FakeSupabaseClient()
    client.next_data = [{"id": "abc"}]
    store = SupabaseJobStore(client)
    store.mark_processing("abc")
    store.record_classification("abc", 0.5, "model")
    store.reject("abc", "CODE", "message")
    store.complete("abc", {"merchant": "X"})
    store.fail("abc", "CODE", "message")
    store.get("abc")

    for operation, label in labels.items():
        assert (
            metric_value("prettycash_supabase_operations_total", label)
            == before[operation] + 1
        )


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

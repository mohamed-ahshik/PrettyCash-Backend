from types import SimpleNamespace

import fakeredis
import httpx
import pytest

from app.api.deps import require_scan_access, require_user
from app.core.config import Settings
from app.main import create_app
from app.services.quota import Entitlement
from app.store.base import CreatedJob


class FakeJobStore:
    def __init__(self):
        self.rows = {}
        self.request_ids = {}
        self.counter = 0

    def create(self, request_id: str | None = None, user_id: str | None = None) -> CreatedJob:
        if request_id and request_id in self.request_ids:
            return CreatedJob(self.request_ids[request_id], False)
        self.counter += 1
        job_id = f"job-{self.counter}"
        self.rows[job_id] = {"status": "pending"}
        if request_id:
            self.request_ids[request_id] = job_id
        return CreatedJob(job_id, True)

    def mark_processing(self, job_id: str) -> bool:
        self.rows.setdefault(job_id, {})["status"] = "processing"
        return True

    def record_classification(self, job_id: str, score: float, model: str) -> None:
        row = self.rows.setdefault(job_id, {})
        row["classifier_score"] = score
        row["classifier_model"] = model

    def complete(self, job_id: str, result: dict) -> None:
        self.rows[job_id] = {"status": "completed", "result": result}

    def fail(self, job_id: str, code: str, message: str) -> None:
        self.rows[job_id] = {"status": "failed", "error_code": code, "error_message": message}

    def reject(self, job_id: str, code: str, message: str) -> None:
        row = self.rows.setdefault(job_id, {})
        row.update(
            {"status": "rejected", "error_code": code, "error_message": message}
        )

    def get(self, job_id: str, user_id: str | None = None) -> dict | None:
        return self.rows.get(job_id)


@pytest.fixture
def metric_value():
    from prometheus_client import REGISTRY

    def value(name: str, labels: dict[str, str] | None = None) -> float | None:
        return REGISTRY.get_sample_value(name, labels or {})

    return value


@pytest.fixture
def settings() -> Settings:
    return Settings(
        gemini_api_key="test-gemini-key",
        gemini_model="gemini-3.1-flash-lite",
        vision_api_key="test-vision-key",
        redis_url="redis://localhost:6379/0",
        supabase_url="https://example.supabase.co",
        supabase_service_role_key="test-service-role-key",
        supabase_anon_key="test-anon-key",
        rate_limit_per_minute=30,
    )


@pytest.fixture
def job_store() -> FakeJobStore:
    return FakeJobStore()


@pytest.fixture
def client(settings, job_store):
    redis_client = fakeredis.FakeRedis(decode_responses=True)
    app = create_app(settings, job_store=job_store, redis_client=redis_client)
    app.dependency_overrides[require_user] = lambda: SimpleNamespace(id="test-user")
    app.dependency_overrides[require_scan_access] = lambda: Entitlement(
        is_pro=True,
        can_scan=True,
        block_reason=None,
    )
    transport = httpx.ASGITransport(app=app)
    return httpx.AsyncClient(transport=transport, base_url="http://test")

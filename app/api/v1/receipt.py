import base64
import time

from fastapi import APIRouter, Depends, Header, Request
from starlette.concurrency import run_in_threadpool

from app.api.deps import require_api_key, require_rate_limit, require_scan_access, require_user
from app.api.v1.schemas import AnalyzeReceiptAccepted, AnalyzeReceiptRequest, JobStatusResponse
from app.core.errors import NotFoundError
from app.core.metrics import (
    ENQUEUE_ERRORS_TOTAL,
    IMAGE_PROCESSING_SECONDS,
    JOB_REQUESTS_TOTAL,
    safe_record,
)
from app.queue.base import Job
from app.services.image import decode_and_process

router = APIRouter()


@router.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@router.post("/analyze-receipt", response_model=AnalyzeReceiptAccepted, status_code=202)
async def analyze_receipt(
    payload: AnalyzeReceiptRequest,
    request: Request,
    idempotency_key: str | None = Header(
        default=None, alias="Idempotency-Key", min_length=1, max_length=128
    ),
    _token: str = Depends(require_rate_limit),
    _quota=Depends(require_scan_access),
    user=Depends(require_user),
):
    settings = request.app.state.settings
    queue = request.app.state.queue
    job_store = request.app.state.job_store

    started = time.perf_counter()
    try:
        image_bytes, mime_type = await run_in_threadpool(
            decode_and_process, payload.image.base64, settings
        )
    except Exception:
        duration = time.perf_counter() - started
        safe_record(
            lambda: IMAGE_PROCESSING_SECONDS.labels(outcome="error").observe(duration)
        )
        raise
    duration = time.perf_counter() - started
    safe_record(
        lambda: IMAGE_PROCESSING_SECONDS.labels(outcome="success").observe(duration)
    )

    created = job_store.create(idempotency_key, str(user.id))
    result = "created" if created.created else "duplicate"
    safe_record(lambda: JOB_REQUESTS_TOTAL.labels(result=result).inc())
    if created.created:
        try:
            queue.enqueue(
                Job(
                    job_id=created.job_id,
                    image_base64=base64.b64encode(image_bytes).decode(),
                    mime_type=mime_type,
                    auto_categorize=payload.autoCategorize,
                    categories=[category.model_dump() for category in payload.categories],
                    enqueued_at=time.time(),
                )
            )
        except Exception:
            safe_record(lambda: ENQUEUE_ERRORS_TOTAL.labels(queue="classify").inc())
            raise

    row = job_store.get(created.job_id, str(user.id))
    status = row["status"] if row else "pending"
    return {"jobId": created.job_id, "status": status}


@router.get(
    "/jobs/{job_id}",
    response_model=JobStatusResponse,
    response_model_exclude_none=True,
)
async def get_job(
    job_id: str,
    request: Request,
    _token: str = Depends(require_api_key),
    user=Depends(require_user),
):
    row = request.app.state.job_store.get(job_id, str(user.id))
    if row is None:
        raise NotFoundError("Job not found")
    return _to_status_response(row)


def _to_status_response(row: dict) -> dict:
    status = row["status"]
    if status == "completed":
        return {"status": status, "result": row["result"]}
    if status == "failed":
        return {
            "status": status,
            "error": {"code": row["error_code"], "message": row["error_message"]},
        }
    if status == "rejected":
        return {
            "status": status,
            "error": {"code": row["error_code"], "message": row["error_message"]},
        }
    return {"status": status}

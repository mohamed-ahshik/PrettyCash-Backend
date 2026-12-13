import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from redis import Redis
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.middleware import MetricsMiddleware, RouteTemplateResolver
from app.api.pages import DELETE_ACCOUNT_ASSETS
from app.api.pages import router as pages_router
from app.api.v1.router import api_router
from app.core.config import Settings, get_settings
from app.core.errors import AppError, ErrorCode, InternalError
from app.core.logging import configure_logging
from app.core.metrics import (
    API_ERRORS_TOTAL,
    SERVICE_API,
    UNHANDLED_ERRORS_TOTAL,
    VALIDATION_FAILURES_TOTAL,
    bind_queue_depth,
    package_version,
    safe_record,
    set_build_info,
    start_metrics_server,
)
from app.queue.redis import CLASSIFY_QUEUE, EXTRACT_QUEUE, RedisQueue
from app.services.quota import QuotaService
from app.services.ratelimit import RedisRateLimiter
from app.services.revenuecat import RevenueCatClient
from app.store.base import JobStore
from app.store.supabase import SupabaseJobStore
from supabase import create_client


def create_app(
    settings: Settings | None = None,
    *,
    job_store: JobStore | None = None,
    redis_client: Redis | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    redis_client = redis_client or Redis.from_url(settings.redis_url, decode_responses=True)
    supabase_client = create_client(settings.supabase_url, settings.supabase_service_role_key)
    job_store = job_store or SupabaseJobStore(supabase_client)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        server = start_metrics_server(settings.metrics_port, settings.metrics_addr)
        app.state.metrics_server = server
        queue_depth_redis = Redis.from_url(
            settings.redis_url,
            decode_responses=True,
            socket_connect_timeout=1.0,
            socket_timeout=1.0,
        )

        def queue_depth() -> dict[str, int]:
            return {
                "classify": queue_depth_redis.llen(CLASSIFY_QUEUE),
                "extract": queue_depth_redis.llen(EXTRACT_QUEUE),
            }

        bind_queue_depth(queue_depth)
        try:
            yield
        finally:
            if server is not None:
                server.shutdown()
            bind_queue_depth(None)
            queue_depth_redis.close()

    app = FastAPI(title="PrettyCash Backend", version="0.1.0", lifespan=lifespan)
    set_build_info(SERVICE_API, package_version(), settings.environment)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.state.settings = settings
    app.state.queue = RedisQueue(redis_client, CLASSIFY_QUEUE)
    app.state.rate_limiter = RedisRateLimiter(redis_client, settings.rate_limit_per_minute)
    app.state.job_store = job_store
    app.state.supabase = supabase_client
    revenuecat_key = settings.revenuecat_api_key.strip()
    revenuecat = None
    if revenuecat_key.startswith("goog_"):
        revenuecat = RevenueCatClient(
            revenuecat_key, settings.revenuecat_timeout_seconds
        )
    elif revenuecat_key:
        logging.getLogger(__name__).warning(
            "RevenueCat sync disabled: REVENUECAT_API_KEY is not a Play goog_ key"
        )
    app.state.quota = QuotaService(
        supabase_client, revenuecat, settings.revenuecat_sync_ttl_seconds
    )

    app.include_router(api_router)
    app.include_router(pages_router)
    app.mount(
        "/delete-account/assets",
        StaticFiles(directory=DELETE_ACCOUNT_ASSETS),
        name="delete-account-assets",
    )
    app.add_middleware(MetricsMiddleware, resolver=RouteTemplateResolver(app))

    @app.exception_handler(AppError)
    async def app_error_handler(request: Request, exc: AppError) -> JSONResponse:
        safe_record(lambda: API_ERRORS_TOTAL.labels(code=exc.code.value).inc())
        message = exc.default_message if exc.code == ErrorCode.INTERNAL else exc.message
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"code": exc.code.value, "message": message}},
        )

    @app.exception_handler(RequestValidationError)
    async def request_validation_error_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        safe_record(lambda: VALIDATION_FAILURES_TOTAL.inc())
        return JSONResponse(
            status_code=422,
            content={
                "error": {"code": ErrorCode.UNPROCESSABLE.value, "message": "Invalid request"}
            },
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_exception_handler(
        request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        code = ErrorCode.INTERNAL if exc.status_code >= 500 else ErrorCode.UNPROCESSABLE
        return JSONResponse(
            status_code=exc.status_code,
            content={"error": {"code": code.value, "message": str(exc.detail)}},
        )

    @app.exception_handler(Exception)
    async def unhandled_error_handler(request: Request, exc: Exception) -> JSONResponse:
        safe_record(lambda: UNHANDLED_ERRORS_TOTAL.inc())
        logging.getLogger(__name__).exception("Unhandled error", exc_info=exc)
        internal = InternalError()
        return JSONResponse(
            status_code=internal.status_code,
            content={"error": {"code": internal.code.value, "message": internal.message}},
        )

    return app

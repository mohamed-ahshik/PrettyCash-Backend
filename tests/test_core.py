import pytest

from app.core.config import Settings
from app.core.errors import (
    AppError,
    ErrorCode,
    InternalError,
    InvalidImageError,
    NotFoundError,
    RateLimitedError,
    UnauthorizedError,
    UnprocessableError,
)


def test_settings_defaults():
    s = Settings(
        _env_file=None,
        gemini_api_key="g",
        gemini_model="gemini-3.1-flash-lite",
        vision_api_key="v",
        redis_url="redis://localhost:6379/0",
        supabase_url="https://example.supabase.co",
        supabase_service_role_key="key",
        openrouter_jev_api_key="",
        posthog_project_api_key="",
        posthog_enabled=False,
    )
    assert s.gemini_model == "gemini-3.1-flash-lite"
    assert s.rate_limit_per_minute == 30
    assert s.max_image_bytes == 10 * 1024 * 1024
    assert s.max_image_dimension == 1600
    assert s.redis_url == "redis://localhost:6379/0"
    assert s.openrouter_jev_api_key == ""
    assert s.openrouter_jev_model == "typesafe/jev-1.14"
    assert s.receipt_classifier_threshold == 0.3
    assert s.receipt_category_confidence_threshold == 0.7
    assert s.openrouter_timeout_seconds == 5.0
    assert s.posthog_enabled is False
    assert s.posthog_project_api_key == ""
    assert s.posthog_host == "https://us.i.posthog.com"
    assert s.environment == "development"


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


def test_metrics_port_is_validated():
    with pytest.raises(ValueError):
        Settings(
            _env_file=None,
            gemini_api_key="g",
            vision_api_key="v",
            redis_url="redis://localhost:6379/0",
            supabase_url="https://example.supabase.co",
            supabase_service_role_key="key",
            metrics_port=65536,
        )


def test_app_error_carries_status_and_code():
    e = UnauthorizedError()
    assert e.status_code == 401
    assert e.code == ErrorCode.UNAUTHORIZED
    assert isinstance(e, AppError)


def test_app_error_custom_message():
    e = InvalidImageError("bad image")
    assert e.message == "bad image"


def test_all_error_codes_exist():
    assert {c.value for c in ErrorCode} == {
        "UNAUTHORIZED",
        "INVALID_IMAGE",
        "UNPROCESSABLE",
        "RATE_LIMITED",
        "INTERNAL",
        "NOT_FOUND",
        "NOT_A_RECEIPT",
        "SUBSCRIPTION_REQUIRED",
    }
    assert InternalError().status_code == 500
    assert RateLimitedError().status_code == 429
    assert UnprocessableError().status_code == 422
    assert NotFoundError().status_code == 404
    assert NotFoundError().code == ErrorCode.NOT_FOUND

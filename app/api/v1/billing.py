import secrets
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Header, Request
from starlette.concurrency import run_in_threadpool

from app.api.deps import require_user
from app.core.errors import UnauthorizedError
from app.core.metrics import REVENUECAT_WEBHOOK_EVENTS_TOTAL, track_supabase
from app.services.quota import Entitlement

router = APIRouter(prefix="/billing")


def _entitlement_payload(entitlement: Entitlement) -> dict[str, Any]:
    return {
        "isPro": entitlement.is_pro,
        "canScan": entitlement.can_scan,
        "blockReason": entitlement.block_reason,
        "expiresAt": entitlement.pro_expires_at,
        "willRenew": entitlement.pro_will_renew,
    }


@router.get("/entitlement")
async def entitlement(request: Request, user: Any = Depends(require_user)):
    result = await run_in_threadpool(
        request.app.state.quota.entitlement, str(user.id), sync=True
    )
    return _entitlement_payload(result)


@router.post("/revenuecat/webhook", status_code=204)
async def revenuecat_webhook(
    request: Request,
    authorization: str | None = Header(default=None),
):
    expected = request.app.state.settings.revenuecat_webhook_auth_token
    if not expected or not authorization or not secrets.compare_digest(
        authorization, f"Bearer {expected}"
    ):
        REVENUECAT_WEBHOOK_EVENTS_TOTAL.labels(
            type="none", outcome="unauthorized"
        ).inc()
        raise UnauthorizedError("Invalid RevenueCat webhook authorization")

    try:
        payload = await request.json()
    except ValueError:
        REVENUECAT_WEBHOOK_EVENTS_TOTAL.labels(type="none", outcome="invalid").inc()
        raise

    active_events = {"INITIAL_PURCHASE", "RENEWAL", "UNCANCELLATION", "PRODUCT_CHANGE"}
    inactive_events = {"EXPIRATION", "SUBSCRIPTION_PAUSED"}
    known_events = active_events | inactive_events | {"CANCELLATION"}

    event = payload.get("event") or {}
    event_type = event.get("type")
    metric_type = event_type if event_type in known_events else "other"
    user_id = event.get("app_user_id") or event.get("original_app_user_id")
    if not user_id:
        REVENUECAT_WEBHOOK_EVENTS_TOTAL.labels(
            type=metric_type, outcome="ignored"
        ).inc()
        return

    expiration_ms = event.get("expiration_at_ms")
    expires_at = (
        datetime.fromtimestamp(expiration_ms / 1000, tz=UTC).isoformat()
        if isinstance(expiration_ms, (int, float))
        else None
    )

    if event_type in active_events:
        patch = {
            "is_pro": True,
            "pro_will_renew": True,
            "pro_expires_at": expires_at,
            "pro_source": "revenuecat",
        }
    elif event_type == "CANCELLATION":
        patch = {
            "is_pro": True,
            "pro_will_renew": False,
            "pro_expires_at": expires_at,
            "pro_source": "revenuecat",
        }
    elif event_type in inactive_events:
        patch = {
            "is_pro": False,
            "pro_will_renew": False,
            "pro_expires_at": expires_at,
            "pro_source": "revenuecat",
        }
    else:
        REVENUECAT_WEBHOOK_EVENTS_TOTAL.labels(
            type="other", outcome="ignored"
        ).inc()
        return

    patch["pro_synced_at"] = datetime.now(UTC).isoformat()

    try:
        with track_supabase("profiles.webhook_update") as operation:
            response = request.app.state.supabase.table("profiles").update(patch).eq(
                "user_id", user_id
            ).execute()
            if not getattr(response, "data", None):
                operation.outcome = "no_profile"
    except Exception:
        REVENUECAT_WEBHOOK_EVENTS_TOTAL.labels(
            type=metric_type, outcome="error"
        ).inc()
        raise

    outcome = "applied" if getattr(response, "data", None) else "no_profile"
    REVENUECAT_WEBHOOK_EVENTS_TOTAL.labels(type=metric_type, outcome=outcome).inc()

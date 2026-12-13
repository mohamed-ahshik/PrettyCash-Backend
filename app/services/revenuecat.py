"""RevenueCat entitlement reads used by the quota sync.

Play-only: the client sends `X-Platform: android` and accepts only a public
Google Play SDK key (`goog_...`). It never uses the secret key.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx

from app.core.metrics import (
    REVENUECAT_REQUEST_DURATION_SECONDS,
    REVENUECAT_REQUESTS_TOTAL,
)

logger = logging.getLogger(__name__)

API_HOST = "https://api.revenuecat.com"
ENTITLEMENT_ID = "prettycash_pro"
ATTEMPTS = 2
BACKOFF_SECONDS = 0.25


def _parse_date(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def _is_active(entitlement: dict) -> bool:
    explicit = entitlement.get("is_active")
    if isinstance(explicit, bool):
        return explicit

    expires = _parse_date(entitlement.get("expires_date"))
    grace = _parse_date(entitlement.get("grace_period_expires_date"))
    if expires is None and grace is None:
        # A lifetime entitlement has a product but no expiry.
        return bool(entitlement.get("product_identifier"))

    now = datetime.now(UTC)
    return any(value is not None and value > now for value in (expires, grace))


def _will_renew(entitlement: dict, subscriber: dict) -> bool:
    explicit = entitlement.get("will_renew")
    if isinstance(explicit, bool):
        return explicit

    product_id = entitlement.get("product_identifier")
    subscriptions = subscriber.get("subscriptions")
    if not product_id or not isinstance(subscriptions, dict):
        return False
    subscription = subscriptions.get(product_id)
    if not isinstance(subscription, dict):
        return False
    if subscription.get("unsubscribe_detected_at"):
        return False
    if subscription.get("billing_issues_detected_at"):
        return False
    return subscription.get("expires_date") is not None


@dataclass(frozen=True)
class RevenueCatEntitlement:
    is_active: bool
    expires_at: str | None
    will_renew: bool


class RevenueCatClient:
    def __init__(self, api_key: str, timeout_seconds: float = 3.0) -> None:
        self._api_key = api_key.strip()
        self._attempt_timeout = max(0.1, timeout_seconds / ATTEMPTS)

    @property
    def enabled(self) -> bool:
        return self._api_key.startswith("goog_")

    def fetch_entitlement(self, app_user_id: str) -> RevenueCatEntitlement | None:
        """Read one subscriber.

        Returns None when the data cannot be trusted (timeout, transport error,
        5xx, invalid JSON, or a non-404 4xx). The caller keeps the stored row.
        A 404 or an empty entitlement means "not Pro".
        """
        if not self.enabled:
            return None

        url = f"{API_HOST}/v1/subscribers/{app_user_id}"
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "X-Platform": "android",
        }

        def _observe(outcome: str, started: float) -> None:
            """Record one HTTP attempt. Metric failures never affect the call."""
            try:
                REVENUECAT_REQUESTS_TOTAL.labels(outcome=outcome).inc()
                REVENUECAT_REQUEST_DURATION_SECONDS.labels(outcome=outcome).observe(
                    time.perf_counter() - started
                )
            except Exception:
                logger.warning(
                    "Failed to record RevenueCat metrics; continuing", exc_info=True
                )

        with httpx.Client(timeout=self._attempt_timeout) as client:
            for attempt in range(ATTEMPTS):
                started = time.perf_counter()
                try:
                    response = client.get(url, headers=headers)
                except httpx.HTTPError as exc:
                    logger.warning("RevenueCat request failed: %s", type(exc).__name__)
                    _observe("transport_error", started)
                    if attempt + 1 < ATTEMPTS:
                        time.sleep(BACKOFF_SECONDS)
                        continue
                    return None

                if response.status_code == 404:
                    _observe("not_found", started)
                    return RevenueCatEntitlement(False, None, False)

                if 500 <= response.status_code < 600:
                    logger.warning("RevenueCat returned %s", response.status_code)
                    _observe("http_5xx", started)
                    if attempt + 1 < ATTEMPTS:
                        time.sleep(BACKOFF_SECONDS)
                        continue
                    return None

                if response.status_code >= 400:
                    logger.warning("RevenueCat returned %s", response.status_code)
                    _observe("http_4xx", started)
                    return None

                try:
                    payload = response.json()
                except ValueError:
                    _observe("invalid_response", started)
                    return None

                if not isinstance(payload, dict):
                    _observe("invalid_response", started)
                    return None
                subscriber = payload.get("subscriber")
                if subscriber is None:
                    _observe("success", started)
                    return RevenueCatEntitlement(False, None, False)
                if not isinstance(subscriber, dict):
                    _observe("invalid_response", started)
                    return None
                entitlements = subscriber.get("entitlements")
                if entitlements is None:
                    _observe("success", started)
                    return RevenueCatEntitlement(False, None, False)
                if not isinstance(entitlements, dict):
                    _observe("invalid_response", started)
                    return None
                entitlement = entitlements.get(ENTITLEMENT_ID)
                if entitlement is None:
                    _observe("success", started)
                    return RevenueCatEntitlement(False, None, False)
                if not isinstance(entitlement, dict):
                    _observe("invalid_response", started)
                    return None

                _observe("success", started)
                expires_at = entitlement.get("expires_date")
                if not isinstance(expires_at, str):
                    grace = entitlement.get("grace_period_expires_date")
                    expires_at = grace if isinstance(grace, str) else None

                active = _is_active(entitlement)
                return RevenueCatEntitlement(
                    is_active=active,
                    expires_at=expires_at,
                    will_renew=active and _will_renew(entitlement, subscriber),
                )

        return None

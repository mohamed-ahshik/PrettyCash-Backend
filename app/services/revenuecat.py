"""RevenueCat entitlement reads used by the quota sync.

Play-only: the client sends `X-Platform: android` and accepts only a public
Google Play SDK key (`goog_...`). It never uses the secret key.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

import httpx

logger = logging.getLogger(__name__)

API_HOST = "https://api.revenuecat.com"
ENTITLEMENT_ID = "prettycash_pro"
ATTEMPTS = 2
BACKOFF_SECONDS = 0.25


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

        with httpx.Client(timeout=self._attempt_timeout) as client:
            for attempt in range(ATTEMPTS):
                try:
                    response = client.get(url, headers=headers)
                except (httpx.TimeoutException, httpx.TransportError) as exc:
                    logger.warning("RevenueCat request failed: %s", type(exc).__name__)
                    if attempt + 1 < ATTEMPTS:
                        time.sleep(BACKOFF_SECONDS)
                        continue
                    return None

                if response.status_code == 404:
                    return RevenueCatEntitlement(False, None, False)

                if 500 <= response.status_code < 600:
                    logger.warning("RevenueCat returned %s", response.status_code)
                    if attempt + 1 < ATTEMPTS:
                        time.sleep(BACKOFF_SECONDS)
                        continue
                    return None

                if response.status_code >= 400:
                    logger.warning("RevenueCat returned %s", response.status_code)
                    return None

                try:
                    payload = response.json()
                except ValueError:
                    return None

                if not isinstance(payload, dict):
                    return None
                subscriber = payload.get("subscriber")
                if not isinstance(subscriber, dict):
                    return None
                entitlements = subscriber.get("entitlements")
                if not isinstance(entitlements, dict):
                    return None
                entitlement = entitlements.get(ENTITLEMENT_ID)
                if not isinstance(entitlement, dict):
                    return RevenueCatEntitlement(False, None, False)

                return RevenueCatEntitlement(
                    is_active=bool(entitlement.get("is_active")),
                    expires_at=entitlement.get("expires_date"),
                    will_renew=bool(entitlement.get("will_renew")),
                )

        return None

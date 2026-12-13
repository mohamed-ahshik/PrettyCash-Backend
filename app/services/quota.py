import logging
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta

from app.core.errors import SubscriptionRequiredError
from app.core.metrics import track_supabase
from app.services.revenuecat import RevenueCatClient
from supabase import Client

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class Entitlement:
    is_pro: bool
    can_scan: bool
    block_reason: str | None
    pro_expires_at: str | None = None
    pro_will_renew: bool = False


def _profile(client: Client, user_id: str) -> dict | None:
    with track_supabase("profiles.select"):
        result = (
            client.table("profiles")
            .select("is_pro,pro_expires_at,pro_will_renew,pro_synced_at")
            .eq("user_id", user_id)
            .limit(1)
            .execute()
        )
    return result.data[0] if result.data else None


def evaluate_entitlement(profile: dict | None) -> Entitlement:
    if profile and bool(profile.get("is_pro")):
        return Entitlement(True, True, None)
    return Entitlement(False, False, "subscription_required")


def _parse_timestamp(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def _should_sync(profile: dict, ttl_seconds: int, now: datetime) -> bool:
    synced_at = _parse_timestamp(profile.get("pro_synced_at"))
    if synced_at is None:
        return True
    delta = (now - synced_at).total_seconds()
    # A future timestamp is a clock/host anomaly, not a fresh sync.
    return delta < 0 or delta >= ttl_seconds


class QuotaService:
    def __init__(
        self,
        client: Client,
        revenuecat: RevenueCatClient | None = None,
        ttl_seconds: int = 300,
    ) -> None:
        self._client = client
        self._revenuecat = revenuecat
        self._ttl_seconds = ttl_seconds
        self._retry_after: datetime | None = None

    def _sync(self, user_id: str, profile: dict) -> dict | None:
        if self._revenuecat is None or not self._revenuecat.enabled:
            return None

        now = datetime.now(UTC)
        if self._retry_after is not None and now < self._retry_after:
            return None
        if not _should_sync(profile, self._ttl_seconds, now):
            return None

        result = self._revenuecat.fetch_entitlement(user_id)
        if result is None:
            # Do not retry RevenueCat on every request during an outage.
            self._retry_after = now + timedelta(seconds=self._ttl_seconds)
            return None
        self._retry_after = None

        patch = {
            "is_pro": result.is_active,
            "pro_expires_at": result.expires_at,
            "pro_will_renew": result.will_renew,
            "pro_source": "revenuecat",
            "pro_synced_at": now.isoformat(),
        }
        query = self._client.table("profiles").update(patch).eq("user_id", user_id)
        synced_at = profile.get("pro_synced_at")
        if synced_at is None:
            query = query.is_("pro_synced_at", "null")
        else:
            query = query.eq("pro_synced_at", synced_at)
        try:
            with track_supabase("profiles.sync_update"):
                response = query.execute()
        except Exception:
            logger.exception("Failed to persist RevenueCat entitlement")
            return None

        if not getattr(response, "data", None):
            # A webhook wrote a newer row while RevenueCat was in flight.
            return _profile(self._client, user_id) or {}
        return {**profile, **patch}

    def entitlement(self, user_id: str, sync: bool = False) -> Entitlement:
        profile = _profile(self._client, user_id)
        if sync and profile:
            merged = self._sync(user_id, profile)
            if merged is not None:
                profile = merged

        entitlement = evaluate_entitlement(profile)
        if profile:
            entitlement = replace(
                entitlement,
                pro_expires_at=profile.get("pro_expires_at"),
                pro_will_renew=bool(profile.get("pro_will_renew")),
            )
        return entitlement

    def consume_scan(self, user_id: str) -> Entitlement:
        entitlement = self.entitlement(user_id, sync=False)
        if entitlement.is_pro:
            return entitlement
        raise SubscriptionRequiredError()

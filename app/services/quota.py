from dataclasses import dataclass, replace

from app.core.errors import SubscriptionRequiredError
from supabase import Client


@dataclass(frozen=True)
class Entitlement:
    is_pro: bool
    can_scan: bool
    block_reason: str | None
    pro_expires_at: str | None = None
    pro_will_renew: bool = False


def _profile(client: Client, user_id: str) -> dict | None:
    result = (
        client.table("profiles")
        .select("is_pro,pro_expires_at,pro_will_renew")
        .eq("user_id", user_id)
        .limit(1)
        .execute()
    )
    return result.data[0] if result.data else None


def evaluate_entitlement(profile: dict | None) -> Entitlement:
    if profile and bool(profile.get("is_pro")):
        return Entitlement(True, True, None)
    return Entitlement(False, False, "subscription_required")


class QuotaService:
    def __init__(self, client: Client) -> None:
        self._client = client

    def entitlement(self, user_id: str) -> Entitlement:
        profile = _profile(self._client, user_id)
        entitlement = evaluate_entitlement(profile)
        if profile:
            entitlement = replace(
                entitlement,
                pro_expires_at=profile.get("pro_expires_at"),
                pro_will_renew=bool(profile.get("pro_will_renew")),
            )
        return entitlement

    def consume_scan(self, user_id: str) -> Entitlement:
        entitlement = self.entitlement(user_id)
        if entitlement.is_pro:
            return entitlement
        raise SubscriptionRequiredError()

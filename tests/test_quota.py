from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.core.errors import SubscriptionRequiredError
from app.services.quota import Entitlement, QuotaService, evaluate_entitlement
from app.services.revenuecat import RevenueCatEntitlement


class FakeQuery:
    def __init__(self, client):
        self.client = client
        self.mode = "select"

    def select(self, columns):
        self.client.selected = columns
        self.mode = "select"
        return self

    def update(self, patch):
        self.client.updated = patch
        self.mode = "update"
        return self

    def eq(self, key, value):
        self.client.eq_value = (key, value)
        return self

    def is_(self, key, value):
        self.client.is_value = (key, value)
        return self

    def limit(self, count):
        return self

    def execute(self):
        if self.mode == "update":
            data = self.client.update_data
            return SimpleNamespace(
                data=[self.client.updated] if data is None else data
            )
        return SimpleNamespace(data=self.client.data)


class FakeSupabase:
    def __init__(self, data):
        self.data = data
        self.tables = []
        self.updated = None
        self.eq_value = None
        self.is_value = None
        self.selected = None
        self.update_data = None

    def table(self, name):
        assert name == "profiles"
        self.tables.append(name)
        return FakeQuery(self)


class FakeRevenueCat:
    enabled = True

    def __init__(self, result):
        self.result = result
        self.calls = []

    def fetch_entitlement(self, user_id):
        self.calls.append(user_id)
        return self.result


def profile(*, is_pro=False):
    return {"is_pro": is_pro}


def test_pro_is_unlimited():
    assert evaluate_entitlement(profile(is_pro=True)) == Entitlement(
        is_pro=True, can_scan=True, block_reason=None
    )


def test_free_profile_is_blocked():
    result = evaluate_entitlement(profile(is_pro=False))
    assert result.can_scan is False
    assert result.block_reason == "subscription_required"


def test_missing_profile_is_blocked():
    result = evaluate_entitlement(None)
    assert result.can_scan is False
    assert result.block_reason == "subscription_required"


def test_entitlement_includes_profile_expiry():
    client = FakeSupabase(
        [
            {
                "is_pro": True,
                "pro_expires_at": "2027-01-10T00:00:00+00:00",
                "pro_will_renew": True,
            }
        ]
    )

    result = QuotaService(client).entitlement("test-user")

    assert result.pro_expires_at == "2027-01-10T00:00:00+00:00"
    assert result.pro_will_renew is True


def test_consume_scan_for_pro_returns_entitlement_without_scan_usage():
    client = FakeSupabase([{"is_pro": True}])
    result = QuotaService(client).consume_scan("test-user")
    assert result == Entitlement(is_pro=True, can_scan=True, block_reason=None)
    assert client.tables == ["profiles"]


def test_consume_scan_for_free_profile_raises():
    client = FakeSupabase([{"is_pro": False}])
    with pytest.raises(SubscriptionRequiredError):
        QuotaService(client).consume_scan("test-user")
    assert client.tables == ["profiles"]


def test_consume_scan_for_missing_profile_raises():
    client = FakeSupabase([])
    with pytest.raises(SubscriptionRequiredError):
        QuotaService(client).consume_scan("test-user")
    assert client.tables == ["profiles"]


def test_stale_profile_syncs_from_revenuecat():
    client = FakeSupabase([{"is_pro": False, "pro_synced_at": None}])
    revenuecat = FakeRevenueCat(
        RevenueCatEntitlement(True, "2027-01-10T00:00:00+00:00", True)
    )

    result = QuotaService(client, revenuecat, ttl_seconds=300).entitlement(
        "test-user", sync=True
    )

    assert revenuecat.calls == ["test-user"]
    assert result.is_pro is True
    assert client.updated["is_pro"] is True
    assert client.updated["pro_expires_at"] == "2027-01-10T00:00:00+00:00"
    assert client.updated["pro_will_renew"] is True
    assert client.updated["pro_source"] == "revenuecat"
    assert client.updated["pro_synced_at"] is not None
    assert client.eq_value == ("user_id", "test-user")
    assert client.is_value == ("pro_synced_at", "null")


def test_fresh_profile_skips_revenuecat():
    client = FakeSupabase(
        [{"is_pro": True, "pro_synced_at": datetime.now(UTC).isoformat()}]
    )
    revenuecat = FakeRevenueCat(None)

    QuotaService(client, revenuecat, ttl_seconds=300).entitlement(
        "test-user", sync=True
    )

    assert revenuecat.calls == []
    assert client.updated is None


def test_revenuecat_failure_keeps_stored_row():
    client = FakeSupabase([{"is_pro": True, "pro_synced_at": None}])
    revenuecat = FakeRevenueCat(None)

    result = QuotaService(client, revenuecat, ttl_seconds=300).entitlement(
        "test-user", sync=True
    )

    assert result.is_pro is True
    assert client.updated is None


def test_revenuecat_failure_backs_off_for_the_ttl():
    client = FakeSupabase([{"is_pro": True, "pro_synced_at": None}])
    revenuecat = FakeRevenueCat(None)
    service = QuotaService(client, revenuecat, ttl_seconds=300)

    service.entitlement("test-user", sync=True)
    service.entitlement("test-user", sync=True)

    assert revenuecat.calls == ["test-user"]
    assert client.updated is None


class ConflictingClient:
    def __init__(self):
        self.mode = "select"
        self.selects = 0

    def table(self, name):
        assert name == "profiles"
        return self

    def select(self, columns):
        self.mode = "select"
        return self

    def update(self, patch):
        self.mode = "update"
        return self

    def eq(self, key, value):
        return self

    def is_(self, key, value):
        return self

    def limit(self, count):
        return self

    def execute(self):
        if self.mode == "update":
            return SimpleNamespace(data=[])
        self.selects += 1
        if self.selects == 1:
            return SimpleNamespace(data=[{"is_pro": False, "pro_synced_at": None}])
        return SimpleNamespace(
            data=[
                {
                    "is_pro": True,
                    "pro_expires_at": "2099-01-10T00:00:00+00:00",
                    "pro_will_renew": True,
                    "pro_synced_at": "2026-12-12T00:00:00+00:00",
                }
            ]
        )


def test_webhook_write_wins_over_an_inflight_sync():
    client = ConflictingClient()
    revenuecat = FakeRevenueCat(RevenueCatEntitlement(False, None, False))

    result = QuotaService(client, revenuecat, ttl_seconds=300).entitlement(
        "test-user", sync=True
    )

    assert result.is_pro is True
    assert result.pro_will_renew is True
    assert result.pro_expires_at == "2099-01-10T00:00:00+00:00"


def test_missing_entitlement_clears_pro():
    client = FakeSupabase([{"is_pro": True, "pro_synced_at": None}])
    revenuecat = FakeRevenueCat(RevenueCatEntitlement(False, None, False))

    result = QuotaService(client, revenuecat, ttl_seconds=300).entitlement(
        "test-user", sync=True
    )

    assert result.is_pro is False
    assert client.updated["is_pro"] is False
    assert client.updated["pro_expires_at"] is None
    assert client.updated["pro_will_renew"] is False


def test_disabled_revenuecat_skips_sync():
    client = FakeSupabase([{"is_pro": True, "pro_synced_at": None}])

    QuotaService(client, None, ttl_seconds=300).entitlement("test-user", sync=True)

    assert client.updated is None


def test_consume_scan_does_not_sync():
    client = FakeSupabase([{"is_pro": True, "pro_synced_at": None}])
    revenuecat = FakeRevenueCat(None)

    QuotaService(client, revenuecat, ttl_seconds=300).consume_scan("test-user")

    assert revenuecat.calls == []


def test_missing_profile_does_not_sync():
    client = FakeSupabase([])
    revenuecat = FakeRevenueCat(None)

    QuotaService(client, revenuecat, ttl_seconds=300).entitlement(
        "test-user", sync=True
    )

    assert revenuecat.calls == []
    assert client.updated is None


def test_profile_select_records_supabase_operation(metric_value):
    labels = {"operation": "profiles.select", "outcome": "success"}
    before = metric_value("prettycash_supabase_operations_total", labels) or 0

    QuotaService(FakeSupabase([{"is_pro": True}])).entitlement("test-user")

    assert metric_value("prettycash_supabase_operations_total", labels) == before + 1


def test_sync_update_records_supabase_operation(metric_value):
    labels = {"operation": "profiles.sync_update", "outcome": "success"}
    before = metric_value("prettycash_supabase_operations_total", labels) or 0
    client = FakeSupabase([{"is_pro": False, "pro_synced_at": None}])
    revenuecat = FakeRevenueCat(
        RevenueCatEntitlement(True, "2027-01-10T00:00:00+00:00", True)
    )

    QuotaService(client, revenuecat, ttl_seconds=300).entitlement(
        "test-user", sync=True
    )

    assert metric_value("prettycash_supabase_operations_total", labels) == before + 1

import httpx
import respx

from app.services.revenuecat import RevenueCatClient, RevenueCatEntitlement

URL = "https://api.revenuecat.com/v1/subscribers/user-1"


def _active_payload() -> dict:
    return {
        "subscriber": {
            "entitlements": {
                "prettycash_pro": {
                    "is_active": True,
                    "expires_date": "2027-01-10T00:00:00Z",
                    "will_renew": True,
                }
            }
        }
    }


@respx.mock
def test_reads_active_entitlement():
    respx.get(URL).mock(return_value=httpx.Response(200, json=_active_payload()))

    result = RevenueCatClient("goog_live").fetch_entitlement("user-1")

    assert result == RevenueCatEntitlement(True, "2027-01-10T00:00:00Z", True)
    request = respx.calls[0].request
    assert request.headers["Authorization"] == "Bearer goog_live"
    assert request.headers["X-Platform"] == "android"


@respx.mock
def test_missing_entitlement_is_not_pro():
    respx.get(URL).mock(return_value=httpx.Response(201, json={"subscriber": {"entitlements": {}}}))

    assert RevenueCatClient("goog_live").fetch_entitlement("user-1") == RevenueCatEntitlement(
        False, None, False
    )


@respx.mock
def test_404_is_not_pro():
    respx.get(URL).mock(return_value=httpx.Response(404))

    assert RevenueCatClient("goog_live").fetch_entitlement("user-1") == RevenueCatEntitlement(
        False, None, False
    )


@respx.mock
def test_retries_once_then_returns_none():
    respx.get(URL).mock(return_value=httpx.Response(500))

    assert RevenueCatClient("goog_live").fetch_entitlement("user-1") is None
    assert respx.calls.call_count == 2


@respx.mock
def test_retries_5xx_then_succeeds():
    respx.get(URL).mock(
        side_effect=[
            httpx.Response(500),
            httpx.Response(200, json=_active_payload()),
        ]
    )

    assert RevenueCatClient("goog_live").fetch_entitlement("user-1") is not None
    assert respx.calls.call_count == 2


@respx.mock
def test_other_4xx_returns_none_without_retry():
    respx.get(URL).mock(return_value=httpx.Response(401))

    assert RevenueCatClient("goog_live").fetch_entitlement("user-1") is None
    assert respx.calls.call_count == 1


@respx.mock
def test_invalid_json_returns_none():
    respx.get(URL).mock(return_value=httpx.Response(200, content=b"not json"))

    assert RevenueCatClient("goog_live").fetch_entitlement("user-1") is None


@respx.mock
def test_reads_the_real_v1_entitlement_shape():
    respx.get(URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "subscriber": {
                    "entitlements": {
                        "prettycash_pro": {
                            "expires_date": "2099-01-10T00:00:00Z",
                            "product_identifier": "prettycash_pro_monthly",
                        }
                    },
                    "subscriptions": {
                        "prettycash_pro_monthly": {
                            "expires_date": "2099-01-10T00:00:00Z",
                            "unsubscribe_detected_at": None,
                            "billing_issues_detected_at": None,
                        }
                    },
                }
            },
        )
    )

    assert RevenueCatClient("goog_live").fetch_entitlement("user-1") == RevenueCatEntitlement(
        True, "2099-01-10T00:00:00Z", True
    )


@respx.mock
def test_expired_entitlement_is_not_pro():
    respx.get(URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "subscriber": {
                    "entitlements": {
                        "prettycash_pro": {
                            "expires_date": "2000-01-10T00:00:00Z",
                            "product_identifier": "prettycash_pro_monthly",
                        }
                    },
                    "subscriptions": {
                        "prettycash_pro_monthly": {
                            "expires_date": "2000-01-10T00:00:00Z",
                            "unsubscribe_detected_at": "2000-01-09T00:00:00Z",
                        }
                    },
                }
            },
        )
    )

    result = RevenueCatClient("goog_live").fetch_entitlement("user-1")

    assert result is not None
    assert result.is_active is False
    assert result.will_renew is False


@respx.mock
def test_grace_period_keeps_pro_active():
    respx.get(URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "subscriber": {
                    "entitlements": {
                        "prettycash_pro": {
                            "expires_date": "2000-01-10T00:00:00Z",
                            "grace_period_expires_date": "2099-01-10T00:00:00Z",
                            "product_identifier": "prettycash_pro_monthly",
                        }
                    },
                    "subscriptions": {
                        "prettycash_pro_monthly": {
                            "expires_date": "2000-01-10T00:00:00Z",
                            "billing_issues_detected_at": "2000-01-09T00:00:00Z",
                        }
                    },
                }
            },
        )
    )

    result = RevenueCatClient("goog_live").fetch_entitlement("user-1")

    assert result is not None
    assert result.is_active is True
    assert result.will_renew is False


@respx.mock
def test_unsubscribe_clears_will_renew():
    respx.get(URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "subscriber": {
                    "entitlements": {
                        "prettycash_pro": {
                            "expires_date": "2099-01-10T00:00:00Z",
                            "product_identifier": "prettycash_pro_monthly",
                        }
                    },
                    "subscriptions": {
                        "prettycash_pro_monthly": {
                            "expires_date": "2099-01-10T00:00:00Z",
                            "unsubscribe_detected_at": "2026-12-11T00:00:00Z",
                        }
                    },
                }
            },
        )
    )

    result = RevenueCatClient("goog_live").fetch_entitlement("user-1")

    assert result is not None
    assert result.is_active is True
    assert result.will_renew is False


@respx.mock
def test_missing_subscriber_clears_pro():
    respx.get(URL).mock(return_value=httpx.Response(200, json={}))

    assert RevenueCatClient("goog_live").fetch_entitlement("user-1") == RevenueCatEntitlement(
        False, None, False
    )


@respx.mock
def test_nested_non_object_payload_returns_none():
    respx.get(URL).mock(return_value=httpx.Response(200, json={"subscriber": []}))

    assert RevenueCatClient("goog_live").fetch_entitlement("user-1") is None


@respx.mock
def test_non_object_json_returns_none():
    respx.get(URL).mock(return_value=httpx.Response(200, json=[]))

    assert RevenueCatClient("goog_live").fetch_entitlement("user-1") is None


@respx.mock
def test_timeout_returns_none():
    respx.get(URL).mock(side_effect=httpx.TimeoutException("timeout"))

    assert RevenueCatClient("goog_live").fetch_entitlement("user-1") is None
    assert respx.calls.call_count == 2


def test_non_google_key_disables_client():
    client = RevenueCatClient("test_store")

    assert client.enabled is False
    assert client.fetch_entitlement("user-1") is None

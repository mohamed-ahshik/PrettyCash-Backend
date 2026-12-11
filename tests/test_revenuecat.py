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

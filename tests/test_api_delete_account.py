import html
import json
import re


async def test_delete_account_page_is_public_html(client):
    response = await client.get("/delete-account")
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/html; charset=utf-8"
    assert "Delete your PrettyCash account" in response.text
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["x-content-type-options"] == "nosniff"


async def test_delete_account_page_injects_public_config_only(client):
    response = await client.get("/delete-account")
    assert "supabaseUrl" in response.text
    assert "test-anon-key" in response.text
    assert "deletionEnabled" in response.text
    assert "test-service-role-key" not in response.text


async def test_delete_account_trailing_slash_redirects(client):
    response = await client.get("/delete-account/")
    assert response.status_code == 307
    assert response.headers["location"].endswith("/delete-account")


async def test_delete_account_page_not_in_openapi(client):
    response = await client.get("/openapi.json")
    assert "/delete-account" not in response.json()["paths"]


async def test_delete_account_page_uses_local_brand_assets(client):
    response = await client.get("/delete-account")
    assert "assets/profile.png" in response.text
    assert "assets/Poppins-Regular.ttf" in response.text
    assert "assets/supabase-js.min.js" in response.text
    assert "assets/delete-account.css" in response.text


async def test_delete_account_asset_is_public(client):
    response = await client.get("/delete-account/assets/favicon.png")
    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"


async def test_delete_account_script_pins_security_contract(client):
    response = await client.get("/delete-account/assets/delete-account.js")
    assert response.status_code == 200
    text = response.text
    assert "flowType: 'pkce'" in text
    assert "shouldCreateUser: false" in text
    assert "getAuthenticatorAssuranceLevel" in text
    assert "delete-now" in text
    assert "deletionEnabled" in text


async def test_delete_account_page_sets_security_headers(client):
    response = await client.get("/delete-account")
    csp = response.headers["content-security-policy"]
    assert "default-src 'self'" in csp
    assert "script-src 'self'" in csp
    assert "connect-src 'self' https://example.supabase.co" in csp
    assert "frame-ancestors 'none'" in csp
    assert "base-uri 'none'" in csp


async def test_delete_account_flag_is_disabled_by_default(client):
    response = await client.get("/delete-account")
    match = re.search(r'data-config="([^"]+)"', response.text)
    assert match is not None
    config = json.loads(html.unescape(match.group(1)))
    assert config["deletionEnabled"] is False


async def test_delete_account_template_is_not_exposed_as_asset(client):
    response = await client.get("/delete-account/assets/delete-account.html")
    assert response.status_code == 404


async def test_delete_account_confirm_view_includes_retention_and_subscription(client):
    response = await client.get("/delete-account")
    assert 'id="confirm-retention"' in response.text
    assert 'id="confirm-subscription"' in response.text
    assert "backup copies" in response.text
    assert "Play subscription" in response.text


async def test_delete_account_success_copy_does_not_overstate_retention(client):
    response = await client.get("/delete-account")
    assert "Some records may be retained" in response.text
    assert "Your account and your data have been deleted" not in response.text


async def test_delete_account_script_uses_server_verified_user(client):
    response = await client.get("/delete-account/assets/delete-account.js")
    assert response.status_code == 200
    assert "auth.getUser()" in response.text

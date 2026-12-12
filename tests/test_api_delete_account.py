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

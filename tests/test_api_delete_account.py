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

async def test_privacy_page_is_public_html(client):
    response = await client.get("/privacy")
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/html; charset=utf-8"
    assert "privacy policy" in response.text.lower()
    assert response.headers["cache-control"] == "public, max-age=300"


async def test_privacy_trailing_slash_redirects_to_canonical(client):
    response = await client.get("/privacy/")
    assert response.status_code == 307
    assert response.headers["location"].endswith("/privacy")


async def test_privacy_page_not_in_openapi(client):
    response = await client.get("/openapi.json")
    paths = response.json()["paths"]
    assert "/privacy" not in paths
    assert "/" not in paths


async def test_root_shows_prettycash_text(client):
    response = await client.get("/")
    assert response.status_code == 200
    assert response.headers["content-type"] == "text/plain; charset=utf-8"
    assert response.text == "PrettyCash"


async def test_privacy_page_links_to_account_deletion(client):
    response = await client.get("/privacy")
    assert "https://prettycash.app/delete-account" in response.text
    assert "deactivate or delete" not in response.text.lower()


async def test_privacy_page_has_current_revision_date(client):
    response = await client.get("/privacy")
    assert "Last updated December 12, 2026" in response.text
    assert "Last updated November 15, 2026" not in response.text

import html
import json
from pathlib import Path
from urllib.parse import urlparse

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse

router = APIRouter()

PRIVACY_PAGE = Path(__file__).resolve().parents[1] / "static" / "privacy.html"
DELETE_ACCOUNT_PAGE = (
    Path(__file__).resolve().parents[1] / "static" / "delete-account.html"
)
DELETE_ACCOUNT_ASSETS = (
    Path(__file__).resolve().parents[1] / "static" / "delete-account" / "assets"
)


@router.get("/", include_in_schema=False)
async def root() -> PlainTextResponse:
    return PlainTextResponse("PrettyCash")


@router.get("/privacy", include_in_schema=False)
async def privacy_policy() -> FileResponse:
    return FileResponse(
        PRIVACY_PAGE,
        media_type="text/html",
        headers={"Cache-Control": "public, max-age=300"},
    )


@router.get("/delete-account", include_in_schema=False)
async def delete_account(request: Request) -> HTMLResponse:
    settings = request.app.state.settings
    config = {
        "supabaseUrl": settings.supabase_url,
        "supabaseAnonKey": settings.supabase_anon_key,
        "deletionEnabled": settings.account_deletion_web_enabled,
    }
    page = DELETE_ACCOUNT_PAGE.read_text(encoding="utf-8").replace(
        "__PRETTYCASH_CONFIG__",
        html.escape(json.dumps(config, separators=(",", ":")), quote=True),
    )
    supabase = urlparse(settings.supabase_url)
    supabase_origin = f"{supabase.scheme}://{supabase.netloc}"
    csp = (
        "default-src 'self'; "
        "script-src 'self'; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; "
        "font-src 'self'; "
        f"connect-src 'self' {supabase_origin}; "
        "frame-ancestors 'none'; "
        "base-uri 'none'; "
        "form-action 'self'"
    )
    return HTMLResponse(
        page,
        headers={
            "Cache-Control": "no-store",
            "Content-Security-Policy": csp,
            "Referrer-Policy": "no-referrer",
            "X-Frame-Options": "DENY",
            "X-Content-Type-Options": "nosniff",
        },
    )

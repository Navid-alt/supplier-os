"""Drift guard: a desk page whose path is ALSO an API GET route must be in
app.main._SPA_PAGES_SHADOWED_BY_API, or a browser reload of that page
serves raw JSON (or a 401) instead of the app. The SPA routes come from
ui/src/App.tsx; the API routes from the FastAPI app itself. Pure, no DB."""

import pathlib
import re

from fastapi.routing import APIRoute
from starlette.routing import Match

import app.main as main_mod

ROOT = pathlib.Path(__file__).resolve().parent.parent
APP_TSX = ROOT / "ui" / "src" / "App.tsx"
SAMPLE_ID = "00000000-0000-0000-0000-000000000000"


def spa_pages() -> list[str]:
    text = APP_TSX.read_text(encoding="utf-8")
    return sorted(set(re.findall(r'path="([^"*]+)"', text)))


def api_get_routes() -> list[APIRoute]:
    return [r for r in main_mod.app.routes
            if isinstance(r, APIRoute) and "GET" in r.methods
            and r.endpoint.__name__ != "spa"]          # the SPA catch-all


def shadowing(page: str) -> list[str]:
    sample = re.sub(r":\w+", SAMPLE_ID, page)
    scope = {"type": "http", "path": sample, "method": "GET"}
    return [r.path for r in api_get_routes()
            if r.matches(scope)[0] == Match.FULL]


def test_the_scan_sees_the_desk_pages():
    pages = spa_pages()
    assert {"/", "/tenders", "/kpis", "/capture", "/nachweise",
            "/inquiries/:id", "/tenders/:id"} <= set(pages)


def test_every_page_an_api_route_shadows_is_served_as_the_app():
    shadowed = {page: shadowing(page) for page in spa_pages()}
    shadowed = {page: hits for page, hits in shadowed.items() if hits}
    # parameterised pages cannot be listed in the exact-path set: a new
    # one colliding with an API route needs its own handling
    assert all(":" not in page for page in shadowed), shadowed
    missing = set(shadowed) - main_mod._SPA_PAGES_SHADOWED_BY_API
    assert not missing, f"SPA pages shadowed by API GET routes: {shadowed}"
    # and the set holds nothing stale
    assert set(shadowed) >= main_mod._SPA_PAGES_SHADOWED_BY_API


def test_vite_dev_proxy_covers_every_api_prefix():
    """Dev server: a prefix missing from the vite proxy 404s every call of
    that API from the UI (only in dev — prod serves both from FastAPI)."""
    text = (ROOT / "ui" / "vite.config.ts").read_text(encoding="utf-8")
    block = text.split("proxy:", 1)[1].split("].map", 1)[0]
    proxied = set(re.findall(r'"(/[a-z.-]+)"', block))
    docs = {"/docs", "/redoc", "/openapi.json"}
    prefixes = {"/" + r.path.strip("/").split("/")[0]
                for r in main_mod.app.routes if isinstance(r, APIRoute)
                and r.endpoint.__name__ != "spa"} - docs - {"/"}
    assert prefixes <= proxied, sorted(prefixes - proxied)

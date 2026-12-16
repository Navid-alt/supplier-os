"""FastAPI application assembly: middleware, health probes, domain routers,
and built React SPA serving. /health, /health/ready, and /auth/* login
endpoints are the only unauthenticated routes."""

import pathlib
import re
import uuid

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.capture import CaptureError
from app.config import settings
from app.health import readiness
from app.logging_config import configure_logging, request_id_var
from app.observability import init_sentry
from app.response_schemas import HealthResponse, ReadinessResponse
from app.review import ReviewError
from app.routes import auth as auth_routes
from app.routes import clarifications as clarification_routes
from app.routes import followups as followup_routes
from app.routes import inquiries as inquiry_routes
from app.routes import kpis as kpi_routes
from app.routes import ops as ops_routes
from app.routes import review as review_routes
from app.routes import tenders as tender_routes

# Backwards-compatible re-exports for direct callers/tests
from app.routes.clarifications import approve_clarification  # noqa: F401
from app.routes.inquiries import list_inquiries  # noqa: F401
from app.routes.review import post_approve, post_outcome  # noqa: F401
from app.routes.tenders import tender_decide  # noqa: F401

# Initialize logging and Sentry before FastAPI exists so ASGI integrations
# hook in. Sentry stays dormant (never even imported) while SENTRY_DSN is empty.
configure_logging()
init_sentry("api")

app = FastAPI(title="Supplier OS", version="0.5.0")

UI_DIST = pathlib.Path(__file__).resolve().parent.parent / "ui" / "dist"


@app.exception_handler(ReviewError)
async def review_error_handler(request: Request, exc: ReviewError):
    return JSONResponse(status_code=exc.status, content={"detail": exc.message})


@app.exception_handler(CaptureError)
async def capture_error_handler(request: Request, exc: CaptureError):
    return JSONResponse(status_code=exc.status, content={"detail": exc.message})


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError):
    """Format Pydantic 422 errors into a consistent human-readable string
    matching the rest of the API (instead of raw FastAPI error lists)."""
    errors = exc.errors()
    if any(err.get("type") == "missing" and tuple(err.get("loc", ())) == ("body",)
           for err in errors):
        return JSONResponse(status_code=422, content={"detail": "Request-Body fehlt"})
    missing = sorted({
        str(err["loc"][-1])
        for err in errors
        if err.get("type") == "missing" and err.get("loc")
    })
    if missing:
        detail = f"Pflichtfeld(er) fehlen: {', '.join(missing)}"
    else:
        parts = []
        for err in errors:
            loc = ".".join(
                str(part) for part in err.get("loc", ()) if part != "body"
            )
            msg = err.get("msg", "Ungültiger Wert")
            parts.append(f"{loc}: {msg}" if loc else msg)
        detail = " · ".join(parts) or "Ungültiger Request-Body"
    return JSONResponse(status_code=422, content={"detail": detail})


# ------------------------------------------------------------------- open

@app.get("/health", response_model=HealthResponse)
def health():
    """Liveness only: the process answers. Monitors alert on /health/ready."""
    return {"status": "ok"}


@app.get("/health/ready", response_model=ReadinessResponse)
def health_ready():
    """Readiness: database, Redis and a live RQ worker (503 otherwise),
    plus failed-job counts per queue. Returns JSONResponse directly to control
    HTTP 200/503 status while documenting the schema in OpenAPI."""
    report = readiness()
    return JSONResponse(
        report, status_code=200 if report["status"] == "ready" else 503
    )


@app.middleware("http")
async def csrf_origin_check(request: Request, call_next):
    """CSRF belt-and-braces: session cookie is SameSite=lax; under HTTPS
    also reject state-changing requests with a foreign Origin header."""
    if (request.method in ("POST", "PUT", "PATCH", "DELETE")
            and settings.base_url.startswith("https")):
        origin = request.headers.get("origin")
        if origin and settings.base_url:
            expected = settings.base_url.rstrip("/")
            if origin.rstrip("/") != expected:
                return JSONResponse(
                    {"detail": "Origin nicht erlaubt"}, status_code=403
                )
    return await call_next(request)


# SPA pages whose path is ALSO an API route: a browser reload of the
# desk at /tenders hit the JSON notice list instead of the app. A page
# navigation asks for text/html; fetch() calls from the UI do not.
_SPA_PAGES_SHADOWED_BY_API = {"/tenders"}


@app.middleware("http")
async def spa_page_navigation(request: Request, call_next):
    if (request.method == "GET"
            and request.url.path.rstrip("/") in _SPA_PAGES_SHADOWED_BY_API
            and "text/html" in request.headers.get("accept", "")
            and (UI_DIST / "index.html").exists()):
        return FileResponse(UI_DIST / "index.html")
    return await call_next(request)


_SECURITY_HEADERS: tuple[tuple[str, str], ...] = (
    ("X-Content-Type-Options", "nosniff"),
    ("X-Frame-Options", "DENY"),
    ("Referrer-Policy", "strict-origin-when-cross-origin"),
    ("Permissions-Policy", "camera=(), microphone=(), geolocation=()"),
)


@app.middleware("http")
async def security_headers(request: Request, call_next):
    """Attach standard defensive HTTP headers to every response (including
    CSRF 403s, auth 401s, and SPA responses). Registered below
    spa_page_navigation and above request_id_middleware (LIFO) so
    X-Request-ID stays outermost while security headers cover all inner
    middleware and routes."""
    response = await call_next(request)
    for name, value in _SECURITY_HEADERS:
        response.headers.setdefault(name, value)
    if settings.base_url.startswith("https"):
        response.headers.setdefault(
            "Strict-Transport-Security",
            "max-age=31536000; includeSubDomains",
        )
    return response


_REQUEST_ID_RE = re.compile(r"[A-Za-z0-9._-]{1,64}")


@app.middleware("http")
async def request_id_middleware(request: Request, call_next):
    """Outermost middleware (LIFO): bind a sanitized correlation ID to the
    request contextvar for structured logs and echo it as X-Request-ID."""
    incoming = (request.headers.get("x-request-id") or "").strip()
    req_id = incoming if _REQUEST_ID_RE.fullmatch(incoming) else uuid.uuid4().hex[:12]
    token = request_id_var.set(req_id)
    try:
        response = await call_next(request)
    finally:
        request_id_var.reset(token)
    response.headers["X-Request-ID"] = req_id
    return response


# ---------------------------------------------------------------- routers

app.include_router(auth_routes.router)
app.include_router(ops_routes.router)
app.include_router(tender_routes.router)
app.include_router(inquiry_routes.router)
app.include_router(review_routes.router)
app.include_router(clarification_routes.router)
app.include_router(followup_routes.router)
app.include_router(kpi_routes.router)


# --------------------------------------------------------------- built UI

if UI_DIST.exists():
    app.mount("/assets", StaticFiles(directory=UI_DIST / "assets"),
              name="assets")

    @app.get("/{full_path:path}")
    def spa(full_path: str):
        """SPA catch-all: real files served, everything else -> index.html.
        Registered last, after all API routers. Resolves and checks
        containment under UI_DIST to block path/symlink traversal."""
        root = UI_DIST.resolve()
        try:
            candidate = (root / full_path).resolve()
            contained = candidate.is_relative_to(root)
        except (OSError, ValueError):
            contained = False
        if full_path and contained and candidate.is_file():
            return FileResponse(candidate)
        return FileResponse(root / "index.html")

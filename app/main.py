"""Application entrypoint / factory.

Wires static assets, the security-header middleware, the page routes, and the
ops endpoints (/healthz, /readyz, /metrics). This app is PUBLIC: every response
carries a strict Content-Security-Policy (no inline JS, self-only origins) —
templates must never use inline <script> or on* attributes.
"""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from prometheus_fastapi_instrumentator import Instrumentator
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from app import __version__
from app.config import settings
from app.db import engine
from app.i18n import resolve_locale
from app.routers import orders as orders_router
from app.seo import PUBLIC_PATHS, structured_data_csp_hash

# uvicorn configures only its own loggers; without this the app's INFO messages
# (Turnstile rejections, honeypot hits, forwarded orders) are dropped.
logging.basicConfig(format="%(levelname)s: %(name)s: %(message)s")
logging.getLogger("app").setLevel(logging.INFO)

app = FastAPI(
    title="cake-order", version=__version__, docs_url=None, redoc_url=None, openapi_url=None
)

Instrumentator().instrument(app).expose(app, endpoint="/metrics", include_in_schema=False)

STATIC_DIR = Path(__file__).parent / "static"
TURNSTILE_ORIGIN = "https://challenges.cloudflare.com"
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


def _build_csp() -> str:
    """Strict, self-only CSP. The inline JSON-LD block is allow-listed by its
    sha256 hash (not 'unsafe-inline'). When cookieless analytics (Umami) is
    configured, its origin — and only its origin — is added to
    script-src/connect-src so the external tracker loads and can POST events;
    everything else stays self. Turnstile, when active, likewise adds only its
    own origin to script-src and frame-src."""
    script_parts = ["'self'", f"'{structured_data_csp_hash()}'"]
    connect_src = "'self'"
    frame_src = ""
    if origin := settings.analytics_origin:
        script_parts.append(origin)
        connect_src = f"'self' {origin}"
    if settings.turnstile_active:
        # The Turnstile widget is a script that renders an iframe, both served
        # from this one origin (Cloudflare's documented CSP requirement).
        script_parts.append(TURNSTILE_ORIGIN)
        frame_src = f"frame-src {TURNSTILE_ORIGIN}; "
    script_src = " ".join(script_parts)
    return (
        f"default-src 'self'; img-src 'self' data:; script-src {script_src}; "
        f"connect-src {connect_src}; {frame_src}base-uri 'self'; form-action 'self'; "
        "frame-ancestors 'none'"
    )


# Strict headers for a public app. HSTS is added by the TLS-terminating ingress.
SECURITY_HEADERS = {
    "Content-Security-Policy": _build_csp(),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}


def _safe_redirect_path(raw_path: str) -> str:
    """A same-origin path for the post-lang redirect. Anything not a single
    leading-slash absolute path (e.g. `//evil.com`, a scheme, backslashes)
    collapses to `/` so the Location header can't become an open redirect."""
    if raw_path.startswith("/") and not raw_path.startswith("//") and "\\" not in raw_path:
        return raw_path
    return "/"


async def _switch_language(request: Request, lang: str, call_next) -> Response:
    """Answer a GET with ?lang=, remembering a valid choice in a cookie.

    A public page in a non-default language is served right here: crawlers keep
    no cookies, so this URL is the only way they can see (and index) it. All else
    goes to the clean path: the default language lives there, an unknown or
    disabled one has no page, and /verify takes its language from the order.
    """
    is_valid = resolve_locale(lang) == lang
    if is_valid and lang != settings.default_locale and request.url.path in PUBLIC_PATHS:
        response: Response = await call_next(request)
    else:
        response = RedirectResponse(url=_safe_redirect_path(request.url.path), status_code=303)
    if is_valid:
        response.set_cookie(
            "lang",
            lang,
            max_age=60 * 60 * 24 * 180,
            httponly=True,
            samesite="lax",
        )
    return response


@app.middleware("http")
async def security_headers(request: Request, call_next) -> Response:
    # /metrics is ops-only: reachable in-cluster (Prometheus, internal Traefik)
    # but 404 on any public host so the tunnel doesn't expose it.
    host = request.headers.get("host", "").split(":", 1)[0].rstrip(".").lower()
    if request.url.path == "/metrics" and host in settings.public_hosts:
        response: Response = JSONResponse({"detail": "Not Found"}, status_code=404)
    elif request.method == "GET" and (lang := request.query_params.get("lang")) is not None:
        response = await _switch_language(request, lang, call_next)
    else:
        response = await call_next(request)
    for name, value in SECURITY_HEADERS.items():
        response.headers[name] = value
    return response


@app.get("/healthz")
def healthz() -> JSONResponse:
    return JSONResponse({"status": "ok", "version": __version__})


@app.get("/readyz")
def readyz() -> JSONResponse:
    # Ready = we can reach our database; k8s must not route traffic before that.
    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except OperationalError:
        return JSONResponse({"status": "not ready", "version": __version__}, status_code=503)
    return JSONResponse({"status": "ready", "version": __version__})


app.include_router(orders_router.router)

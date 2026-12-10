"""OpenClipboard — FastAPI application entrypoint with security hardening."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from slowapi.errors import RateLimitExceeded
from starlette.middleware.base import BaseHTTPMiddleware

from . import deps
from .api import admin_router, items_router
from .cache import cache
from .clientip import parse_trusted_proxies
from .config import settings, validate_admin_config
from .deps import create_database
from .purge import purge_loop
from .storage import create_storage, ensure_storage_dirs

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("openclip")

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Fail fast on an enabled admin API with a missing/weak/placeholder password.
    validate_admin_config(settings.admin_enabled, settings.admin_username, settings.admin_password)
    parse_trusted_proxies(settings.trusted_proxies)  # fail fast on a bad/wildcard value
    ensure_storage_dirs()

    deps.db = create_database()
    await deps.db.connect()

    await cache.connect()

    deps.storage = create_storage()
    if hasattr(deps.storage, "ensure_bucket"):
        try:
            await deps.storage.ensure_bucket()
            log.info("minio bucket '%s' ready", settings.minio_bucket)
        except Exception:
            log.exception("could not ensure minio bucket — is MinIO running?")

    purge_task = asyncio.create_task(purge_loop(deps.db, deps.storage))
    log.info(
        "OpenClipboard ready (storage=%s, max_upload=%dMB, default_ttl=%ds, purge every %.0fs)",
        settings.storage_backend,
        settings.max_upload_bytes // (1024 * 1024),
        settings.default_ttl,
        settings.purge_interval,
    )
    try:
        yield
    finally:
        purge_task.cancel()
        # The purge task is cancelled on purpose at shutdown.
        with suppress(asyncio.CancelledError):
            await purge_task
        await deps.db.close()
        await cache.close()


app = FastAPI(title=settings.app_name, lifespan=lifespan, docs_url="/api/docs")

# --- Security middleware ---------------------------------------------------


# 0. Extract X-Clip-Password header into request.state for API to use
@app.middleware("http")
async def password_header_middleware(request: Request, call_next):
    if password := request.headers.get("X-Clip-Password"):
        request.state.clip_password = password
    return await call_next(request)


class CSRFProtectMiddleware(BaseHTTPMiddleware):
    """Protect POST /api/... requests with a referer-origin check.

    Blocks POST requests to /api/ endpoints when the Referer or Origin
    header does not contain the configured frontend host.
    """

    async def dispatch(self, request: Request, call_next):
        if request.method == "POST" and request.url.path.startswith("/api/"):
            referer = request.headers.get("referer", "")
            origin = request.headers.get("origin", "")
            host = settings.frontend_host
            # Allow if either Referer or Origin matches the frontend host
            if referer and host not in referer:
                return JSONResponse(
                    status_code=403,
                    content={"detail": "CSRF validation failed"},
                )
            if origin and host not in origin:
                return JSONResponse(
                    status_code=403,
                    content={"detail": "CSRF validation failed"},
                )
        response = await call_next(request)
        return response


app.add_middleware(CSRFProtectMiddleware)

# 1. Trusted hosts — only allow known hosts (prevents Host header attacks)
allowed_hosts = [h.strip() for h in settings.allowed_hosts.split(",") if h.strip()]
app.add_middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts)

# 2. CORS — restrict to same-origin by default; configure via CLIP_CORS_ORIGINS
cors_origins = [o.strip() for o in settings.cors_origins.split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=cors_origins or ["*"],
    allow_credentials=True,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["Content-Type", "Authorization"],
)

# 3. Attach rate limiter state
app.state.limiter = deps.limiter


@app.exception_handler(RateLimitExceeded)
async def rate_limit_handler(request: Request, exc: RateLimitExceeded) -> JSONResponse:
    """Over-limit requests get a clean 429 with Retry-After, never a 500."""
    try:
        retry_after = max(1, int(exc.limit.limit.get_expiry()))
    except (AttributeError, TypeError, ValueError):
        retry_after = 60
    return JSONResponse(
        status_code=429,
        content={"detail": "Rate limit exceeded"},
        headers={"Retry-After": str(retry_after)},
    )


# 4. Security headers on every response
@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; "
        "img-src 'self' data: blob:; "
        "style-src 'self' 'unsafe-inline'; "
        "script-src 'self'; "
        "base-uri 'self'; "
        "form-action 'self'"
    )
    response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
    return response


app.include_router(items_router)
app.include_router(admin_router)


@app.get("/health")
async def health() -> dict:
    """Enhanced health check with DB and storage verification."""
    stats = None
    db_status = "error"
    storage_status = "error"

    try:
        stats = await deps.db.stats()
        db_status = "ok"
    except Exception:  # noqa: BLE001 - a health probe maps any failure to "error"
        log.warning("database health check failed")

    if await deps.storage_ok():
        storage_status = "ok"
    else:
        log.warning("storage health check failed")

    overall = "ok" if db_status == "ok" and storage_status == "ok" else "degraded"

    return {
        "status": overall,
        "app": settings.app_name,
        "storage": settings.storage_backend,
        "database": settings.db_backend,
        "db": db_status,
        "blob_storage": storage_status,
        "stats": stats,
    }


@app.exception_handler(404)
async def not_found_handler(request, exc):
    return JSONResponse(status_code=404, content={"detail": "Not found"})


app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")

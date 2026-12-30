import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pymongo.errors import PyMongoError

from app.config import get_settings
from app.db import close_db, ensure_indexes, ping_db
from app.routes import auth, items, profile, settings as settings_routes

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "static"

_APP_CSP = (
    "default-src 'self'; "
    "img-src 'self' data:; "
    "style-src 'self' 'unsafe-inline'; "
    "script-src 'self'; "
    "frame-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "form-action 'self'; "
    "frame-ancestors 'self'"
)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    settings.validate_runtime_security()
    Path(settings.upload_dir).mkdir(parents=True, exist_ok=True)
    try:
        ensure_indexes()
        logger.info("MongoDB indexes ensured.")
    except PyMongoError as exc:
        logger.warning("Could not ensure MongoDB indexes on startup: %s", exc)
    yield
    close_db()


app = FastAPI(title="Warranty Keeper", lifespan=lifespan)


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    settings = get_settings()

    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "same-origin")
    response.headers.setdefault(
        "Permissions-Policy",
        "camera=(), microphone=(), geolocation=(), payment=()",
    )

    path = request.url.path
    if path.startswith("/items/") and path.endswith("/bill"):
        response.headers.setdefault("Content-Security-Policy", "frame-ancestors 'self'")
        response.headers.setdefault("Cache-Control", "private, no-store")
    elif not path.startswith("/static/") and path not in ("/manifest.webmanifest", "/sw.js"):
        response.headers.setdefault("Content-Security-Policy", _APP_CSP)
        if path != "/health":
            response.headers.setdefault("Cache-Control", "private, no-store")

    if settings.cookie_secure or request.url.scheme == "https":
        response.headers.setdefault(
            "Strict-Transport-Security",
            "max-age=31536000; includeSubDomains",
        )

    return response


app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
app.include_router(auth.router)
app.include_router(items.router)
app.include_router(profile.router)
app.include_router(settings_routes.router)


@app.get("/manifest.webmanifest")
def pwa_manifest():
    return FileResponse(
        str(STATIC_DIR / "manifest.webmanifest"),
        media_type="application/manifest+json",
    )


@app.get("/sw.js")
def pwa_service_worker():
    return FileResponse(
        str(STATIC_DIR / "sw.js"),
        media_type="text/javascript",
        headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"},
    )


@app.get("/health")
def health():
    db_ok = ping_db()
    if db_ok:
        return {"status": "ok", "database": "connected"}
    return JSONResponse(
        status_code=503,
        content={"status": "error", "database": "unreachable"},
    )

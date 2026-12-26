"""FastAPI application entrypoint."""

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.core.config import settings
from app.core.lifecycle import lifespan
from app.core.security import SecurityHeadersMiddleware, RateLimitMiddleware
from app.core.tracing_http import TraceRequestMiddleware
from app.core.version import APP_VERSION
from app.api.v1.router import api_router
from app.api.errors import register_exception_handlers

app = FastAPI(
    title=settings.app_name,
    version=APP_VERSION,
    lifespan=lifespan,
)

# Middleware order matters: the LAST add_middleware call is the outermost
# layer. Security headers and rate limiting are added first (inner), CORS
# last (outer) so even 429 rejections carry CORS headers and the browser can
# read them instead of failing opaquely.
from app.core.body_limit import BodyLimitMiddleware
app.add_middleware(
    BodyLimitMiddleware,
    limit=settings.max_request_body_bytes,
    exempt=tuple(f"/api/v1/{prefix}/{path}" for prefix in ("papers", "documents") for path in ("upload", "import-url")),
)
# Added after the body limit, so these run before a body is read.
app.add_middleware(SecurityHeadersMiddleware)
app.add_middleware(RateLimitMiddleware, limit_per_minute=settings.rate_limit_per_minute)


from app.core.upload_guard import UploadGuardMiddleware
app.add_middleware(UploadGuardMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    # The export client reads this header to preserve the server-provided
    # filename when the frontend is hosted on a different origin.
    expose_headers=["Content-Disposition", "Content-Length", "Retry-After"],
)

# Outermost: one root span per mutating API request (no-op unless TRACE_ENABLED).
app.add_middleware(TraceRequestMiddleware)

app.include_router(api_router, prefix="/api/v1")
register_exception_handlers(app)

# SPA frontend mount decision moved to lifespan (core/lifecycle.py) so it runs
# after filesystem/volume state is stable (important for Docker + multi-worker).
# The old module-level block is intentionally removed.

"""FastAPI application factory assembling lifespan guards, middleware, and modular routers."""

from contextlib import asynccontextmanager
import uuid

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .cache import CACHE, REDIS_CLIENT
from .config import (
    ADMIN_PASSWORD,
    ADMIN_USERNAME,
    ALLOW_STUDENT_DEMO_LOGIN,
    ALLOWED_HOSTS,
    AUTH_REQUIRED,
    CORS_ORIGINS,
    DATABASE_URL,
    ENABLE_DOCS,
    ENV_MODE,
    RATE_LIMIT_PER_MIN,
    REDIS_CACHE_TTL_SEC,
    REDIS_URL,
    STUDENT_DEMO_PASSWORD,
    emit_log,
)
from .db import close_pool
from .routers import (
    admin_router,
    appeals_router,
    auth_router,
    overview_router,
    queries_router,
    student_router,
)
from .security import iso_security_middleware


def validate_production_config(
    env_mode: str = ENV_MODE,
    database_url: str = DATABASE_URL,
    redis_url: str = REDIS_URL,
    auth_required: bool = AUTH_REQUIRED,
    admin_password: str = ADMIN_PASSWORD,
    allow_student_demo_login: bool = ALLOW_STUDENT_DEMO_LOGIN,
    student_demo_password: str = STUDENT_DEMO_PASSWORD,
) -> None:
    if env_mode != "production":
        return
    if "ftu_qc_secret_change_me" in database_url:
        raise RuntimeError("Refusing to start in production mode with default placeholder DATABASE_URL credentials.")
    if "ftu_qc_redis_secret_change_me" in redis_url:
        raise RuntimeError("Refusing to start in production mode with default placeholder REDIS_URL credentials.")
    if auth_required and admin_password in {"", "ftu_qc_admin_change_me", "ftu_qc_demo"}:
        raise RuntimeError("Refusing to start in production mode with default placeholder ADMIN_PASSWORD.")
    if allow_student_demo_login or student_demo_password:
        raise RuntimeError("Refusing to start in production mode with shared STUDENT_DEMO_PASSWORD enabled.")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    validate_production_config()
    emit_log(
        "INFO",
        "server_startup",
        env_mode=ENV_MODE,
        auth_required=AUTH_REQUIRED,
        admin_username=ADMIN_USERNAME,
        docs_enabled=ENABLE_DOCS,
        rate_limit_per_min=RATE_LIMIT_PER_MIN,
        redis_enabled=REDIS_CLIENT is not None,
        redis_connected=CACHE.ping(),
        cache_ttl_sec=REDIS_CACHE_TTL_SEC,
    )
    try:
        yield
    finally:
        close_pool()


def create_app() -> FastAPI:
    app = FastAPI(
        title="FTU · Phòng Quản lý chất lượng và Tuân thủ (TINE313)",
        description="API chuẩn 3NF cho Phòng Quản lý chất lượng và Tuân thủ (FTU) — PostgreSQL + FastAPI",
        version="2.1.0",
        docs_url="/docs" if ENABLE_DOCS else None,
        redoc_url="/redoc" if ENABLE_DOCS else None,
        openapi_url="/openapi.json" if ENABLE_DOCS else None,
        lifespan=lifespan,
    )

    if ALLOWED_HOSTS and "*" not in ALLOWED_HOSTS:
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=ALLOWED_HOSTS)

    if CORS_ORIGINS:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=CORS_ORIGINS,
            allow_credentials=True,
            allow_methods=["GET", "POST"],
            allow_headers=["Content-Type", "X-Request-ID"],
        )

    app.middleware("http")(iso_security_middleware)

    @app.exception_handler(Exception)
    async def global_exception_handler(request: Request, exc: Exception):
        req_id = getattr(request.state, "request_id", uuid.uuid4().hex)
        emit_log("ERROR", "exception_handler", request_id=req_id, path=request.url.path, error_type=type(exc).__name__)
        return JSONResponse(status_code=500, content={"error": "Internal server error", "request_id": req_id})

    app.include_router(auth_router)
    app.include_router(overview_router)
    app.include_router(student_router)
    app.include_router(appeals_router)
    app.include_router(queries_router)
    app.include_router(admin_router)
    return app

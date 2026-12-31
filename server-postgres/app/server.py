"""
FTU · Phòng Quản lý chất lượng và Tuân thủ (TINE313) — FastAPI Backend.

ISO/IEC 27001:2022 & ISO/IEC 25010:2023 Security & Software Quality Controls:
  - A.8.2 / A.8.3 / A.8.5: Signed HttpOnly session-cookie authentication
    (POST /api/auth/login, POST /api/auth/logout, GET /api/auth/me) backed by Redis
    with bounded in-memory fallback, brute-force rate limit (10/min), and fail-closed
    startup guard refusing placeholder DB/Redis/admin credentials when ENV_MODE=production.
  - A.8.6 / Reliability: Per-IP distributed sliding-window rate limiter (Redis Lua
    with bounded in-memory fallback, RATE_LIMIT_PER_MIN), O(1) versioned Redis response
    cache with automatic write invalidation, request payload size guard (MAX_BODY_BYTES,
    HTTP 413), and strict HTTP method allowlist (405) + JSON Content-Type enforcement (415).
  - A.8.15: Structured JSON access & security audit logging with real client IP
    extracted only from TRUSTED_PROXY_CIDRS (NPMplus / loopback) and sanitized
    X-Request-ID traceability (secrets/DSN never logged).
  - A.8.20 / A.8.26: Strict HTTP security headers (CSP, X-Frame-Options: DENY,
    X-Content-Type-Options: nosniff, Referrer-Policy, Permissions-Policy, COOP, CORP,
    no-store on /api/*, conditional HSTS), same-origin CSRF guard on state-changing
    requests, scanner probe logging (404), TrustedHost & explicit CORS allowlists.
  - A.8.24 / A.8.28: Parameterized SQL queries, safe psycopg.sql.Identifier quoting,
    strict Pydantic v2 (extra="forbid") + regex/range validation, DB connect_timeout
    & statement_timeout, and sanitized 500 error responses.
"""

from collections import deque
from contextlib import asynccontextmanager
import datetime as dt
from decimal import Decimal
import hashlib
import hmac
import ipaddress
import json
import logging
import os
from pathlib import Path
import re
import secrets
import threading
import time
from typing import Any, Optional
import urllib.parse
import uuid

from fastapi import FastAPI, HTTPException, Path as FastAPIPath, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
import psycopg
from psycopg import sql as pg_sql
from pydantic import BaseModel, ConfigDict, Field, field_validator
try:
    import redis as redis_lib
    from redis.exceptions import RedisError
except ImportError:  # pragma: no cover - optional fallback for minimal environments
    redis_lib = None
    RedisError = Exception
from starlette.middleware.trustedhost import TrustedHostMiddleware

REFERENCE_DATE = dt.date(2026, 12, 26)
DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://ftu_qc:ftu_qc_secret_change_me@db:5432/ftu_qc")
REDIS_URL = os.environ.get("REDIS_URL", "").strip()
REDIS_CACHE_TTL_SEC = max(0, int(os.environ.get("REDIS_CACHE_TTL_SEC", "30")))
DB_DIR = Path(os.environ.get("DB_DIR", str(Path(__file__).resolve().parent.parent / "db")))
STATIC_INDEX = Path(__file__).resolve().parent / "static" / "index.html"

ENV_MODE = os.environ.get("ENV_MODE", "demo").strip().lower()
APP_SECRET_KEY = os.environ.get("APP_SECRET_KEY", "").strip() or secrets.token_hex(32)
_AUTH_REQ_ENV = os.environ.get("AUTH_REQUIRED", "").strip().lower()
AUTH_REQUIRED = (_AUTH_REQ_ENV in {"1", "true", "yes", "on"}) if _AUTH_REQ_ENV else (ENV_MODE == "production")
ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "admin").strip() or "admin"
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "").strip()
STUDENT_DEMO_PASSWORD = os.environ.get("STUDENT_DEMO_PASSWORD", "ftu12345").strip()
SESSION_TTL_SEC = max(300, int(os.environ.get("SESSION_TTL_SEC", "43200")))
SESSION_COOKIE_NAME = "ftu_qc_session"
ENABLE_DOCS = os.environ.get("ENABLE_DOCS", "true").lower() != "false"
ENABLE_HSTS = os.environ.get("ENABLE_HSTS", "false").lower() == "true"
MAX_BODY_BYTES = int(os.environ.get("MAX_BODY_BYTES", "65536"))
RATE_LIMIT_PER_MIN = int(os.environ.get("RATE_LIMIT_PER_MIN", "300"))
ALLOWED_HOSTS = [h.strip() for h in os.environ.get("ALLOWED_HOSTS", "*").split(",") if h.strip()]
CORS_ORIGINS = [o.strip() for o in os.environ.get("CORS_ORIGINS", "").split(",") if o.strip()]
CORS_HOSTNAMES = {urllib.parse.urlparse(o).hostname.lower() for o in CORS_ORIGINS if urllib.parse.urlparse(o).hostname}

TRUSTED_PROXY_NETS = []
for _cidr in os.environ.get("TRUSTED_PROXY_CIDRS", "127.0.0.1/32,::1/128,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16").split(","):
    _cidr = _cidr.strip()
    if _cidr:
        try:
            TRUSTED_PROXY_NETS.append(ipaddress.ip_network(_cidr, strict=False))
        except ValueError:
            pass

QUERY_HEADER_RE = re.compile(r"^-- === QUERY:\s*([^|]+)\|\s*([^|]+)\|\s*(\w+)\s*===$", re.MULTILINE)
LOOKUP_CODE_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
QUERY_CODE_RE = re.compile(r"^(OP|Q)-\d{2}$")
REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
PROBE_PATH_RE = re.compile(r"(^/(\.env|\.git|wp-admin|wp-login|wp-content|xmlrpc\.php|phpinfo|phpmyadmin|adminer)|(\.(sql|bak|old|orig|swp))$)", re.IGNORECASE)

ALLOWED_METHODS = {"GET", "HEAD", "POST", "OPTIONS"}
PUBLIC_API_PATHS = {"/api/health", "/api/auth/me", "/api/auth/login", "/api/auth/logout"}
STUDENT_API_PATHS = {"/api/student/me", "/api/student/appeals", "/api/student/complaints", "/api/policies"}

# Structured JSON logger (ISO/IEC 27001 A.8.15)
logger = logging.getLogger("ftu_qc.security")
if not logger.handlers:
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(handler)
logger.setLevel(logging.INFO)
logger.propagate = False


def emit_log(level: str, event: str, **fields: Any) -> None:
    payload = {
        "ts": dt.datetime.now(dt.timezone.utc).isoformat(),
        "level": level,
        "event": event,
        **fields,
    }
    logger.info(json.dumps(payload, ensure_ascii=False))


_REDIS_RATE_LIMIT_LUA = """
local key = KEYS[1]
local now_ms = tonumber(ARGV[1])
local cutoff_ms = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local member = ARGV[4]
redis.call('ZREMRANGEBYSCORE', key, '-inf', cutoff_ms)
local count = redis.call('ZCARD', key)
if count >= limit then
    redis.call('PEXPIRE', key, 65000)
    return 0
end
redis.call('ZADD', key, now_ms, member)
redis.call('PEXPIRE', key, 65000)
return 1
"""


def _build_redis_client():
    if not REDIS_URL or redis_lib is None:
        return None
    return redis_lib.Redis.from_url(
        REDIS_URL,
        decode_responses=True,
        socket_connect_timeout=1.5,
        socket_timeout=1.5,
    )


REDIS_CLIENT = _build_redis_client()


class SlidingWindowRateLimiter:
    """Thread-safe Redis-backed + bounded in-memory sliding-window rate limiter (ISO/IEC 27001 A.8.6)."""

    def __init__(self, limit_per_min: int, max_keys: int = 10000, redis_client: Any = None):
        self.limit = limit_per_min
        self.max_keys = max_keys
        self._redis = redis_client
        self._lua = redis_client.register_script(_REDIS_RATE_LIMIT_LUA) if redis_client is not None else None
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def _evict_stale(self, cutoff: float) -> None:
        stale = [k for k, q in self._hits.items() if not q or q[-1] < cutoff]
        for k in stale:
            del self._hits[k]
        if len(self._hits) >= self.max_keys:
            excess = len(self._hits) - self.max_keys + 1
            for k in sorted(self._hits, key=lambda item: self._hits[item][-1])[:excess]:
                del self._hits[k]

    def allow(self, key: str) -> bool:
        if self.limit <= 0:
            return True
        if self._lua is not None:
            try:
                now_ms = int(time.time() * 1000)
                cutoff_ms = now_ms - 60_000
                member = f"{now_ms}:{uuid.uuid4().hex[:8]}"
                res = self._lua(keys=[f"ftu_qc:rl:{key}"], args=[now_ms, cutoff_ms, self.limit, member])
                return int(res) == 1
            except RedisError:
                pass
        now = time.monotonic()
        cutoff = now - 60.0
        with self._lock:
            if key not in self._hits and len(self._hits) >= self.max_keys:
                self._evict_stale(cutoff)
            q = self._hits.setdefault(key, deque())
            while q and q[0] < cutoff:
                q.popleft()
            if len(q) >= self.limit:
                return False
            q.append(now)
            return True


class RedisResponseCache:
    """O(1) generation-versioned Redis response cache with graceful fallback."""

    VERSION_KEY = "ftu_qc:cache_ver"

    def __init__(self, redis_client: Any = None, ttl_sec: int = 30):
        self._redis = redis_client
        self.ttl_sec = max(0, ttl_sec)

    def _get_version(self) -> int:
        val = self._redis.get(self.VERSION_KEY)
        if val is None:
            self._redis.set(self.VERSION_KEY, "1", nx=True)
            val = self._redis.get(self.VERSION_KEY) or "1"
        return int(val)

    def get_json(self, cache_key: str) -> Optional[dict]:
        if self._redis is None or self.ttl_sec <= 0:
            return None
        try:
            ver = self._get_version()
            raw = self._redis.get(f"ftu_qc:v{ver}:{cache_key}")
            return json.loads(raw) if raw else None
        except (RedisError, ValueError, TypeError):
            return None

    def set_json(self, cache_key: str, payload: dict) -> None:
        if self._redis is None or self.ttl_sec <= 0:
            return
        try:
            ver = self._get_version()
            self._redis.setex(f"ftu_qc:v{ver}:{cache_key}", self.ttl_sec, json.dumps(payload, ensure_ascii=False))
        except RedisError:
            pass

    def invalidate(self) -> None:
        if self._redis is None:
            return
        try:
            self._redis.incr(self.VERSION_KEY)
        except RedisError:
            pass

    def ping(self) -> bool:
        if self._redis is None:
            return False
        try:
            return bool(self._redis.ping())
        except RedisError:
            return False


class SessionManager:
    """Role-aware signed HttpOnly session store (Redis-backed with bounded in-memory fallback)."""

    def __init__(self, secret_key: str, ttl_sec: int = 43200, redis_client: Any = None, max_mem: int = 5000):
        self._secret = secret_key.encode("utf-8")
        self.ttl_sec = max(300, ttl_sec)
        self._redis = redis_client
        self._max_mem = max_mem
        self._mem: dict[str, tuple[str, float]] = {}
        self._lock = threading.Lock()

    def _sign(self, sid: str) -> str:
        return hmac.new(self._secret, sid.encode("utf-8"), hashlib.sha256).hexdigest()[:32]

    def create(
        self,
        username: str,
        role: str = "staff",
        person_id: Optional[int] = None,
        full_name: str = "",
        student_code: Optional[str] = None,
    ) -> str:
        sid = secrets.token_urlsafe(24)
        token = f"{sid}.{self._sign(sid)}"
        payload = json.dumps(
            {
                "username": username,
                "role": role,
                "person_id": person_id,
                "full_name": full_name,
                "student_code": student_code,
            },
            ensure_ascii=False,
        )
        if self._redis is not None:
            try:
                self._redis.setex(f"ftu_qc:sess:{sid}", self.ttl_sec, payload)
                return token
            except RedisError:
                pass
        now = time.time()
        with self._lock:
            if len(self._mem) >= self._max_mem:
                expired = [k for k, (_, exp) in self._mem.items() if exp <= now]
                for k in expired:
                    del self._mem[k]
                if len(self._mem) >= self._max_mem:
                    oldest = min(self._mem, key=lambda k: self._mem[k][1])
                    del self._mem[oldest]
            self._mem[sid] = (payload, now + self.ttl_sec)
        return token

    def verify_session(self, token: str) -> Optional[dict[str, Any]]:
        if not token or "." not in token:
            return None
        sid, sig = token.split(".", 1)
        if not sid or not hmac.compare_digest(self._sign(sid), sig):
            return None
        raw: Optional[str] = None
        if self._redis is not None:
            try:
                val = self._redis.get(f"ftu_qc:sess:{sid}")
                raw = str(val) if val else None
            except RedisError:
                raw = None
        if raw is None and self._redis is None:
            with self._lock:
                item = self._mem.get(sid)
                if not item:
                    return None
                val, exp = item
                if exp <= time.time():
                    del self._mem[sid]
                    return None
                raw = val
        elif raw is None:
            with self._lock:
                item = self._mem.get(sid)
                if item and item[1] > time.time():
                    raw = item[0]
        if not raw:
            return None
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict) and parsed.get("username"):
                return parsed
        except (ValueError, TypeError):
            pass
        return {"username": raw, "role": "staff", "person_id": None, "full_name": "", "student_code": None}

    def verify(self, token: str) -> Optional[str]:
        sess = self.verify_session(token)
        return str(sess["username"]) if sess else None

    def revoke(self, token: str) -> None:
        if not token or "." not in token:
            return
        sid = token.split(".", 1)[0]
        if self._redis is not None:
            try:
                self._redis.delete(f"ftu_qc:sess:{sid}")
            except RedisError:
                pass
        with self._lock:
            self._mem.pop(sid, None)


RATE_LIMITER = SlidingWindowRateLimiter(RATE_LIMIT_PER_MIN, redis_client=REDIS_CLIENT)
LOGIN_LIMITER = SlidingWindowRateLimiter(10, redis_client=REDIS_CLIENT)
CACHE = RedisResponseCache(redis_client=REDIS_CLIENT, ttl_sec=REDIS_CACHE_TTL_SEC)
SESSIONS = SessionManager(APP_SECRET_KEY, ttl_sec=SESSION_TTL_SEC, redis_client=REDIS_CLIENT)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    if ENV_MODE == "production" and "ftu_qc_secret_change_me" in DATABASE_URL:
        raise RuntimeError("Refusing to start in production mode with default placeholder DATABASE_URL credentials.")
    if ENV_MODE == "production" and "ftu_qc_redis_secret_change_me" in REDIS_URL:
        raise RuntimeError("Refusing to start in production mode with default placeholder REDIS_URL credentials.")
    if ENV_MODE == "production" and AUTH_REQUIRED and ADMIN_PASSWORD in {"", "ftu_qc_admin_change_me", "ftu_qc_demo"}:
        raise RuntimeError("Refusing to start in production mode with default placeholder ADMIN_PASSWORD.")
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
    yield


app = FastAPI(
    title="FTU · Phòng Quản lý chất lượng và Tuân thủ (TINE313)",
    description="API chuẩn 3NF cho Phòng Quản lý chất lượng và Tuân thủ (FTU) — PostgreSQL + FastAPI",
    version="2.0.0",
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


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)
    role: str = Field(default="staff", pattern="^(staff|student)$")


def _clean_text(val: str, field_name: str, max_len: int = 500) -> str:
    if "\x00" in val:
        raise ValueError(f"{field_name} chứa ký tự điều khiển không hợp lệ")
    cleaned = val.strip()
    if not cleaned or len(cleaned) > max_len:
        raise ValueError(f"{field_name} phải có độ dài từ 1 đến {max_len} ký tự")
    return cleaned


class AppealCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    score_id: int = Field(ge=1, le=2_147_483_647)
    reason: str = Field(default="Đề nghị phúc khảo điểm bài thi kết thúc học phần", min_length=1, max_length=500)
    submitted_date: str = Field(default="2026-12-26", min_length=10, max_length=10)

    @field_validator("reason")
    @classmethod
    def validate_reason(cls, v: str) -> str:
        return _clean_text(v, "reason", 500)

    @field_validator("submitted_date")
    @classmethod
    def validate_date(cls, v: str) -> str:
        try:
            dt.date.fromisoformat(v)
        except ValueError as exc:
            raise ValueError("submitted_date phải đúng định dạng YYYY-MM-DD") from exc
        return v


class StudentComplaintCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: str = Field(default="academic", pattern="^(academic|tuition|conduct|administrative)$")
    accused_unit_id: Optional[int] = Field(default=None, ge=1, le=1000)
    is_anonymous: bool = Field(default=False)
    summary: str = Field(min_length=5, max_length=500)

    @field_validator("summary")
    @classmethod
    def validate_summary(cls, v: str) -> str:
        return _clean_text(v, "summary", 500)


class ApproveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    regraded_score: Optional[float] = Field(default=None, ge=0.0, le=10.0)
    comment: str = Field(default="Khoa đã chấm lại & Phòng QLCL&TT phê duyệt", min_length=1, max_length=500)

    @field_validator("comment")
    @classmethod
    def validate_comment(cls, v: str) -> str:
        return _clean_text(v, "comment", 500)


def _valid_ip(raw: str) -> Optional[str]:
    try:
        return str(ipaddress.ip_address(raw.strip()))
    except ValueError:
        return None


def _extract_client_ip(
    peer_ip: str,
    x_real_ip: str = "",
    x_forwarded_for: str = "",
    trusted_nets=None,
) -> tuple[str, bool]:
    nets = TRUSTED_PROXY_NETS if trusted_nets is None else trusted_nets
    try:
        peer_addr = ipaddress.ip_address(peer_ip.strip())
        trusted = any(peer_addr in net for net in nets)
    except ValueError:
        trusted = False

    if not trusted:
        return peer_ip, False

    if x_real_ip:
        valid_real = _valid_ip(x_real_ip)
        if valid_real and not any(ipaddress.ip_address(valid_real) in net for net in nets):
            return valid_real, True

    if x_forwarded_for:
        hops = [h.strip() for h in x_forwarded_for.split(",") if h.strip()]
        for hop in reversed(hops):
            valid_hop = _valid_ip(hop)
            if not valid_hop:
                break
            if not any(ipaddress.ip_address(valid_hop) in net for net in nets):
                return valid_hop, True

    if x_real_ip:
        valid_real = _valid_ip(x_real_ip)
        if valid_real:
            return valid_real, True

    return peer_ip, True


def _client_ip(request: Request) -> tuple[str, bool]:
    peer = request.client.host if request.client else "unknown"
    return _extract_client_ip(
        peer,
        request.headers.get("x-real-ip", ""),
        request.headers.get("x-forwarded-for", ""),
    )


def _db_error_response(
    exc: psycopg.Error,
    req_id: str,
    sql_preview: Optional[str] = None,
    extra: Optional[dict[str, Any]] = None,
) -> JSONResponse:
    msg = str(exc).splitlines()[0] if str(exc) else "Database constraint violation"
    if isinstance(exc, psycopg.errors.IntegrityError) or "BUSINESS_RULE:" in msg:
        body: dict[str, Any] = {"error": msg, "detail": msg, "request_id": req_id}
        if extra:
            body.update(extra)
        if sql_preview and ENV_MODE != "production":
            body["sql"] = sql_preview
        return JSONResponse(status_code=400, content=body)
    emit_log("ERROR", "db_error", request_id=req_id, error_type=type(exc).__name__)
    return JSONResponse(status_code=500, content={"error": "Internal database error", "request_id": req_id})


def _effective_hostname(request: Request, trusted_proxy: bool) -> str:
    raw_host = ""
    if trusted_proxy:
        raw_host = request.headers.get("x-forwarded-host", "").split(",")[0].strip()
    if not raw_host:
        raw_host = request.headers.get("host", "").strip()
    if not raw_host:
        return ""
    if raw_host.startswith("["):
        return raw_host.split("]", 1)[0].lstrip("[").lower()
    return raw_host.split(":", 1)[0].lower()


def _origin_allowed(request: Request, trusted_proxy: bool) -> bool:
    if request.method not in {"POST", "PUT", "PATCH", "DELETE"}:
        return True
    origin = request.headers.get("origin", "").strip()
    referer = request.headers.get("referer", "").strip()
    source = origin or referer
    if not source:
        return True
    if source.lower() == "null":
        return False
    parsed = urllib.parse.urlparse(source)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return False
    src_host = parsed.hostname.lower()
    eff_host = _effective_hostname(request, trusted_proxy)
    return src_host == eff_host or src_host in CORS_HOSTNAMES


def _attach_security_headers(response, request: Request, req_id: str, trusted_proxy: bool) -> None:
    path = request.url.path
    response.headers["X-Request-ID"] = req_id
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = "geolocation=(), microphone=(), camera=(), payment=(), usb=()"
    response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
    response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    if path.startswith("/docs") or path.startswith("/redoc"):
        response.headers["Content-Security-Policy"] = (
            "default-src 'self' https://cdn.jsdelivr.net; "
            "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
            "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
            "img-src 'self' data: https://fastapi.tiangolo.com; "
            "object-src 'none'; base-uri 'self'; frame-ancestors 'none'"
        )
    else:
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; "
            "object-src 'none'; base-uri 'self'; frame-ancestors 'none'; form-action 'self'"
        )
    if path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store, max-age=0"
        response.headers["Pragma"] = "no-cache"
    proto = request.headers.get("x-forwarded-proto", "").lower() if trusted_proxy else ""
    if ENABLE_HSTS or proto == "https":
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"


@app.middleware("http")
async def iso_security_middleware(request: Request, call_next):
    t0 = time.perf_counter()
    raw_req_id = request.headers.get("x-request-id", "")
    req_id = raw_req_id if REQUEST_ID_RE.match(raw_req_id) else uuid.uuid4().hex
    request.state.request_id = req_id
    ip, trusted_proxy = _client_ip(request)
    path = request.url.path

    if request.method not in ALLOWED_METHODS:
        resp = JSONResponse(status_code=405, content={"error": "Method not allowed", "request_id": req_id})
        _attach_security_headers(resp, request, req_id, trusted_proxy)
        emit_log("WARNING", "method_not_allowed", request_id=req_id, client_ip=ip, method=request.method, path=path, status_code=405)
        return resp

    if PROBE_PATH_RE.search(path):
        resp = JSONResponse(status_code=404, content={"error": "Not found", "request_id": req_id})
        _attach_security_headers(resp, request, req_id, trusted_proxy)
        emit_log(
            "WARNING",
            "path_probe",
            request_id=req_id,
            client_ip=ip,
            method=request.method,
            path=path,
            user_agent=request.headers.get("user-agent", "")[:160],
            status_code=404,
        )
        return resp

    if not RATE_LIMITER.allow(ip):
        resp = JSONResponse(
            status_code=429,
            content={"error": "Too many requests", "request_id": req_id},
            headers={"Retry-After": "60"},
        )
        _attach_security_headers(resp, request, req_id, trusted_proxy)
        emit_log("WARNING", "rate_limit_exceeded", request_id=req_id, client_ip=ip, method=request.method, path=path, status_code=429)
        return resp

    if not _origin_allowed(request, trusted_proxy):
        resp = JSONResponse(status_code=403, content={"error": "Forbidden: cross-origin request rejected", "request_id": req_id})
        _attach_security_headers(resp, request, req_id, trusted_proxy)
        emit_log("WARNING", "origin_mismatch", request_id=req_id, client_ip=ip, method=request.method, path=path, status_code=403)
        return resp

    content_len = request.headers.get("content-length")
    if content_len:
        try:
            if int(content_len) > MAX_BODY_BYTES:
                resp = JSONResponse(
                    status_code=413,
                    content={"error": "Payload too large", "max_bytes": MAX_BODY_BYTES, "request_id": req_id},
                )
                _attach_security_headers(resp, request, req_id, trusted_proxy)
                emit_log("WARNING", "payload_too_large", request_id=req_id, client_ip=ip, method=request.method, path=path, status_code=413)
                return resp
        except ValueError:
            resp = JSONResponse(status_code=400, content={"error": "Invalid Content-Length", "request_id": req_id})
            _attach_security_headers(resp, request, req_id, trusted_proxy)
            return resp

    if request.method == "POST":
        body = await request.body()
        if len(body) > MAX_BODY_BYTES:
            resp = JSONResponse(
                status_code=413,
                content={"error": "Payload too large", "max_bytes": MAX_BODY_BYTES, "request_id": req_id},
            )
            _attach_security_headers(resp, request, req_id, trusted_proxy)
            emit_log("WARNING", "payload_too_large", request_id=req_id, client_ip=ip, method=request.method, path=path, status_code=413)
            return resp
        if len(body) > 0:
            ctype = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if ctype != "application/json":
                resp = JSONResponse(
                    status_code=415,
                    content={"error": "Unsupported Media Type: expected application/json", "request_id": req_id},
                )
                _attach_security_headers(resp, request, req_id, trusted_proxy)
                emit_log("WARNING", "unsupported_media_type", request_id=req_id, client_ip=ip, method=request.method, path=path, status_code=415)
                return resp

    request.state.session = SESSIONS.verify_session(request.cookies.get(SESSION_COOKIE_NAME, "")) if AUTH_REQUIRED else None
    if AUTH_REQUIRED and path.startswith("/api/") and path not in PUBLIC_API_PATHS:
        sess = request.state.session
        if not sess:
            resp = JSONResponse(
                status_code=401,
                content={"error": "Vui lòng đăng nhập để tiếp tục", "code": "AUTH_REQUIRED", "request_id": req_id},
            )
            _attach_security_headers(resp, request, req_id, trusted_proxy)
            emit_log("WARNING", "auth_required", request_id=req_id, client_ip=ip, method=request.method, path=path, status_code=401)
            return resp
        if sess.get("role") == "student" and path not in STUDENT_API_PATHS:
            resp = JSONResponse(
                status_code=403,
                content={"error": "Chức năng này chỉ dành cho Cán bộ / Giảng viên", "request_id": req_id},
            )
            _attach_security_headers(resp, request, req_id, trusted_proxy)
            emit_log("WARNING", "rbac_forbidden", request_id=req_id, client_ip=ip, method=request.method, path=path, role="student", status_code=403)
            return resp

    try:
        response = await call_next(request)
    except Exception as exc:
        emit_log(
            "ERROR",
            "unhandled_exception",
            request_id=req_id,
            client_ip=ip,
            method=request.method,
            path=path,
            error_type=type(exc).__name__,
        )
        response = JSONResponse(status_code=500, content={"error": "Internal server error", "request_id": req_id})

    _attach_security_headers(response, request, req_id, trusted_proxy)
    elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
    emit_log(
        "INFO",
        "http_access",
        request_id=req_id,
        client_ip=ip,
        method=request.method,
        path=path,
        status_code=response.status_code,
        elapsed_ms=elapsed_ms,
    )
    return response


@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    req_id = request.headers.get("x-request-id", "")
    if not REQUEST_ID_RE.match(req_id):
        req_id = uuid.uuid4().hex
    emit_log("ERROR", "unhandled_exception", request_id=req_id, path=request.url.path, error_type=type(exc).__name__)
    return JSONResponse(status_code=500, content={"error": "Internal server error", "request_id": req_id})


def get_conn():
    return psycopg.connect(DATABASE_URL, connect_timeout=5, options="-c statement_timeout=10000")


def _normalize_policy(row: dict) -> dict:
    return {
        "policy_code": row["policy_code"],
        "unit_id": int(row["unit_id"]),
        "duration_days": int(row["duration_days"]),
        "counting_mode": row["counting_mode"],
        "exclude_weekends": bool(row["exclude_weekends"]),
        "exclude_public_holidays": bool(row["exclude_public_holidays"]),
        "exclude_university_breaks": bool(row["exclude_university_breaks"]),
        "include_start_date": bool(row["include_start_date"]),
        "policy_summary": row["policy_summary"],
        "legal_basis": row.get("legal_basis"),
    }


def _normalize_holiday(row: dict) -> dict:
    hdate = row["holiday_date"]
    if isinstance(hdate, dt.date):
        hdate = hdate.isoformat()
    return {
        "holiday_date": str(hdate),
        "holiday_name": row["holiday_name"],
        "calendar_type": row["calendar_type"],
        "is_working_day": bool(row["is_working_day"]),
        "note": row.get("note"),
    }


def compute_deadline_breakdown(start_date: Any, policy: dict, holidays: list[dict]) -> dict:
    start_dt = dt.date.fromisoformat(str(start_date)) if not isinstance(start_date, dt.date) else start_date
    pol = _normalize_policy(policy)
    hol_map = {h["holiday_date"]: _normalize_holiday(h) for h in holidays}

    duration = pol["duration_days"]
    counting_mode = pol["counting_mode"]
    d = start_dt if pol["include_start_date"] else (start_dt + dt.timedelta(days=1))
    counted = 0
    step = 0
    skipped_dates: list[dict] = []
    compensatory_workdays: list[dict] = []

    while counted < duration and step < 120:
        step += 1
        d_iso = d.isoformat()
        wd = d.weekday()
        hol = hol_map.get(d_iso)
        counts = True
        skip_type = None
        skip_reason = None

        if counting_mode == "working_days":
            if hol and hol["calendar_type"] == "compensatory_workday" and hol["is_working_day"]:
                counts = True
                if wd >= 5:
                    compensatory_workdays.append({"date": d_iso, "reason": hol["holiday_name"]})
            elif hol and hol["calendar_type"] == "public_holiday" and pol["exclude_public_holidays"]:
                counts = False
                skip_type = "public_holiday"
                skip_reason = hol["holiday_name"]
            elif hol and hol["calendar_type"] == "university_break" and pol["exclude_university_breaks"]:
                counts = False
                skip_type = "university_break"
                skip_reason = hol["holiday_name"]
            elif wd >= 5 and pol["exclude_weekends"]:
                counts = False
                skip_type = "weekend"
                skip_reason = "Cuối tuần (Thứ 7)" if wd == 5 else "Cuối tuần (Chủ nhật)"

        if counts:
            counted += 1
            if counted >= duration:
                break
        else:
            skipped_dates.append({"date": d_iso, "type": skip_type, "reason": skip_reason})
        d += dt.timedelta(days=1)

    return {
        "deadline_date": d.isoformat(),
        "skipped_dates": skipped_dates,
        "compensatory_workdays": compensatory_workdays,
        "counted_working_days": counted,
        "total_calendar_span": (d - start_dt).days,
    }


def _load_policies_and_holidays(cur) -> tuple[list[dict], list[dict]]:
    cur.execute(
        """SELECT policy_code, unit_id, duration_days, counting_mode,
                  exclude_weekends, exclude_public_holidays, exclude_university_breaks,
                  include_start_date, policy_summary, legal_basis
           FROM core_deadline_policy
           ORDER BY CASE policy_code
               WHEN 'grade_appeal' THEN 1
               WHEN 'diploma_verify' THEN 2
               WHEN 'legal_review' THEN 3
               WHEN 'complaint' THEN 4
               ELSE 9
           END, policy_code"""
    )
    policies = [_normalize_policy(r) for r in fetch_dicts(cur)]
    cur.execute(
        """SELECT holiday_date, holiday_name, calendar_type, is_working_day, note
           FROM core_holiday
           ORDER BY holiday_date"""
    )
    holidays = [_normalize_holiday(r) for r in fetch_dicts(cur)]
    return policies, holidays


def _parse_as_of(as_of: Optional[str]) -> dt.date:
    if not as_of:
        return REFERENCE_DATE
    raw = as_of.strip()
    if len(raw) != 10:
        raise HTTPException(status_code=400, detail="Tham số as_of phải đúng định dạng YYYY-MM-DD.")
    try:
        return dt.date.fromisoformat(raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="Tham số as_of phải đúng định dạng YYYY-MM-DD.") from exc


def _enrich_score_deadlines(scores: list[dict], grade_policy: dict, holidays: list[dict], as_of_dt: dt.date) -> list[dict]:
    for s in scores:
        pub = dt.date.fromisoformat(s["published_at"])
        bd = compute_deadline_breakdown(pub, grade_policy, holidays)
        dl_dt = dt.date.fromisoformat(bd["deadline_date"])
        is_before = as_of_dt < pub
        is_expired = as_of_dt > dl_dt
        s["deadline"] = bd["deadline_date"]
        s["deadline_date"] = bd["deadline_date"]
        s["skipped_dates"] = bd["skipped_dates"]
        s["compensatory_workdays"] = bd["compensatory_workdays"]
        s["counted_working_days"] = bd["counted_working_days"]
        s["total_calendar_span"] = bd["total_calendar_span"]
        s["is_expired"] = is_expired
        s["is_before_publish"] = is_before
        s["eligible"] = (not is_before) and (not is_expired)
        s["deadline_status"] = "before_publish" if is_before else ("expired" if is_expired else "eligible")
        s["already_appealed"] = bool(s["already_appealed"])
    return scores


def add_working_days(start: dt.date, days: int) -> dt.date:
    cur = start
    added = 0
    while added < days:
        cur += dt.timedelta(days=1)
        if cur.weekday() < 5:
            added += 1
    return cur


def serialize_val(v: Any) -> Any:
    if isinstance(v, (dt.date, dt.datetime)):
        return v.isoformat()
    if isinstance(v, Decimal):
        return float(v)
    return v


def fetch_dicts(cur) -> list[dict]:
    cols = [d.name for d in cur.description]
    return [{c: serialize_val(val) for c, val in zip(cols, row)} for row in cur.fetchall()]


def parse_queries() -> list[dict]:
    text = (DB_DIR / "06_queries.sql").read_text(encoding="utf-8")
    matches = list(QUERY_HEADER_RE.finditer(text))
    items = []
    for idx, m in enumerate(matches):
        start = m.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(text)
        sql = text[start:end].strip()
        items.append(
            {
                "code": m.group(1).strip(),
                "title": m.group(2).strip(),
                "requires_migration": m.group(3).strip().upper() == "POST",
                "sql": sql,
            }
        )
    return items


def is_migrated(conn) -> bool:
    with conn.cursor() as cur:
        cur.execute("SELECT to_regclass('public.qc_complaint') IS NOT NULL")
        return bool(cur.fetchone()[0])


@app.get("/", include_in_schema=False)
def root():
    return FileResponse(STATIC_INDEX)


@app.get("/api/auth/me")
def auth_me(request: Request):
    if AUTH_REQUIRED:
        sess = SESSIONS.verify_session(request.cookies.get(SESSION_COOKIE_NAME, ""))
        return {
            "authenticated": bool(sess),
            "username": sess["username"] if sess else None,
            "role": sess.get("role") if sess else None,
            "person_id": sess.get("person_id") if sess else None,
            "full_name": sess.get("full_name") if sess else None,
            "student_code": sess.get("student_code") if sess else None,
            "auth_required": True,
        }
    return {
        "authenticated": True,
        "username": ADMIN_USERNAME,
        "role": "staff",
        "person_id": None,
        "full_name": "Cán bộ / Giảng viên",
        "student_code": None,
        "auth_required": False,
    }


@app.post("/api/auth/login")
def auth_login(body: LoginRequest, request: Request):
    req_id = getattr(request.state, "request_id", uuid.uuid4().hex)
    ip, trusted_proxy = _client_ip(request)
    if not LOGIN_LIMITER.allow(f"login:{ip}"):
        emit_log("WARNING", "login_rate_limited", request_id=req_id, client_ip=ip)
        return JSONResponse(status_code=429, content={"error": "Quá nhiều lần thử đăng nhập, vui lòng đợi 1 phút", "request_id": req_id})

    ident = body.username.strip()
    if body.role == "student":
        pass_ok = bool(STUDENT_DEMO_PASSWORD) and hmac.compare_digest(body.password.encode("utf-8"), STUDENT_DEMO_PASSWORD.encode("utf-8"))
        student_row = None
        if LOOKUP_CODE_RE.match(ident) or ("@" in ident and len(ident) <= 64):
            with get_conn() as conn, conn.cursor() as cur:
                cur.execute(
                    """SELECT p.person_id, p.full_name,
                              COALESCE((SELECT external_code FROM core_identifier
                                        WHERE person_id = p.person_id AND system_name = 'Edusoft' LIMIT 1), i.external_code) AS student_code
                       FROM core_person p
                       LEFT JOIN core_identifier i ON i.person_id = p.person_id
                       WHERE p.person_role = 'student'
                         AND (i.external_code = %s OR LOWER(p.email) = LOWER(%s))
                       ORDER BY CASE WHEN i.system_name = 'Edusoft' THEN 0 ELSE 1 END
                       LIMIT 1""",
                    (ident, ident),
                )
                student_row = cur.fetchone()
        if not (pass_ok and student_row):
            emit_log("WARNING", "login_failed", request_id=req_id, client_ip=ip, role="student", username=ident[:32])
            return JSONResponse(status_code=401, content={"error": "Sai mã sinh viên hoặc mật khẩu", "request_id": req_id})
        pid, full_name, student_code = student_row
        uname = student_code or ident
        token = SESSIONS.create(uname, role="student", person_id=pid, full_name=full_name, student_code=uname)
        payload = {
            "authenticated": True,
            "username": uname,
            "role": "student",
            "person_id": pid,
            "full_name": full_name,
            "student_code": uname,
        }
    else:
        user_ok = hmac.compare_digest(ident.encode("utf-8"), ADMIN_USERNAME.encode("utf-8"))
        pass_ok = bool(ADMIN_PASSWORD) and hmac.compare_digest(body.password.encode("utf-8"), ADMIN_PASSWORD.encode("utf-8"))
        if not (user_ok and pass_ok):
            emit_log("WARNING", "login_failed", request_id=req_id, client_ip=ip, role="staff", username=ident[:32])
            return JSONResponse(status_code=401, content={"error": "Sai tên đăng nhập hoặc mật khẩu", "request_id": req_id})
        token = SESSIONS.create(ADMIN_USERNAME, role="staff", full_name="Cán bộ / Giảng viên")
        payload = {
            "authenticated": True,
            "username": ADMIN_USERNAME,
            "role": "staff",
            "person_id": None,
            "full_name": "Cán bộ / Giảng viên",
            "student_code": None,
        }

    resp = JSONResponse(payload)
    is_https = (request.url.scheme == "https") or (trusted_proxy and request.headers.get("x-forwarded-proto", "").lower() == "https")
    resp.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=SESSION_TTL_SEC,
        httponly=True,
        samesite="lax",
        secure=is_https,
        path="/",
    )
    emit_log("INFO", "login_success", request_id=req_id, client_ip=ip, role=body.role, username=payload["username"])
    return resp


@app.post("/api/auth/logout")
def auth_logout(request: Request):
    token = request.cookies.get(SESSION_COOKIE_NAME, "")
    SESSIONS.revoke(token)
    resp = JSONResponse({"authenticated": False})
    resp.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    return resp


@app.get("/api/health")
def health():
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1")
            cur.fetchone()
        return {
            "status": "ok",
            "engine": "postgres",
            "engine_label": "Cổng dữ liệu tập trung · FTU",
            "cache": "redis" if CACHE.ping() else "memory",
            "migrated": is_migrated(conn),
        }


@app.get("/api/overview")
def overview(response: Response):
    cached = CACHE.get_json("overview")
    if cached is not None:
        response.headers["X-Cache"] = "HIT"
        return cached
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = 'public' AND table_type = 'BASE TABLE'")
        tbl_cnt = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM fact_request")
        req_cnt = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM vw_overdue_coordination")
        ov_cnt = cur.fetchone()[0]
        cur.execute("SELECT COUNT(*) FROM qc_evidence")
        ev_cnt = cur.fetchone()[0]
        cur.execute("SELECT status, COUNT(*) AS count FROM fact_request GROUP BY status ORDER BY count DESC")
        by_status = fetch_dicts(cur)
        cur.execute("SELECT type, COUNT(*) AS count FROM fact_request GROUP BY type ORDER BY count DESC")
        by_type = fetch_dicts(cur)
        result = {
            "table_count": tbl_cnt,
            "request_count": req_cnt,
            "overdue_count": ov_cnt,
            "evidence_count": ev_cnt,
            "by_status": by_status,
            "by_type": by_type,
        }
        CACHE.set_json("overview", result)
        response.headers["X-Cache"] = "MISS"
        return result


@app.get("/api/erd")
def erd(response: Response):
    cached = CACHE.get_json("erd")
    if cached is not None:
        response.headers["X-Cache"] = "HIT"
        return cached
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT table_name, column_name, data_type
               FROM information_schema.columns
               WHERE table_schema = 'public'
                 AND table_name IN (
                   SELECT table_name FROM information_schema.tables
                   WHERE table_schema = 'public' AND table_type = 'BASE TABLE'
                 )
               ORDER BY table_name, ordinal_position"""
        )
        cols_by_tbl: dict[str, list] = {}
        for tbl, col, dtype in cur.fetchall():
            cols_by_tbl.setdefault(tbl, []).append((col, dtype.upper().replace(" ", "_")))

        cur.execute(
            """SELECT tc.table_name, kcu.column_name, tc.constraint_type
               FROM information_schema.table_constraints tc
               JOIN information_schema.key_column_usage kcu
                 ON tc.constraint_name = kcu.constraint_name AND tc.table_schema = kcu.table_schema
               WHERE tc.table_schema = 'public' AND tc.constraint_type IN ('PRIMARY KEY', 'FOREIGN KEY')"""
        )
        pks: dict[str, set] = {}
        fks: dict[str, set] = {}
        for tbl, col, ctype in cur.fetchall():
            if ctype == "PRIMARY KEY":
                pks.setdefault(tbl, set()).add(col)
            else:
                fks.setdefault(tbl, set()).add(col)

        cur.execute(
            """SELECT kcu.table_name AS child_tbl, kcu.column_name AS fk_col, ccu.table_name AS parent_tbl
               FROM information_schema.table_constraints tc
               JOIN information_schema.key_column_usage kcu
                 ON tc.constraint_name = kcu.constraint_name AND tc.table_schema = kcu.table_schema
               JOIN information_schema.constraint_column_usage ccu
                 ON tc.constraint_name = ccu.constraint_name AND tc.table_schema = ccu.table_schema
               WHERE tc.table_schema = 'public' AND tc.constraint_type = 'FOREIGN KEY'"""
        )
        rels = sorted({f'    {p} ||--o{{ {c} : "{col}"' for c, col, p in cur.fetchall()})

        lines = ["erDiagram"]
        for tbl in sorted(cols_by_tbl):
            lines.append(f"    {tbl} {{")
            for col, dtype in cols_by_tbl[tbl]:
                tags = []
                if col in pks.get(tbl, set()):
                    tags.append("PK")
                if col in fks.get(tbl, set()):
                    tags.append("FK")
                tag_str = f' "{",".join(tags)}"' if tags else ""
                lines.append(f"        {dtype} {col}{tag_str}")
            lines.append("    }")
        lines.extend(rels)
        result = {"mermaid": "\n".join(lines)}
        CACHE.set_json("erd", result)
        response.headers["X-Cache"] = "MISS"
        return result


@app.get("/api/policies")
def get_policies(response: Response):
    cached = CACHE.get_json("policies")
    if cached is not None:
        response.headers["X-Cache"] = "HIT"
        return cached
    with get_conn() as conn, conn.cursor() as cur:
        policies, holidays = _load_policies_and_holidays(cur)
        result = {"policies": policies, "holidays": holidays}
        CACHE.set_json("policies", result)
        response.headers["X-Cache"] = "MISS"
        return result


@app.get("/api/lookup")
def lookup(
    code: str = Query(min_length=1, max_length=64),
    as_of: Optional[str] = Query(default=None, max_length=10),
):
    code = code.strip()
    if not LOOKUP_CODE_RE.match(code):
        raise HTTPException(status_code=400, detail="Mã tra cứu chỉ được chứa chữ, số và ký tự . _ - (tối đa 64 ký tự).")
    as_of_dt = _parse_as_of(as_of)
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT p.* FROM core_person p
               JOIN core_identifier i ON i.person_id = p.person_id
               WHERE i.external_code = %s LIMIT 1""",
            (code,),
        )
        prows = fetch_dicts(cur)
        if not prows:
            raise HTTPException(status_code=404, detail=f"Không tìm thấy mã '{code}' trong core_identifier.")
        person = prows[0]
        cur.execute(
            "SELECT system_name, external_code FROM core_identifier WHERE person_id = %s ORDER BY system_name",
            (person["person_id"],),
        )
        idents = fetch_dicts(cur)
        policies, holidays = _load_policies_and_holidays(cur)
        grade_policy = next((p for p in policies if p["policy_code"] == "grade_appeal"), policies[0])
        cur.execute(
            """SELECT s.score_id, c.course_code, c.course_name, cs.term, s.exam_kind,
                      s.original_grade, s.published_at,
                      EXISTS(SELECT 1 FROM qc_grade_appeal a WHERE a.score_id = s.score_id) AS already_appealed
               FROM ug_exam_score s
               JOIN ug_class_section cs ON cs.section_id = s.section_id
               JOIN ug_course c ON c.course_id = cs.course_id
               WHERE s.student_id = %s
               ORDER BY s.published_at DESC""",
            (person["person_id"],),
        )
        scores = _enrich_score_deadlines(fetch_dicts(cur), grade_policy, holidays, as_of_dt)
        return {
            "as_of": as_of_dt.isoformat(),
            "deadline_policy": grade_policy,
            "holidays": holidays,
            "person": person,
            "identifiers": idents,
            "scores": scores,
        }


def _resolve_student(cur, request: Request, code_opt: Optional[str] = None) -> tuple[dict, str]:
    sess = getattr(request.state, "session", None)
    if sess and sess.get("role") == "student" and sess.get("person_id"):
        cur.execute("SELECT * FROM core_person WHERE person_id = %s AND person_role = 'student'", (sess["person_id"],))
        rows = fetch_dicts(cur)
        if not rows:
            raise HTTPException(status_code=404, detail="Không tìm thấy hồ sơ sinh viên.")
        return rows[0], str(sess.get("student_code") or "")
    code = (code_opt or "2311110001").strip()
    if not LOOKUP_CODE_RE.match(code):
        raise HTTPException(status_code=400, detail="Mã sinh viên không hợp lệ.")
    cur.execute(
        """SELECT p.* FROM core_person p
           JOIN core_identifier i ON i.person_id = p.person_id
           WHERE p.person_role = 'student' AND i.external_code = %s LIMIT 1""",
        (code,),
    )
    rows = fetch_dicts(cur)
    if not rows:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy sinh viên mã '{code}'.")
    return rows[0], code


@app.get("/api/student/me")
def student_portal_me(
    request: Request,
    code: Optional[str] = Query(default=None, max_length=64),
    as_of: Optional[str] = Query(default=None, max_length=10),
):
    as_of_dt = _parse_as_of(as_of)
    with get_conn() as conn, conn.cursor() as cur:
        person, resolved_code = _resolve_student(cur, request, code)
        pid = person["person_id"]
        mig = is_migrated(conn)
        cur.execute("SELECT system_name, external_code FROM core_identifier WHERE person_id = %s ORDER BY system_name", (pid,))
        idents = fetch_dicts(cur)
        policies, holidays = _load_policies_and_holidays(cur)
        grade_policy = next((p for p in policies if p["policy_code"] == "grade_appeal"), policies[0])
        cur.execute(
            """SELECT s.score_id, c.course_code, c.course_name, cs.term, s.exam_kind,
                      s.original_grade, s.published_at,
                      EXISTS(SELECT 1 FROM qc_grade_appeal a WHERE a.score_id = s.score_id) AS already_appealed
               FROM ug_exam_score s
               JOIN ug_class_section cs ON cs.section_id = s.section_id
               JOIN ug_course c ON c.course_id = cs.course_id
               WHERE s.student_id = %s
               ORDER BY s.published_at DESC""",
            (pid,),
        )
        scores = _enrich_score_deadlines(fetch_dicts(cur), grade_policy, holidays, as_of_dt)
        cur.execute(
            """SELECT r.request_id, a.appeal_id, c.course_code, c.course_name,
                      s.original_grade, a.regraded_score, a.reason, a.submitted_date, r.status,
                      (SELECT ap.comment FROM core_approval ap WHERE ap.request_id = r.request_id ORDER BY ap.approval_id DESC LIMIT 1) AS review_note
               FROM qc_grade_appeal a
               JOIN fact_request r ON r.request_id = a.request_id
               JOIN ug_exam_score s ON s.score_id = a.score_id
               JOIN ug_class_section cs ON cs.section_id = s.section_id
               JOIN ug_course c ON c.course_id = cs.course_id
               WHERE r.person_id = %s
               ORDER BY r.request_id DESC""",
            (pid,),
        )
        appeals = fetch_dicts(cur)
        cur.execute(
            """SELECT d.diploma_id, d.serial_no, d.grad_year, d.degree_type,
                      pr.program_code, pr.program_name
               FROM ug_diploma d
               JOIN ug_program pr ON pr.program_id = d.program_id
               WHERE d.student_id = %s
               ORDER BY d.grad_year DESC""",
            (pid,),
        )
        diplomas = fetch_dicts(cur)
        complaints = []
        if mig:
            cur.execute(
                """SELECT r.request_id, cp.complaint_id, cp.category, cp.is_anonymous,
                          u.unit_name AS accused_unit, cp.summary, cp.resolution_due, r.status
                   FROM qc_complaint cp
                   JOIN fact_request r ON r.request_id = cp.request_id
                   LEFT JOIN core_unit u ON u.unit_id = cp.accused_unit_id
                   WHERE r.person_id = %s
                   ORDER BY r.request_id DESC""",
                (pid,),
            )
            complaints = fetch_dicts(cur)
        cur.execute("SELECT unit_id, unit_code, unit_name FROM core_unit ORDER BY unit_id")
        units = fetch_dicts(cur)
        return {
            "as_of": as_of_dt.isoformat(),
            "deadline_policy": grade_policy,
            "holidays": holidays,
            "person": person,
            "student_code": resolved_code,
            "identifiers": idents,
            "scores": scores,
            "appeals": appeals,
            "diplomas": diplomas,
            "complaints": complaints,
            "units": units,
            "migrated": mig,
        }


@app.post("/api/student/appeals")
def student_create_appeal(body: AppealCreate, request: Request, code: Optional[str] = Query(default=None, max_length=64)):
    req_id = getattr(request.state, "request_id", uuid.uuid4().hex)
    with get_conn() as conn, conn.cursor() as cur:
        person, _ = _resolve_student(cur, request, code)
        cur.execute(
            """SELECT s.student_id, cs.term, s.published_at FROM ug_exam_score s
               JOIN ug_class_section cs ON cs.section_id = s.section_id
               WHERE s.score_id = %s""",
            (body.score_id,),
        )
        sc = cur.fetchone()
        if not sc:
            raise HTTPException(status_code=404, detail=f"Không tìm thấy score_id={body.score_id}")
        student_id, term, pub_at = sc
        if student_id != person["person_id"]:
            raise HTTPException(status_code=403, detail="Bạn chỉ có thể nộp phúc khảo cho điểm thi của chính mình.")
        policies, holidays = _load_policies_and_holidays(cur)
        grade_policy = next((p for p in policies if p["policy_code"] == "grade_appeal"), policies[0])
        bd = compute_deadline_breakdown(pub_at, grade_policy, holidays)
        sql_preview = (
            f"INSERT INTO fact_request(...) VALUES ({student_id}, 1, 8, '{term}', 'grade_appeal', 'received') RETURNING request_id;\n"
            f"INSERT INTO qc_grade_appeal(request_id, score_id, reason, submitted_date) VALUES (<id>, {body.score_id}, ..., '{body.submitted_date}');"
        )
        try:
            cur.execute(
                "INSERT INTO fact_request(person_id, unit_id, assignee_id, term, type, status) VALUES (%s, 1, 8, %s, 'grade_appeal', 'received') RETURNING request_id",
                (student_id, term),
            )
            rid = cur.fetchone()[0]
            cur.execute(
                "INSERT INTO qc_grade_appeal(request_id, score_id, reason, submitted_date) VALUES (%s, %s, %s, %s) RETURNING appeal_id",
                (rid, body.score_id, body.reason, body.submitted_date),
            )
            aid = cur.fetchone()[0]
            conn.commit()
            CACHE.invalidate()
            return {"request_id": rid, "appeal_id": aid, "deadline_date": bd["deadline_date"]}
        except psycopg.Error as e:
            conn.rollback()
            extra = {
                "policy_summary": grade_policy["policy_summary"],
                "published_at": pub_at.isoformat() if isinstance(pub_at, dt.date) else str(pub_at),
                "deadline_date": bd["deadline_date"],
                "submitted_date": body.submitted_date,
                "skipped_dates": bd["skipped_dates"],
            }
            return _db_error_response(e, req_id, sql_preview, extra=extra)


@app.post("/api/student/complaints")
def student_create_complaint(body: StudentComplaintCreate, request: Request, code: Optional[str] = Query(default=None, max_length=64)):
    req_id = getattr(request.state, "request_id", uuid.uuid4().hex)
    with get_conn() as conn, conn.cursor() as cur:
        if not is_migrated(conn):
            raise HTTPException(status_code=400, detail="Chức năng phản ánh (Mảng 5) chưa được kích hoạt bởi Phòng QLCL&TT.")
        person, _ = _resolve_student(cur, request, code)
        try:
            cur.execute(
                "INSERT INTO fact_request(person_id, unit_id, assignee_id, term, type, status, retention_years) VALUES (%s, 1, 8, '20261', 'complaint', 'received', 10) RETURNING request_id",
                (person["person_id"],),
            )
            rid = cur.fetchone()[0]
            cur.execute(
                """INSERT INTO qc_complaint(request_id, category, is_anonymous, accused_unit_id, summary, resolution_due)
                   VALUES (%s, %s, %s, %s, %s, DATE '2027-01-10') RETURNING complaint_id""",
                (rid, body.category, body.is_anonymous, body.accused_unit_id, body.summary),
            )
            cid = cur.fetchone()[0]
            conn.commit()
            CACHE.invalidate()
            return {"request_id": rid, "complaint_id": cid}
        except psycopg.Error as e:
            conn.rollback()
            return _db_error_response(e, req_id)


@app.get("/api/appeals")
def list_appeals():
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT a.appeal_id, r.request_id, i.external_code AS mssv, p.full_name,
                      c.course_code, s.original_grade, a.regraded_score,
                      s.published_at, a.submitted_date, r.status
               FROM qc_grade_appeal a
               JOIN fact_request r ON r.request_id = a.request_id
               JOIN ug_exam_score s ON s.score_id = a.score_id
               JOIN ug_class_section cs ON cs.section_id = s.section_id
               JOIN ug_course c ON c.course_id = cs.course_id
               JOIN core_person p ON p.person_id = r.person_id
               LEFT JOIN core_identifier i ON i.person_id = p.person_id AND i.system_name = 'Edusoft'
               ORDER BY r.request_id DESC"""
        )
        return {"rows": fetch_dicts(cur)}


@app.post("/api/appeals")
def create_appeal(body: AppealCreate, request: Request):
    req_id = getattr(request.state, "request_id", uuid.uuid4().hex)
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT s.student_id, cs.term, s.published_at FROM ug_exam_score s
               JOIN ug_class_section cs ON cs.section_id = s.section_id
               WHERE s.score_id = %s""",
            (body.score_id,),
        )
        sc = cur.fetchone()
        if not sc:
            raise HTTPException(status_code=404, detail=f"Không tìm thấy score_id={body.score_id}")
        student_id, term, pub_at = sc
        policies, holidays = _load_policies_and_holidays(cur)
        grade_policy = next((p for p in policies if p["policy_code"] == "grade_appeal"), policies[0])
        bd = compute_deadline_breakdown(pub_at, grade_policy, holidays)
        sql_preview = (
            f"INSERT INTO fact_request(...) VALUES ({student_id}, 1, 8, '{term}', 'grade_appeal', 'received') RETURNING request_id;\n"
            f"INSERT INTO qc_grade_appeal(request_id, score_id, reason, submitted_date) VALUES (<id>, {body.score_id}, ..., '{body.submitted_date}');"
        )
        try:
            cur.execute(
                "INSERT INTO fact_request(person_id, unit_id, assignee_id, term, type, status) VALUES (%s, 1, 8, %s, 'grade_appeal', 'received') RETURNING request_id",
                (student_id, term),
            )
            rid = cur.fetchone()[0]
            cur.execute(
                "INSERT INTO qc_grade_appeal(request_id, score_id, reason, submitted_date) VALUES (%s, %s, %s, %s) RETURNING appeal_id",
                (rid, body.score_id, body.reason, body.submitted_date),
            )
            aid = cur.fetchone()[0]
            conn.commit()
            CACHE.invalidate()
            return {"request_id": rid, "appeal_id": aid, "deadline_date": bd["deadline_date"]}
        except psycopg.Error as e:
            conn.rollback()
            extra = {
                "policy_summary": grade_policy["policy_summary"],
                "published_at": pub_at.isoformat() if isinstance(pub_at, dt.date) else str(pub_at),
                "deadline_date": bd["deadline_date"],
                "submitted_date": body.submitted_date,
                "skipped_dates": bd["skipped_dates"],
            }
            return _db_error_response(e, req_id, sql_preview, extra=extra)


@app.post("/api/requests/{request_id}/forward")
def forward_request(request_id: int = FastAPIPath(ge=1, le=2_147_483_647)):
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT 1 FROM fact_request WHERE request_id = %s", (request_id,))
        if not cur.fetchone():
            raise HTTPException(status_code=404, detail=f"Không tìm thấy hồ sơ request_id={request_id}")
        cur.execute(
            """SELECT c.faculty_id FROM qc_grade_appeal a
               JOIN ug_exam_score s ON s.score_id = a.score_id
               JOIN ug_class_section cs ON cs.section_id = s.section_id
               JOIN ug_course c ON c.course_id = cs.course_id
               WHERE a.request_id = %s""",
            (request_id,),
        )
        row = cur.fetchone()
        target_unit = row[0] if row else 5
        cur.execute("UPDATE fact_request SET status = 'forwarded' WHERE request_id = %s", (request_id,))
        cur.execute(
            """INSERT INTO qc_unit_coordination(request_id, target_unit_id, task_summary, due_date, reminder_count, handoff_channel)
               VALUES (%s, %s, 'Hội đồng Khoa chấm lại bài thi phúc khảo', DATE '2026-12-30', 0, 'Zamora')""",
            (request_id, target_unit),
        )
        conn.commit()
        CACHE.invalidate()
        return {"message": f"Đã chuyển hồ sơ #{request_id} sang Khoa (unit_id={target_unit}) qua Zamora."}


@app.post("/api/requests/{request_id}/complete")
def complete_request(request: Request, request_id: int = FastAPIPath(ge=1, le=2_147_483_647)):
    req_id = getattr(request.state, "request_id", uuid.uuid4().hex)
    sql_preview = f"UPDATE fact_request SET status = 'completed', closed_at = NOW() WHERE request_id = {request_id};"
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT 1 FROM fact_request WHERE request_id = %s", (request_id,))
        if not cur.fetchone():
            raise HTTPException(status_code=404, detail=f"Không tìm thấy hồ sơ request_id={request_id}")
        try:
            cur.execute("UPDATE fact_request SET status = 'completed', closed_at = NOW() WHERE request_id = %s", (request_id,))
            conn.commit()
            CACHE.invalidate()
            return {"message": f"Đã hoàn tất hồ sơ #{request_id}."}
        except psycopg.Error as e:
            conn.rollback()
            return _db_error_response(e, req_id, sql_preview)


@app.post("/api/requests/{request_id}/approve")
def approve_request(body: ApproveRequest, request: Request, request_id: int = FastAPIPath(ge=1, le=2_147_483_647)):
    req_id = getattr(request.state, "request_id", uuid.uuid4().hex)
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT 1 FROM fact_request WHERE request_id = %s", (request_id,))
        if not cur.fetchone():
            raise HTTPException(status_code=404, detail=f"Không tìm thấy hồ sơ request_id={request_id}")
        try:
            if body.regraded_score is not None:
                cur.execute(
                    "UPDATE qc_grade_appeal SET regraded_score = %s, reviewer_id = 5 WHERE request_id = %s",
                    (body.regraded_score, request_id),
                )
            cur.execute(
                "INSERT INTO core_approval(request_id, unit_id, approver_id, decision, comment) VALUES (%s, 1, 9, 'approved', %s)",
                (request_id, body.comment),
            )
            cur.execute("UPDATE fact_request SET status = 'completed', closed_at = NOW() WHERE request_id = %s", (request_id,))
            conn.commit()
            CACHE.invalidate()
            return {"message": f"Đã phê duyệt, cập nhật điểm ({body.regraded_score}) và hoàn tất hồ sơ #{request_id}."}
        except psycopg.Error as e:
            conn.rollback()
            return _db_error_response(e, req_id)


@app.get("/api/audit")
def list_audit():
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT l.log_id, l.table_name, l.record_id, l.action,
                      l.old_value, l.new_value, p.full_name AS changed_by_name, l.changed_at
               FROM qc_audit_log l
               LEFT JOIN core_person p ON p.person_id = l.changed_by
               ORDER BY l.log_id DESC"""
        )
        return {"rows": fetch_dicts(cur)}


@app.get("/api/queries")
def list_queries(response: Response):
    cached = CACHE.get_json("queries:list")
    if cached is not None:
        response.headers["X-Cache"] = "HIT"
        return cached
    with get_conn() as conn:
        mig = is_migrated(conn)
        items = [
            {
                "code": q["code"],
                "title": q["title"],
                "requires_migration": q["requires_migration"],
                "locked": q["requires_migration"] and not mig,
            }
            for q in parse_queries()
        ]
        result = {"queries": items, "migrated": mig}
        CACHE.set_json("queries:list", result)
        response.headers["X-Cache"] = "MISS"
        return result


@app.get("/api/queries/{code}")
def run_query(response: Response, code: str = FastAPIPath(min_length=4, max_length=16)):
    if not QUERY_CODE_RE.match(code):
        raise HTTPException(status_code=400, detail="Mã truy vấn không hợp lệ.")
    queries = parse_queries()
    match = next((q for q in queries if q["code"] == code), None)
    if not match:
        raise HTTPException(status_code=404, detail=f"Không có truy vấn {code}")
    cached = CACHE.get_json(f"query:{code}")
    if cached is not None:
        response.headers["X-Cache"] = "HIT"
        return cached
    with get_conn() as conn, conn.cursor() as cur:
        if match["requires_migration"] and not is_migrated(conn):
            raise HTTPException(status_code=400, detail=f"Truy vấn {code} yêu cầu chạy Migration Mảng 5 trước.")
        t1 = time.perf_counter()
        cur.execute(match["sql"])
        rows = fetch_dicts(cur)
        ms = round((time.perf_counter() - t1) * 1000, 2)
        result = {
            "code": match["code"],
            "title": match["title"],
            "sql": match["sql"],
            "row_count": len(rows),
            "elapsed_ms": ms,
            "rows": rows,
        }
        CACHE.set_json(f"query:{code}", result)
        response.headers["X-Cache"] = "MISS"
        return result


@app.get("/api/migration")
def get_migration():
    sql_text = (DB_DIR / "migrations" / "migration_001_complaints.sql").read_text(encoding="utf-8").strip()
    with get_conn() as conn:
        return {"migrated": is_migrated(conn), "sql": sql_text}


@app.post("/api/migrate")
def apply_migration():
    sql_text = (DB_DIR / "migrations" / "migration_001_complaints.sql").read_text(encoding="utf-8")
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(sql_text)
        conn.commit()
    CACHE.invalidate()
    return {"message": "Đã áp dụng thành công migration_001_complaints.sql (Mảng 5)."}


@app.post("/api/tests")
def run_tests():
    t0 = time.perf_counter()
    cases = []

    def rec(group: str, name: str, ok: bool, detail: str):
        cases.append({"group": group, "name": name, "ok": ok, "detail": detail})

    schema_name = f"test_sandbox_{uuid.uuid4().hex[:8]}"
    schema_ident = pg_sql.Identifier(schema_name)
    queries = parse_queries()
    mig_sql = (DB_DIR / "migrations" / "migration_001_complaints.sql").read_text(encoding="utf-8")

    with get_conn() as conn:
        try:
            with conn.cursor() as cur:
                cur.execute(pg_sql.SQL("CREATE SCHEMA {}").format(schema_ident))
                cur.execute(pg_sql.SQL("SET search_path TO {}").format(schema_ident))
                for fname in ("01_core.sql", "02_external.sql", "03_qc_schema.sql", "04_triggers_views.sql", "05_seed.sql"):
                    cur.execute((DB_DIR / fname).read_text(encoding="utf-8"))
                conn.commit()

                neg = [
                    (
                        "Negative Tests",
                        "CHECK điểm thi trong khoảng 0..10 (thử 11.5)",
                        "INSERT INTO ug_exam_score(student_id, section_id, exam_kind, original_grade, published_at) VALUES (1, 3, 'final_exam', 11.5, '2026-12-23')",
                    ),
                    (
                        "Negative Tests",
                        "UNIQUE mã Edusoft (trùng 2311110001)",
                        "INSERT INTO core_identifier(person_id, system_name, external_code) VALUES (2, 'Edusoft', '2311110001')",
                    ),
                    (
                        "Negative Tests",
                        "Trigger quá hạn 5 ngày làm việc (2026-12-01 -> 2026-12-26)",
                        """INSERT INTO fact_request(request_id, person_id, unit_id, assignee_id, term, type, status)
                           VALUES (901, 1, 1, 8, '20261', 'grade_appeal', 'received');
                           INSERT INTO qc_grade_appeal(request_id, score_id, reason, submitted_date)
                           VALUES (901, 2, 'Quá hạn test', DATE '2026-12-26');""",
                    ),
                    (
                        "Negative Tests",
                        "Trigger chặn đóng đơn chưa có phê duyệt (request_id=3)",
                        "UPDATE fact_request SET status = 'completed' WHERE request_id = 3",
                    ),
                ]
                for grp, label, q_sql in neg:
                    cur.execute("SAVEPOINT sp_neg")
                    try:
                        cur.execute(q_sql)
                        cur.execute("ROLLBACK TO SAVEPOINT sp_neg")
                        rec(grp, label, False, "Không chặn được thao tác vi phạm!")
                    except psycopg.Error as e:
                        cur.execute("ROLLBACK TO SAVEPOINT sp_neg")
                        rec(grp, label, True, str(e).splitlines()[0])
                conn.commit()

                # Deadline Policy Engine tests (T-01..T-06)
                policies_sb, holidays_sb = _load_policies_and_holidays(cur)
                gp_sb = next(p for p in policies_sb if p["policy_code"] == "grade_appeal")

                # T-01a: Weekend window (2026-12-23 -> 2026-12-30 valid)
                cur.execute("SAVEPOINT sp_t01a")
                cur.execute("SELECT deadline_date FROM vw_exam_score_deadlines WHERE score_id = 1")
                d1 = cur.fetchone()[0].isoformat()
                bd1 = compute_deadline_breakdown("2026-12-23", gp_sb, holidays_sb)
                sk1 = [x["date"] for x in bd1["skipped_dates"]]
                try:
                    cur.execute("INSERT INTO fact_request(request_id, person_id, unit_id, assignee_id, term, type, status) VALUES (911, 1, 1, 8, '20261', 'grade_appeal', 'received')")
                    cur.execute("INSERT INTO qc_grade_appeal(request_id, score_id, reason, submitted_date) VALUES (911, 1, 'T-01a', DATE '2026-12-30')")
                    ok_t01a = d1 == "2026-12-30" and bd1["deadline_date"] == "2026-12-30" and sk1 == ["2026-12-26", "2026-12-27"]
                    rec("Deadline Policy (T-01..T-06)", "T-01a: Cuối tuần (2026-12-23 -> hạn 2026-12-30, nộp 2026-12-30 hợp lệ)", ok_t01a, f"deadline={d1}, skipped={sk1}")
                except psycopg.Error as e:
                    rec("Deadline Policy (T-01..T-06)", "T-01a: Cuối tuần (2026-12-23 -> hạn 2026-12-30, nộp 2026-12-30 hợp lệ)", False, str(e).splitlines()[0])
                finally:
                    cur.execute("ROLLBACK TO SAVEPOINT sp_t01a")

                # T-01b: Weekend window expired (2026-12-31 blocked)
                cur.execute("SAVEPOINT sp_t01b")
                try:
                    cur.execute("INSERT INTO fact_request(request_id, person_id, unit_id, assignee_id, term, type, status) VALUES (912, 1, 1, 8, '20261', 'grade_appeal', 'received')")
                    cur.execute("INSERT INTO qc_grade_appeal(request_id, score_id, reason, submitted_date) VALUES (912, 1, 'T-01b', DATE '2026-12-31')")
                    rec("Deadline Policy (T-01..T-06)", "T-01b: Cuối tuần (2026-12-23 -> nộp 2026-12-31 bị chặn)", False, "Không chặn đơn quá hạn 2026-12-31")
                except psycopg.Error as e:
                    rec("Deadline Policy (T-01..T-06)", "T-01b: Cuối tuần (2026-12-23 -> nộp 2026-12-31 bị chặn)", True, str(e).splitlines()[0])
                finally:
                    cur.execute("ROLLBACK TO SAVEPOINT sp_t01b")

                # T-02a: Holiday crossing (2026-12-29 -> 2027-01-06 valid, skips 2027-01-01, 02, 03)
                cur.execute("SAVEPOINT sp_t02a")
                cur.execute("SELECT deadline_date FROM vw_exam_score_deadlines WHERE score_id = 8")
                d8 = cur.fetchone()[0].isoformat()
                bd8 = compute_deadline_breakdown("2026-12-29", gp_sb, holidays_sb)
                sk8 = [x["date"] for x in bd8["skipped_dates"]]
                try:
                    cur.execute("INSERT INTO fact_request(request_id, person_id, unit_id, assignee_id, term, type, status) VALUES (913, 1, 1, 8, '20261', 'grade_appeal', 'received')")
                    cur.execute("INSERT INTO qc_grade_appeal(request_id, score_id, reason, submitted_date) VALUES (913, 8, 'T-02a', DATE '2027-01-06')")
                    ok_t02a = d8 == "2027-01-06" and bd8["deadline_date"] == "2027-01-06" and sk8 == ["2027-01-01", "2027-01-02", "2027-01-03"]
                    rec("Deadline Policy (T-01..T-06)", "T-02a: Xuyên Tết Dương lịch (2026-12-29 -> hạn 2027-01-06, nộp 2027-01-06 hợp lệ)", ok_t02a, f"deadline={d8}, skipped={sk8}")
                except psycopg.Error as e:
                    rec("Deadline Policy (T-01..T-06)", "T-02a: Xuyên Tết Dương lịch (2026-12-29 -> hạn 2027-01-06, nộp 2027-01-06 hợp lệ)", False, str(e).splitlines()[0])
                finally:
                    cur.execute("ROLLBACK TO SAVEPOINT sp_t02a")

                # T-02b: Holiday crossing expired (2027-01-07 blocked)
                cur.execute("SAVEPOINT sp_t02b")
                try:
                    cur.execute("INSERT INTO fact_request(request_id, person_id, unit_id, assignee_id, term, type, status) VALUES (914, 1, 1, 8, '20261', 'grade_appeal', 'received')")
                    cur.execute("INSERT INTO qc_grade_appeal(request_id, score_id, reason, submitted_date) VALUES (914, 8, 'T-02b', DATE '2027-01-07')")
                    rec("Deadline Policy (T-01..T-06)", "T-02b: Xuyên Tết Dương lịch (2026-12-29 -> nộp 2027-01-07 bị chặn)", False, "Không chặn đơn quá hạn 2027-01-07")
                except psycopg.Error as e:
                    rec("Deadline Policy (T-01..T-06)", "T-02b: Xuyên Tết Dương lịch (2026-12-29 -> nộp 2027-01-07 bị chặn)", True, str(e).splitlines()[0])
                finally:
                    cur.execute("ROLLBACK TO SAVEPOINT sp_t02b")

                # T-03: Compensatory workday override (2027-01-02 Sat -> deadline shifts to 2027-01-05, 2027-01-06 blocked)
                cur.execute("SAVEPOINT sp_t03")
                try:
                    cur.execute("INSERT INTO core_holiday(holiday_date, holiday_name, calendar_type, is_working_day, note) VALUES (DATE '2027-01-02', 'Làm bù lịch nghỉ Tết Dương lịch', 'compensatory_workday', TRUE, 'Test T-03')")
                    cur.execute("SELECT deadline_date FROM vw_exam_score_deadlines WHERE score_id = 8")
                    d8_comp = cur.fetchone()[0].isoformat()
                    blocked_06 = False
                    cur.execute("SAVEPOINT sp_t03_ins")
                    try:
                        cur.execute("INSERT INTO fact_request(request_id, person_id, unit_id, assignee_id, term, type, status) VALUES (915, 1, 1, 8, '20261', 'grade_appeal', 'received')")
                        cur.execute("INSERT INTO qc_grade_appeal(request_id, score_id, reason, submitted_date) VALUES (915, 8, 'T-03', DATE '2027-01-06')")
                    except psycopg.Error:
                        blocked_06 = True
                    finally:
                        cur.execute("ROLLBACK TO SAVEPOINT sp_t03_ins")
                    ok_t03 = d8_comp == "2027-01-05" and blocked_06
                    rec("Deadline Policy (T-01..T-06)", "T-03: Ghi đè ngày làm bù Thứ 7 2027-01-02 (hạn rút về 2027-01-05, 2027-01-06 bị chặn)", ok_t03, f"deadline={d8_comp}, blocked_2027-01-06={blocked_06}")
                finally:
                    cur.execute("ROLLBACK TO SAVEPOINT sp_t03")

                # T-04: Calendar-day policy mode (5 calendar days = start + 5)
                cur.execute("SAVEPOINT sp_t04")
                try:
                    cur.execute("UPDATE core_deadline_policy SET counting_mode = 'calendar_days' WHERE policy_code = 'grade_appeal'")
                    cur.execute("SELECT deadline_date FROM vw_exam_score_deadlines WHERE score_id = 1")
                    d1_cal = cur.fetchone()[0].isoformat()
                    cur.execute("SELECT deadline_date FROM vw_exam_score_deadlines WHERE score_id = 8")
                    d8_cal = cur.fetchone()[0].isoformat()
                    cal_pol = dict(gp_sb, counting_mode="calendar_days")
                    bd_cal = compute_deadline_breakdown("2026-12-23", cal_pol, holidays_sb)
                    ok_t04 = d1_cal == "2026-12-28" and d8_cal == "2027-01-03" and bd_cal["deadline_date"] == "2026-12-28"
                    rec("Deadline Policy (T-01..T-06)", "T-04: Chế độ ngày dương lịch (calendar_days: 2026-12-23 -> 2026-12-28)", ok_t04, f"score1={d1_cal}, score8={d8_cal}")
                finally:
                    cur.execute("ROLLBACK TO SAVEPOINT sp_t04")

                # T-05: Early submission rejected
                cur.execute("SAVEPOINT sp_t05")
                try:
                    cur.execute("INSERT INTO fact_request(request_id, person_id, unit_id, assignee_id, term, type, status) VALUES (916, 1, 1, 8, '20261', 'grade_appeal', 'received')")
                    cur.execute("INSERT INTO qc_grade_appeal(request_id, score_id, reason, submitted_date) VALUES (916, 1, 'T-05 early', DATE '2026-12-20')")
                    rec("Deadline Policy (T-01..T-06)", "T-05: Nộp đơn trước ngày công bố (2026-12-20 < 2026-12-23)", False, "Không chặn đơn nộp sớm")
                except psycopg.Error as e:
                    rec("Deadline Policy (T-01..T-06)", "T-05: Nộp đơn trước ngày công bố (2026-12-20 < 2026-12-23)", "BUSINESS_RULE" in str(e), str(e).splitlines()[0])
                finally:
                    cur.execute("ROLLBACK TO SAVEPOINT sp_t05")

                # T-06: core_holiday CHECK integrity
                cur.execute("SAVEPOINT sp_t06")
                try:
                    cur.execute("INSERT INTO core_holiday(holiday_date, holiday_name, calendar_type, is_working_day) VALUES (DATE '2027-04-30', 'Invalid Holiday', 'public_holiday', TRUE)")
                    rec("Deadline Policy (T-01..T-06)", "T-06: CHECK core_holiday (public_holiday + is_working_day=TRUE)", False, "Không chặn dữ liệu sai!")
                except psycopg.Error as e:
                    rec("Deadline Policy (T-01..T-06)", "T-06: CHECK core_holiday (public_holiday + is_working_day=TRUE)", True, str(e).splitlines()[0])
                finally:
                    cur.execute("ROLLBACK TO SAVEPOINT sp_t06")
                conn.commit()

                for q in queries:
                    if q["requires_migration"]:
                        continue
                    cur.execute(q["sql"])
                    rows = cur.fetchall()
                    rec("Pre-Migration (13)", f"{q['code']} — {q['title']}", len(rows) > 0, f"{len(rows)} dòng")

                cur.execute(mig_sql)
                conn.commit()
                cur.execute(
                    """SELECT COUNT(*) FROM information_schema.columns
                       WHERE table_schema = %s AND table_name = 'qc_unit_coordination' AND column_name = 'is_confidential'""",
                    (schema_name,),
                )
                has_col = cur.fetchone()[0] == 1
                rec("Migration Mảng 5", "Áp dụng migration_001_complaints.sql", has_col, "Đã thêm qc_complaint + is_confidential (NULL)")

                for q in queries:
                    cur.execute(q["sql"])
                    rows = cur.fetchall()
                    rec("Post-Migration (14)", f"{q['code']} — {q['title']}", len(rows) > 0, f"{len(rows)} dòng")
        finally:
            conn.rollback()
            with conn.cursor() as cur:
                cur.execute("SET search_path TO public")
                cur.execute(pg_sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(schema_ident))
            conn.commit()

    passed = sum(1 for c in cases if c["ok"])
    return {
        "passed": passed,
        "total": len(cases),
        "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
        "cases": cases,
    }


@app.post("/api/reset")
def reset_db():
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """
            DROP VIEW IF EXISTS vw_overdue_coordination, vw_request_tracker, vw_exam_score_deadlines CASCADE;
            DROP TABLE IF EXISTS
                qc_complaint, qc_audit_log, qc_unit_coordination, qc_internal_audit,
                qc_legal_review, qc_evidence_criterion, qc_evidence,
                qc_accreditation_criterion, qc_diploma_verification, qc_grade_appeal,
                core_approval, fact_request, ug_diploma, ug_exam_score,
                ug_class_section, ug_course, ug_program, core_identifier,
                core_person, core_deadline_policy, core_holiday, core_term, core_unit CASCADE;
            DROP FUNCTION IF EXISTS fn_compute_deadline(DATE, TEXT), fn_add_working_days(DATE, INTEGER) CASCADE;
            """
        )
        for fname in ("01_core.sql", "02_external.sql", "03_qc_schema.sql", "04_triggers_views.sql", "05_seed.sql"):
            cur.execute((DB_DIR / fname).read_text(encoding="utf-8"))
        conn.commit()
    CACHE.invalidate()
    return {"message": "Đã reset CSDL PostgreSQL demo về trạng thái sạch ban đầu."}

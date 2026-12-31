"""Application configuration, allowlists, regex validators, and structured JSON logging."""

import datetime as dt
import ipaddress
import json
import logging
import os
from pathlib import Path
import re
import secrets
from typing import Any
import urllib.parse

REFERENCE_DATE = dt.date(2026, 12, 26)
APP_DIR = Path(__file__).resolve().parent.parent
DB_DIR = Path(os.environ.get("DB_DIR", str(APP_DIR.parent / "db")))
STATIC_INDEX = APP_DIR / "static" / "index.html"

DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://ftu_qc:ftu_qc_secret_change_me@db:5432/ftu_qc")
DB_POOL_MIN_SIZE = max(1, int(os.environ.get("DB_POOL_MIN_SIZE", "2")))
DB_POOL_MAX_SIZE = max(DB_POOL_MIN_SIZE, int(os.environ.get("DB_POOL_MAX_SIZE", "10")))
REDIS_URL = os.environ.get("REDIS_URL", "").strip()
REDIS_CACHE_TTL_SEC = max(0, int(os.environ.get("REDIS_CACHE_TTL_SEC", "30")))

ENV_MODE = os.environ.get("ENV_MODE", "demo").strip().lower()
APP_SECRET_KEY = os.environ.get("APP_SECRET_KEY", "").strip() or secrets.token_hex(32)
_AUTH_REQ_ENV = os.environ.get("AUTH_REQUIRED", "").strip().lower()
AUTH_REQUIRED = (_AUTH_REQ_ENV in {"1", "true", "yes", "on"}) if _AUTH_REQ_ENV else (ENV_MODE == "production")
ADMIN_USERNAME = os.environ.get("ADMIN_USERNAME", "admin").strip() or "admin"
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "").strip()
_ALLOW_STU_DEMO_ENV = os.environ.get("ALLOW_STUDENT_DEMO_LOGIN", "").strip().lower()
ALLOW_STUDENT_DEMO_LOGIN = (
    (_ALLOW_STU_DEMO_ENV in {"1", "true", "yes", "on"})
    if _ALLOW_STU_DEMO_ENV
    else (ENV_MODE != "production")
)
STUDENT_DEMO_PASSWORD = os.environ.get(
    "STUDENT_DEMO_PASSWORD",
    "" if ENV_MODE == "production" else "ftu12345",
).strip()
STUDENT_PASSWORDS: dict[str, str] = {}
_STU_PW_RAW = os.environ.get("STUDENT_PASSWORDS_JSON", "").strip()
if _STU_PW_RAW:
    try:
        _parsed_pw = json.loads(_STU_PW_RAW)
        if isinstance(_parsed_pw, dict):
            STUDENT_PASSWORDS = {
                str(k).strip().lower(): str(v)
                for k, v in _parsed_pw.items()
                if str(k).strip() and isinstance(v, str) and v
            }
    except ValueError:
        pass
SESSION_TTL_SEC = max(300, int(os.environ.get("SESSION_TTL_SEC", "43200")))
SESSION_COOKIE_NAME = "ftu_qc_session"

ENABLE_DOCS = os.environ.get("ENABLE_DOCS", "true").lower() != "false"
ENABLE_HSTS = os.environ.get("ENABLE_HSTS", "false").lower() == "true"
MAX_BODY_BYTES = int(os.environ.get("MAX_BODY_BYTES", "65536"))
RATE_LIMIT_PER_MIN = int(os.environ.get("RATE_LIMIT_PER_MIN", "300"))
ALLOWED_HOSTS = [h.strip() for h in os.environ.get("ALLOWED_HOSTS", "*").split(",") if h.strip()]
CORS_ORIGINS = [o.strip() for o in os.environ.get("CORS_ORIGINS", "").split(",") if o.strip()]
CORS_HOSTNAMES = {
    urllib.parse.urlparse(o).hostname.lower()
    for o in CORS_ORIGINS
    if urllib.parse.urlparse(o).hostname
}

TRUSTED_PROXY_NETS = []
for _cidr in os.environ.get(
    "TRUSTED_PROXY_CIDRS",
    "127.0.0.1/32,::1/128,10.0.0.0/8,172.16.0.0/12,192.168.0.0/16",
).split(","):
    _cidr = _cidr.strip()
    if _cidr:
        try:
            TRUSTED_PROXY_NETS.append(ipaddress.ip_network(_cidr, strict=False))
        except ValueError:
            pass

QUERY_HEADER_RE = re.compile(r"^-- === QUERY:\s*([^|]+)\|\s*([^|]+)\|\s*(\w+)\s*===$", re.MULTILINE)
LOOKUP_CODE_RE = re.compile(r"\A[A-Za-z0-9._-]{1,64}\Z")
QUERY_CODE_RE = re.compile(r"\A(OP|Q)-\d{2}\Z")
REQUEST_ID_RE = re.compile(r"\A[A-Za-z0-9_-]{8,64}\Z")
PROBE_PATH_RE = re.compile(
    r"(^/(\.env|\.git|wp-admin|wp-login|wp-content|xmlrpc\.php|phpinfo|phpmyadmin|adminer)|(\.(sql|bak|old|orig|swp))$)",
    re.IGNORECASE,
)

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

"""PostgreSQL connection pooling, row serializers, query catalog parser, and safe error mapping."""

from contextlib import contextmanager
import datetime as dt
from decimal import Decimal
import threading
from typing import Any, Optional

from fastapi.responses import JSONResponse
import psycopg

try:
    from psycopg_pool import ConnectionPool
except ImportError:  # pragma: no cover - optional fallback for minimal environments
    ConnectionPool = None

from .config import (
    DATABASE_URL,
    DB_DIR,
    DB_POOL_MAX_SIZE,
    DB_POOL_MIN_SIZE,
    ENV_MODE,
    QUERY_HEADER_RE,
    emit_log,
)

_POOL_LOCK = threading.Lock()
_POOL: Any = None


def _get_pool():
    global _POOL
    if ConnectionPool is None:
        return None
    if _POOL is not None:
        return _POOL
    with _POOL_LOCK:
        if _POOL is None:
            _POOL = ConnectionPool(
                conninfo=DATABASE_URL,
                min_size=DB_POOL_MIN_SIZE,
                max_size=DB_POOL_MAX_SIZE,
                timeout=5.0,
                max_lifetime=1800.0,
                kwargs={"connect_timeout": 5, "options": "-c statement_timeout=10000"},
                open=True,
            )
    return _POOL


def close_pool() -> None:
    global _POOL
    with _POOL_LOCK:
        if _POOL is not None:
            try:
                _POOL.close()
            finally:
                _POOL = None


@contextmanager
def get_conn():
    pool = _get_pool()
    if pool is not None:
        with pool.connection() as conn:
            yield conn
        return
    with psycopg.connect(DATABASE_URL, connect_timeout=5, options="-c statement_timeout=10000") as conn:
        yield conn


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


def classify_db_error(exc: Exception) -> tuple[bool, str]:
    """Map database exceptions to fixed static messages without exposing raw exception/stack text."""
    raw = str(exc) if exc else ""
    sqlstate = getattr(exc, "sqlstate", None)
    if "Ngay nop don" in raw:
        return True, "BUSINESS_RULE: Ngay nop don khong duoc truoc ngay cong bo diem."
    if "5 ngay lam viec" in raw:
        return (
            True,
            "BUSINESS_RULE: Qua thoi han 5 ngay lam viec ke tu ngay cong bo diem "
            "(khong tinh Thu 7, Chu nhat, ngay nghi le va lich nghi cua Truong).",
        )
    if "core_approval" in raw:
        return True, "BUSINESS_RULE: Ho so phai duoc phe duyet trong core_approval moi duoc hoan tat."
    if sqlstate == "23505" or isinstance(exc, psycopg.errors.UniqueViolation):
        return True, "Vi phạm ràng buộc duy nhất (UNIQUE): dữ liệu đã tồn tại."
    if sqlstate == "23503" or isinstance(exc, psycopg.errors.ForeignKeyViolation):
        return True, "Vi phạm khóa ngoại (FOREIGN KEY): dữ liệu tham chiếu không tồn tại."
    if sqlstate == "23514" or isinstance(exc, psycopg.errors.CheckViolation):
        return True, "Vi phạm ràng buộc kiểm tra (CHECK): giá trị không hợp lệ."
    if isinstance(exc, psycopg.errors.IntegrityError) or "BUSINESS_RULE:" in raw:
        return True, "Thao tác vi phạm ràng buộc toàn vẹn dữ liệu."
    return False, "Internal database error"


def db_error_response(
    exc: psycopg.Error,
    req_id: str,
    sql_preview: Optional[str] = None,
    extra: Optional[dict[str, Any]] = None,
) -> JSONResponse:
    is_client_err, safe_msg = classify_db_error(exc)
    if is_client_err:
        emit_log(
            "WARNING",
            "db_constraint_violation",
            request_id=req_id,
            sqlstate=getattr(exc, "sqlstate", None),
            error_type=type(exc).__name__,
        )
        body: dict[str, Any] = {"error": safe_msg, "detail": safe_msg, "request_id": req_id}
        if extra:
            body.update(extra)
        if sql_preview and ENV_MODE != "production":
            body["sql"] = sql_preview
        return JSONResponse(status_code=400, content=body)
    emit_log("ERROR", "db_error", request_id=req_id, error_type=type(exc).__name__)
    return JSONResponse(status_code=500, content={"error": "Internal database error", "request_id": req_id})

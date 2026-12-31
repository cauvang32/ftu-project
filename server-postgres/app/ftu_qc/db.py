"""PostgreSQL connection helpers, row serializers, query catalog parser, and error formatting."""

import datetime as dt
from decimal import Decimal
from typing import Any, Optional

from fastapi.responses import JSONResponse
import psycopg

from .config import DATABASE_URL, DB_DIR, ENV_MODE, QUERY_HEADER_RE, emit_log


def get_conn():
    return psycopg.connect(DATABASE_URL, connect_timeout=5, options="-c statement_timeout=10000")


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


def db_error_response(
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

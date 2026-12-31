"""Operational reports (OP-01..08) and survey query catalog (Q-01..06) routes."""

import time

from fastapi import APIRouter, HTTPException, Path as FastAPIPath, Response

from ..cache import CACHE
from ..config import QUERY_CODE_RE
from ..db import fetch_dicts, get_conn, is_migrated, parse_queries

router = APIRouter(tags=["queries"])


@router.get("/api/queries")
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


@router.get("/api/queries/{code}")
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

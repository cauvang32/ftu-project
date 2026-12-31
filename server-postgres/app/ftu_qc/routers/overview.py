"""Overview KPIs, live Mermaid ERD generation, deadline policies, and cross-system lookup routes."""

from typing import Optional

from fastapi import APIRouter, HTTPException, Query, Response

from ..cache import CACHE
from ..config import LOOKUP_CODE_RE
from ..db import fetch_dicts, get_conn
from ..deadlines import enrich_score_deadlines, load_policies_and_holidays, parse_as_of

router = APIRouter(tags=["overview"])


@router.get("/api/overview")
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


@router.get("/api/erd")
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


@router.get("/api/policies")
def get_policies(response: Response):
    cached = CACHE.get_json("policies")
    if cached is not None:
        response.headers["X-Cache"] = "HIT"
        return cached
    with get_conn() as conn, conn.cursor() as cur:
        policies, holidays = load_policies_and_holidays(cur)
        result = {"policies": policies, "holidays": holidays}
        CACHE.set_json("policies", result)
        response.headers["X-Cache"] = "MISS"
        return result


@router.get("/api/lookup")
def lookup(
    code: str = Query(min_length=1, max_length=64),
    as_of: Optional[str] = Query(default=None, max_length=10),
):
    code = code.strip()
    if not LOOKUP_CODE_RE.match(code):
        raise HTTPException(status_code=400, detail="Mã tra cứu chỉ được chứa chữ, số và ký tự . _ - (tối đa 64 ký tự).")
    as_of_dt = parse_as_of(as_of)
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
        policies, holidays = load_policies_and_holidays(cur)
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
        scores = enrich_score_deadlines(fetch_dicts(cur), grade_policy, holidays, as_of_dt)
        return {
            "as_of": as_of_dt.isoformat(),
            "deadline_policy": grade_policy,
            "holidays": holidays,
            "person": person,
            "identifiers": idents,
            "scores": scores,
        }

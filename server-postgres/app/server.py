import datetime as dt
import os
import re
import time
import uuid
from decimal import Decimal
from pathlib import Path
from typing import Any, Optional

import psycopg
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel

REFERENCE_DATE = dt.date(2026, 12, 26)
DATABASE_URL = os.environ.get("DATABASE_URL", "postgresql://ftu_qc:ftu_qc_secret_change_me@db:5432/ftu_qc")
DB_DIR = Path(os.environ.get("DB_DIR", str(Path(__file__).resolve().parent.parent / "db")))
STATIC_INDEX = Path(__file__).resolve().parent / "static" / "index.html"

QUERY_HEADER_RE = re.compile(r"^-- === QUERY:\s*([^|]+)\|\s*([^|]+)\|\s*(\w+)\s*===$", re.MULTILINE)

app = FastAPI(
    title="FTU · Phòng Quản lý chất lượng và Tuân thủ (TINE313)",
    description="API chuẩn 3NF cho Phòng Quản lý chất lượng và Tuân thủ (FTU) — PostgreSQL + FastAPI",
    version="1.0.0",
)


class AppealCreate(BaseModel):
    score_id: int
    reason: str = "Đề nghị phúc khảo điểm bài thi kết thúc học phần"
    submitted_date: str = "2026-12-26"


class ApproveRequest(BaseModel):
    regraded_score: Optional[float] = None
    comment: str = "Khoa đã chấm lại & Phòng QLCL&TT phê duyệt"


def get_conn():
    return psycopg.connect(DATABASE_URL)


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


@app.get("/api/health")
def health():
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT version()")
            ver = cur.fetchone()[0].split(" on ")[0]
        return {
            "status": "ok",
            "engine": "postgres",
            "engine_label": f"{ver} · Docker Server",
            "migrated": is_migrated(conn),
        }


@app.get("/api/overview")
def overview():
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
        return {
            "table_count": tbl_cnt,
            "request_count": req_cnt,
            "overdue_count": ov_cnt,
            "evidence_count": ev_cnt,
            "by_status": by_status,
            "by_type": by_type,
        }


@app.get("/api/erd")
def erd():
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
        return {"mermaid": "\n".join(lines)}


@app.get("/api/lookup")
def lookup(code: str):
    code = code.strip()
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
        scores = fetch_dicts(cur)
        for s in scores:
            pub = dt.date.fromisoformat(s["published_at"])
            deadline = add_working_days(pub, 5)
            s["eligible"] = REFERENCE_DATE <= deadline
            s["deadline"] = deadline.isoformat()
            s["already_appealed"] = bool(s["already_appealed"])
        return {"person": person, "identifiers": idents, "scores": scores}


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
def create_appeal(body: AppealCreate):
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT s.student_id, cs.term FROM ug_exam_score s
               JOIN ug_class_section cs ON cs.section_id = s.section_id
               WHERE s.score_id = %s""",
            (body.score_id,),
        )
        sc = cur.fetchone()
        if not sc:
            raise HTTPException(status_code=404, detail=f"Không tìm thấy score_id={body.score_id}")
        student_id, term = sc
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
            return {"request_id": rid, "appeal_id": aid}
        except psycopg.Error as e:
            conn.rollback()
            return JSONResponse(status_code=400, content={"error": str(e).splitlines()[0], "sql": sql_preview})


@app.post("/api/requests/{request_id}/forward")
def forward_request(request_id: int):
    with get_conn() as conn, conn.cursor() as cur:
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
        return {"message": f"Đã chuyển hồ sơ #{request_id} sang Khoa (unit_id={target_unit}) qua Zamora."}


@app.post("/api/requests/{request_id}/complete")
def complete_request(request_id: int):
    sql_preview = f"UPDATE fact_request SET status = 'completed', closed_at = NOW() WHERE request_id = {request_id};"
    with get_conn() as conn, conn.cursor() as cur:
        try:
            cur.execute("UPDATE fact_request SET status = 'completed', closed_at = NOW() WHERE request_id = %s", (request_id,))
            conn.commit()
            return {"message": f"Đã hoàn tất hồ sơ #{request_id}."}
        except psycopg.Error as e:
            conn.rollback()
            return JSONResponse(status_code=400, content={"error": str(e).splitlines()[0], "sql": sql_preview})


@app.post("/api/requests/{request_id}/approve")
def approve_request(request_id: int, body: ApproveRequest):
    with get_conn() as conn, conn.cursor() as cur:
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
            return {"message": f"Đã phê duyệt, cập nhật điểm ({body.regraded_score}) và hoàn tất hồ sơ #{request_id}."}
        except psycopg.Error as e:
            conn.rollback()
            return JSONResponse(status_code=400, content={"error": str(e).splitlines()[0]})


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
def list_queries():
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
        return {"queries": items, "migrated": mig}


@app.get("/api/queries/{code}")
def run_query(code: str):
    queries = parse_queries()
    match = next((q for q in queries if q["code"] == code), None)
    if not match:
        raise HTTPException(status_code=404, detail=f"Không có truy vấn {code}")
    with get_conn() as conn, conn.cursor() as cur:
        if match["requires_migration"] and not is_migrated(conn):
            raise HTTPException(status_code=400, detail=f"Truy vấn {code} yêu cầu chạy Migration Mảng 5 trước.")
        t1 = time.perf_counter()
        cur.execute(match["sql"])
        rows = fetch_dicts(cur)
        ms = round((time.perf_counter() - t1) * 1000, 2)
        return {
            "code": match["code"],
            "title": match["title"],
            "sql": match["sql"],
            "row_count": len(rows),
            "elapsed_ms": ms,
            "rows": rows,
        }


@app.get("/api/migration")
def get_migration():
    sql = (DB_DIR / "migrations" / "migration_001_complaints.sql").read_text(encoding="utf-8").strip()
    with get_conn() as conn:
        return {"migrated": is_migrated(conn), "sql": sql}


@app.post("/api/migrate")
def apply_migration():
    sql = (DB_DIR / "migrations" / "migration_001_complaints.sql").read_text(encoding="utf-8")
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(sql)
        conn.commit()
    return {"message": "Đã áp dụng thành công migration_001_complaints.sql (Mảng 5)."}


@app.post("/api/tests")
def run_tests():
    t0 = time.perf_counter()
    cases = []

    def rec(group: str, name: str, ok: bool, detail: str):
        cases.append({"group": group, "name": name, "ok": ok, "detail": detail})

    schema_name = f"test_sandbox_{uuid.uuid4().hex[:8]}"
    queries = parse_queries()
    mig_sql = (DB_DIR / "migrations" / "migration_001_complaints.sql").read_text(encoding="utf-8")

    with get_conn() as conn:
        try:
            with conn.cursor() as cur:
                cur.execute(f"CREATE SCHEMA {schema_name}")
                cur.execute(f"SET search_path TO {schema_name}")
                for fname in ("01_core.sql", "02_external.sql", "03_qc_schema.sql", "04_triggers_views.sql", "05_seed.sql"):
                    cur.execute((DB_DIR / fname).read_text(encoding="utf-8"))
                conn.commit()

                # 1. 4 Negative Tests (using SAVEPOINT so sandbox stays healthy)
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
                for grp, label, sql in neg:
                    cur.execute("SAVEPOINT sp_neg")
                    try:
                        cur.execute(sql)
                        cur.execute("ROLLBACK TO SAVEPOINT sp_neg")
                        rec(grp, label, False, "Không chặn được thao tác vi phạm!")
                    except psycopg.Error as e:
                        cur.execute("ROLLBACK TO SAVEPOINT sp_neg")
                        rec(grp, label, True, str(e).splitlines()[0])
                conn.commit()

                # 2. 13 Core Queries Pre-Migration
                for q in queries:
                    if q["requires_migration"]:
                        continue
                    cur.execute(q["sql"])
                    rows = cur.fetchall()
                    rec("Pre-Migration (13)", f"{q['code']} — {q['title']}", len(rows) > 0, f"{len(rows)} dòng")

                # 3. Migration Mảng 5
                cur.execute(mig_sql)
                conn.commit()
                cur.execute(
                    """SELECT COUNT(*) FROM information_schema.columns
                       WHERE table_schema = %s AND table_name = 'qc_unit_coordination' AND column_name = 'is_confidential'""",
                    (schema_name,),
                )
                has_col = cur.fetchone()[0] == 1
                rec("Migration Mảng 5", "Áp dụng migration_001_complaints.sql", has_col, "Đã thêm qc_complaint + is_confidential (NULL)")

                # 4. 14 Queries Post-Migration
                for q in queries:
                    cur.execute(q["sql"])
                    rows = cur.fetchall()
                    rec("Post-Migration (14)", f"{q['code']} — {q['title']}", len(rows) > 0, f"{len(rows)} dòng")
        finally:
            conn.rollback()
            with conn.cursor() as cur:
                cur.execute("SET search_path TO public")
                cur.execute(f"DROP SCHEMA IF EXISTS {schema_name} CASCADE")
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
            DROP VIEW IF EXISTS vw_overdue_coordination, vw_request_tracker CASCADE;
            DROP TABLE IF EXISTS
                qc_complaint, qc_audit_log, qc_unit_coordination, qc_internal_audit,
                qc_legal_review, qc_evidence_criterion, qc_evidence,
                qc_accreditation_criterion, qc_diploma_verification, qc_grade_appeal,
                core_approval, fact_request, ug_diploma, ug_exam_score,
                ug_class_section, ug_course, ug_program, core_identifier,
                core_person, core_term, core_unit CASCADE;
            DROP FUNCTION IF EXISTS fn_add_working_days(DATE, INTEGER) CASCADE;
            """
        )
        for fname in ("01_core.sql", "02_external.sql", "03_qc_schema.sql", "04_triggers_views.sql", "05_seed.sql"):
            cur.execute((DB_DIR / fname).read_text(encoding="utf-8"))
        conn.commit()
    return {"message": "Đã reset CSDL PostgreSQL demo về trạng thái sạch ban đầu."}

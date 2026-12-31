"""System administration routes: Domain 5 migration, 40-case sandbox self-test, and DB reset."""

import time
import uuid

from fastapi import APIRouter
import psycopg
from psycopg import sql as pg_sql

from ..cache import CACHE
from ..config import DB_DIR
from ..db import classify_db_error, get_conn, is_migrated, parse_queries
from ..deadlines import compute_deadline_breakdown, load_policies_and_holidays

router = APIRouter(tags=["admin"])


@router.get("/api/migration")
def get_migration():
    sql_text = (DB_DIR / "migrations" / "migration_001_complaints.sql").read_text(encoding="utf-8").strip()
    with get_conn() as conn:
        return {"migrated": is_migrated(conn), "sql": sql_text}


@router.post("/api/migrate")
def apply_migration():
    sql_text = (DB_DIR / "migrations" / "migration_001_complaints.sql").read_text(encoding="utf-8")
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute(sql_text)
        conn.commit()
    CACHE.invalidate()
    return {"message": "Đã áp dụng thành công migration_001_complaints.sql (Mảng 5)."}


@router.post("/api/tests")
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
                        rec(grp, label, True, classify_db_error(e)[1])
                conn.commit()

                # Deadline Policy Engine tests (T-01..T-06)
                policies_sb, holidays_sb = load_policies_and_holidays(cur)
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
                    rec("Deadline Policy (T-01..T-06)", "T-01a: Cuối tuần (2026-12-23 -> hạn 2026-12-30, nộp 2026-12-30 hợp lệ)", False, classify_db_error(e)[1])
                finally:
                    cur.execute("ROLLBACK TO SAVEPOINT sp_t01a")

                # T-01b: Weekend window expired (2026-12-31 blocked)
                cur.execute("SAVEPOINT sp_t01b")
                try:
                    cur.execute("INSERT INTO fact_request(request_id, person_id, unit_id, assignee_id, term, type, status) VALUES (912, 1, 1, 8, '20261', 'grade_appeal', 'received')")
                    cur.execute("INSERT INTO qc_grade_appeal(request_id, score_id, reason, submitted_date) VALUES (912, 1, 'T-01b', DATE '2026-12-31')")
                    rec("Deadline Policy (T-01..T-06)", "T-01b: Cuối tuần (2026-12-23 -> nộp 2026-12-31 bị chặn)", False, "Không chặn đơn quá hạn 2026-12-31")
                except psycopg.Error as e:
                    rec("Deadline Policy (T-01..T-06)", "T-01b: Cuối tuần (2026-12-23 -> nộp 2026-12-31 bị chặn)", True, classify_db_error(e)[1])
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
                    rec("Deadline Policy (T-01..T-06)", "T-02a: Xuyên Tết Dương lịch (2026-12-29 -> hạn 2027-01-06, nộp 2027-01-06 hợp lệ)", False, classify_db_error(e)[1])
                finally:
                    cur.execute("ROLLBACK TO SAVEPOINT sp_t02a")

                # T-02b: Holiday crossing expired (2027-01-07 blocked)
                cur.execute("SAVEPOINT sp_t02b")
                try:
                    cur.execute("INSERT INTO fact_request(request_id, person_id, unit_id, assignee_id, term, type, status) VALUES (914, 1, 1, 8, '20261', 'grade_appeal', 'received')")
                    cur.execute("INSERT INTO qc_grade_appeal(request_id, score_id, reason, submitted_date) VALUES (914, 8, 'T-02b', DATE '2027-01-07')")
                    rec("Deadline Policy (T-01..T-06)", "T-02b: Xuyên Tết Dương lịch (2026-12-29 -> nộp 2027-01-07 bị chặn)", False, "Không chặn đơn quá hạn 2027-01-07")
                except psycopg.Error as e:
                    rec("Deadline Policy (T-01..T-06)", "T-02b: Xuyên Tết Dương lịch (2026-12-29 -> nộp 2027-01-07 bị chặn)", True, classify_db_error(e)[1])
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
                    _, safe_reason = classify_db_error(e)
                    rec("Deadline Policy (T-01..T-06)", "T-05: Nộp đơn trước ngày công bố (2026-12-20 < 2026-12-23)", "BUSINESS_RULE" in safe_reason, safe_reason)
                finally:
                    cur.execute("ROLLBACK TO SAVEPOINT sp_t05")

                # T-06: core_holiday CHECK integrity
                cur.execute("SAVEPOINT sp_t06")
                try:
                    cur.execute("INSERT INTO core_holiday(holiday_date, holiday_name, calendar_type, is_working_day) VALUES (DATE '2027-04-30', 'Invalid Holiday', 'public_holiday', TRUE)")
                    rec("Deadline Policy (T-01..T-06)", "T-06: CHECK core_holiday (public_holiday + is_working_day=TRUE)", False, "Không chặn dữ liệu sai!")
                except psycopg.Error as e:
                    rec("Deadline Policy (T-01..T-06)", "T-06: CHECK core_holiday (public_holiday + is_working_day=TRUE)", True, classify_db_error(e)[1])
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


@router.post("/api/reset")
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

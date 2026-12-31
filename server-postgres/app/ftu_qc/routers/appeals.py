"""Staff grade appeal intake, approval workflow, coordination forwarding, and audit log routes."""

import datetime as dt
import uuid

from fastapi import APIRouter, HTTPException, Path as FastAPIPath, Query, Request
import psycopg

from ..cache import CACHE
from ..db import db_error_response, fetch_dicts, get_conn
from ..deadlines import compute_deadline_breakdown, load_policies_and_holidays
from ..schemas import AppealCreate, ApproveRequest

router = APIRouter(tags=["appeals"])


@router.get("/api/appeals")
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


@router.post("/api/appeals")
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
        policies, holidays = load_policies_and_holidays(cur)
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
            return db_error_response(e, req_id, sql_preview, extra=extra)


@router.post("/api/requests/{request_id}/forward")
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


@router.post("/api/requests/{request_id}/complete")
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
            return db_error_response(e, req_id, sql_preview)


@router.post("/api/requests/{request_id}/approve")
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
            return db_error_response(e, req_id)


@router.get("/api/audit")
def list_audit(
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0, le=100000),
):
    with get_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM qc_audit_log")
        total = int(cur.fetchone()[0])
        cur.execute(
            """SELECT l.log_id, l.table_name, l.record_id, l.action,
                      l.old_value, l.new_value, p.full_name AS changed_by_name, l.changed_at
               FROM qc_audit_log l
               LEFT JOIN core_person p ON p.person_id = l.changed_by
               ORDER BY l.log_id DESC
               LIMIT %s OFFSET %s""",
            (limit, offset),
        )
        return {"rows": fetch_dicts(cur), "total": total, "limit": limit, "offset": offset}

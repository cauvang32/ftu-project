"""Student self-service portal routes (scores, appeal submission, diplomas, and complaints)."""

import datetime as dt
from typing import Optional
import uuid

from fastapi import APIRouter, HTTPException, Query, Request
import psycopg

from ..cache import CACHE
from ..config import LOOKUP_CODE_RE
from ..db import db_error_response, fetch_dicts, get_conn, is_migrated
from ..deadlines import compute_deadline_breakdown, enrich_score_deadlines, load_policies_and_holidays, parse_as_of
from ..schemas import AppealCreate, StudentComplaintCreate

router = APIRouter(tags=["student"])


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


@router.get("/api/student/me")
def student_portal_me(
    request: Request,
    code: Optional[str] = Query(default=None, max_length=64),
    as_of: Optional[str] = Query(default=None, max_length=10),
):
    as_of_dt = parse_as_of(as_of)
    with get_conn() as conn, conn.cursor() as cur:
        person, resolved_code = _resolve_student(cur, request, code)
        pid = person["person_id"]
        mig = is_migrated(conn)
        cur.execute("SELECT system_name, external_code FROM core_identifier WHERE person_id = %s ORDER BY system_name", (pid,))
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
            (pid,),
        )
        scores = enrich_score_deadlines(fetch_dicts(cur), grade_policy, holidays, as_of_dt)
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


@router.post("/api/student/appeals")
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


@router.post("/api/student/complaints")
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
            return db_error_response(e, req_id)

#!/usr/bin/env python3
"""
FTU · Phòng Quản lý chất lượng và Tuân thủ (TINE313)
Bản 1: Chạy trực tiếp trên macOS x86_64 / Linux / Windows bằng 1 file Python duy nhất (SQLite 3 + Python Stdlib).

Chức năng:
  - Không phụ thuộc thư viện ngoài (0 pip packages, 0 CDN).
  - Tự tạo & nạp CSDL SQLite chuẩn 3NF (20 bảng gốc + 4 Index + 4 Trigger + 2 View + dữ liệu mẫu FTU).
  - Giao diện Web 4 tab tại http://127.0.0.1:8313.
  - Chế độ --test chạy 32 ca kiểm thử tự động trong DB tạm độc lập.
  - Chế độ --erd xuất sơ đồ Mermaid erDiagram đọc trực tiếp từ SQLite metadata.
  - Chế độ --export-ddl <dir> xuất trọn bộ file SQLite .sql phục vụ nộp báo cáo.

ISO/IEC 27001:2022 & ISO/IEC 25010:2023 Security & Quality Hardening:
  - Security headers (CSP, X-Frame-Options: DENY, X-Content-Type-Options: nosniff,
    Referrer-Policy, Permissions-Policy, COOP, CORP, no-store on /api/*, X-Request-ID).
  - Server version banner suppressed (Server: FTU-QC).
  - 64 KB request body limit (HTTP 413), strict JSON & regex/range input validation,
    SQLite WAL + busy_timeout, and sanitized 500 responses with request_id.
"""

import argparse
import datetime as dt
import http.server
import json
import os
import re
import socketserver
import sqlite3
import sys
import tempfile
import threading
import time
import urllib.parse
import uuid
import webbrowser
from pathlib import Path

REFERENCE_DATE = "2026-12-26"
MAX_BODY_BYTES = 65536
LOOKUP_CODE_RE = re.compile(r"\A[A-Za-z0-9._-]{1,64}\Z")
QUERY_CODE_RE = re.compile(r"\A(OP|Q)-\d{2}\Z")
REQUEST_ID_RE = re.compile(r"\A[A-Za-z0-9_-]{8,64}\Z")
PROBE_PATH_RE = re.compile(r"(^/(\.env|\.git|wp-admin|wp-login|wp-content|xmlrpc\.php|phpinfo|phpmyadmin|adminer)|(\.(sql|bak|old|orig|swp))$)", re.IGNORECASE)
DB_LOCK = threading.Lock()
BASE_DIR = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
DEFAULT_DB = BASE_DIR / "ftu_qc_standalone.db"

SQL_CORE = r"""
CREATE TABLE core_unit (
    unit_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    unit_code TEXT NOT NULL UNIQUE,
    unit_name TEXT NOT NULL
);

CREATE TABLE core_term (
    term     TEXT PRIMARY KEY,
    year     INTEGER NOT NULL,
    semester INTEGER NOT NULL CHECK (semester IN (1, 2, 3))
);

CREATE TABLE core_person (
    person_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    full_name   TEXT NOT NULL,
    birth_date  TEXT,
    email       TEXT UNIQUE,
    person_role TEXT NOT NULL CHECK (person_role IN ('student', 'lecturer', 'staff', 'external'))
);

CREATE TABLE core_identifier (
    identifier_id INTEGER PRIMARY KEY AUTOINCREMENT,
    person_id     INTEGER NOT NULL REFERENCES core_person(person_id),
    system_name   TEXT NOT NULL CHECK (system_name IN ('Edusoft', 'Zamora', 'HRM', 'AIS', 'FTUGate')),
    external_code TEXT NOT NULL,
    UNIQUE (system_name, external_code)
);

CREATE TABLE fact_request (
    request_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    person_id       INTEGER NOT NULL REFERENCES core_person(person_id),
    unit_id         INTEGER NOT NULL REFERENCES core_unit(unit_id),
    assignee_id     INTEGER REFERENCES core_person(person_id),
    term            TEXT REFERENCES core_term(term),
    type            TEXT NOT NULL CHECK (length(trim(type)) > 0),
    status          TEXT NOT NULL CHECK (status IN ('received', 'processing', 'need_info', 'forwarded', 'completed')),
    retention_years INTEGER NOT NULL DEFAULT 5 CHECK (retention_years >= 1),
    opened_at       TEXT NOT NULL DEFAULT (datetime('now')),
    closed_at       TEXT
);

CREATE TABLE core_approval (
    approval_id INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id  INTEGER NOT NULL REFERENCES fact_request(request_id),
    unit_id     INTEGER NOT NULL REFERENCES core_unit(unit_id),
    approver_id INTEGER NOT NULL REFERENCES core_person(person_id),
    decision    TEXT NOT NULL CHECK (decision IN ('approved', 'rejected', 'need_info')),
    comment     TEXT,
    decided_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE core_holiday (
    holiday_date   TEXT PRIMARY KEY,
    holiday_name   TEXT NOT NULL,
    calendar_type  TEXT NOT NULL CHECK (calendar_type IN ('public_holiday', 'university_break', 'compensatory_workday')),
    is_working_day INTEGER NOT NULL DEFAULT 0 CHECK (is_working_day IN (0, 1)),
    note           TEXT,
    CHECK ((calendar_type = 'compensatory_workday' AND is_working_day = 1) OR (calendar_type != 'compensatory_workday' AND is_working_day = 0))
);

CREATE TABLE core_deadline_policy (
    policy_code               TEXT PRIMARY KEY,
    unit_id                   INTEGER NOT NULL REFERENCES core_unit(unit_id),
    duration_days             INTEGER NOT NULL CHECK (duration_days > 0),
    counting_mode             TEXT NOT NULL CHECK (counting_mode IN ('working_days', 'calendar_days')),
    exclude_weekends          INTEGER NOT NULL CHECK (exclude_weekends IN (0, 1)),
    exclude_public_holidays   INTEGER NOT NULL CHECK (exclude_public_holidays IN (0, 1)),
    exclude_university_breaks INTEGER NOT NULL CHECK (exclude_university_breaks IN (0, 1)),
    include_start_date        INTEGER NOT NULL DEFAULT 0 CHECK (include_start_date IN (0, 1)),
    policy_summary            TEXT NOT NULL,
    legal_basis               TEXT
);

CREATE INDEX ix_core_holiday_type ON core_holiday(calendar_type, is_working_day);
"""

SQL_EXTERNAL = r"""
CREATE TABLE ug_program (
    program_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    program_code TEXT NOT NULL UNIQUE,
    program_name TEXT NOT NULL,
    faculty_id   INTEGER NOT NULL REFERENCES core_unit(unit_id)
);

CREATE TABLE ug_course (
    course_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    course_code TEXT NOT NULL UNIQUE,
    course_name TEXT NOT NULL,
    credits     INTEGER NOT NULL CHECK (credits > 0),
    faculty_id  INTEGER NOT NULL REFERENCES core_unit(unit_id)
);

CREATE TABLE ug_class_section (
    section_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    section_code TEXT NOT NULL UNIQUE,
    course_id    INTEGER NOT NULL REFERENCES ug_course(course_id),
    term         TEXT NOT NULL REFERENCES core_term(term),
    lecturer_id  INTEGER NOT NULL REFERENCES core_person(person_id)
);

CREATE TABLE ug_exam_score (
    score_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    student_id     INTEGER NOT NULL REFERENCES core_person(person_id),
    section_id     INTEGER NOT NULL REFERENCES ug_class_section(section_id),
    exam_kind      TEXT NOT NULL CHECK (exam_kind IN ('final_exam', 'thesis')),
    original_grade REAL NOT NULL CHECK (original_grade BETWEEN 0 AND 10),
    published_at   TEXT NOT NULL,
    UNIQUE (student_id, section_id, exam_kind)
);

CREATE TABLE ug_diploma (
    diploma_id  INTEGER PRIMARY KEY AUTOINCREMENT,
    serial_no   TEXT NOT NULL UNIQUE,
    student_id  INTEGER NOT NULL REFERENCES core_person(person_id),
    program_id  INTEGER NOT NULL REFERENCES ug_program(program_id),
    grad_year   INTEGER NOT NULL CHECK (grad_year BETWEEN 1960 AND 2100),
    degree_type TEXT NOT NULL CHECK (degree_type IN ('bachelor', 'master', 'vstep_cert'))
);
"""

SQL_QC = r"""
CREATE TABLE qc_grade_appeal (
    appeal_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id     INTEGER NOT NULL UNIQUE REFERENCES fact_request(request_id),
    score_id       INTEGER NOT NULL UNIQUE REFERENCES ug_exam_score(score_id),
    reason         TEXT NOT NULL,
    regraded_score REAL CHECK (regraded_score IS NULL OR (regraded_score BETWEEN 0 AND 10)),
    reviewer_id    INTEGER REFERENCES core_person(person_id),
    submitted_date TEXT NOT NULL
);

CREATE TABLE qc_diploma_verification (
    verify_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id       INTEGER NOT NULL UNIQUE REFERENCES fact_request(request_id),
    requester_org    TEXT NOT NULL,
    submitted_serial TEXT NOT NULL,
    diploma_id       INTEGER REFERENCES ug_diploma(diploma_id),
    verify_result    TEXT NOT NULL CHECK (verify_result IN ('pending', 'valid', 'mismatch', 'not_found'))
);

CREATE TABLE qc_accreditation_criterion (
    criterion_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    standard_name  TEXT NOT NULL,
    program_id     INTEGER NOT NULL REFERENCES ug_program(program_id),
    criterion_code TEXT NOT NULL,
    description    TEXT NOT NULL,
    UNIQUE (standard_name, program_id, criterion_code)
);

CREATE TABLE qc_evidence (
    evidence_id   INTEGER PRIMARY KEY AUTOINCREMENT,
    evidence_code TEXT NOT NULL UNIQUE,
    title         TEXT NOT NULL,
    owner_unit_id INTEGER NOT NULL REFERENCES core_unit(unit_id),
    issue_date    TEXT NOT NULL,
    file_uri      TEXT NOT NULL
);

CREATE TABLE qc_evidence_criterion (
    evidence_id  INTEGER NOT NULL REFERENCES qc_evidence(evidence_id),
    criterion_id INTEGER NOT NULL REFERENCES qc_accreditation_criterion(criterion_id),
    mapped_by    INTEGER NOT NULL REFERENCES core_person(person_id),
    mapped_at    TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (evidence_id, criterion_id)
);

CREATE TABLE qc_legal_review (
    review_id         INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id        INTEGER NOT NULL UNIQUE REFERENCES fact_request(request_id),
    source_unit_id    INTEGER NOT NULL REFERENCES core_unit(unit_id),
    doc_type          TEXT NOT NULL CHECK (doc_type IN ('regulation', 'contract', 'decision', 'mou')),
    doc_title         TEXT NOT NULL,
    compliance_status TEXT NOT NULL CHECK (compliance_status IN ('pending', 'compliant', 'revision_required', 'rejected'))
);

CREATE TABLE qc_internal_audit (
    audit_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id      INTEGER NOT NULL UNIQUE REFERENCES fact_request(request_id),
    target_unit_id  INTEGER NOT NULL REFERENCES core_unit(unit_id),
    audit_scope     TEXT NOT NULL,
    finding_level   TEXT NOT NULL CHECK (finding_level IN ('none', 'minor', 'major', 'critical')),
    conclusion_text TEXT NOT NULL,
    zamora_doc_no   TEXT
);

CREATE TABLE qc_unit_coordination (
    coord_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id      INTEGER NOT NULL REFERENCES fact_request(request_id),
    target_unit_id  INTEGER NOT NULL REFERENCES core_unit(unit_id),
    task_summary    TEXT NOT NULL,
    due_date        TEXT NOT NULL,
    responded_at    TEXT,
    reminder_count  INTEGER NOT NULL DEFAULT 0 CHECK (reminder_count >= 0),
    handoff_channel TEXT NOT NULL CHECK (handoff_channel IN ('Zamora', 'Hardcopy', 'Zamora+Hardcopy', 'System', 'Email'))
);

CREATE TABLE qc_audit_log (
    log_id     INTEGER PRIMARY KEY AUTOINCREMENT,
    table_name TEXT NOT NULL,
    record_id  INTEGER NOT NULL,
    action     TEXT NOT NULL,
    old_value  TEXT,
    new_value  TEXT,
    changed_by INTEGER REFERENCES core_person(person_id),
    changed_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX ix_fact_req_person_term ON fact_request(person_id, term);
CREATE INDEX ix_fact_req_status_type ON fact_request(status, type);
CREATE INDEX ix_coord_due            ON qc_unit_coordination(responded_at, due_date);
CREATE INDEX ix_ev_crit_criterion    ON qc_evidence_criterion(criterion_id);
"""

SQL_TRIGGERS_VIEWS = r"""
CREATE VIEW vw_exam_score_deadlines AS
WITH RECURSIVE walk(
    score_id, student_id, section_id, published_at,
    policy_code, duration_days, counting_mode,
    exclude_weekends, exclude_public_holidays, exclude_university_breaks,
    policy_summary, legal_basis,
    cur_date, counted, step
) AS (
    SELECT
        s.score_id,
        s.student_id,
        s.section_id,
        s.published_at,
        p.policy_code,
        p.duration_days,
        p.counting_mode,
        p.exclude_weekends,
        p.exclude_public_holidays,
        p.exclude_university_breaks,
        p.policy_summary,
        p.legal_basis,
        CASE WHEN p.include_start_date = 1 THEN s.published_at ELSE date(s.published_at, '+1 day') END AS cur_date,
        CASE
            WHEN p.counting_mode = 'calendar_days' THEN 1
            WHEN EXISTS (
                SELECT 1 FROM core_holiday h
                WHERE h.holiday_date = (CASE WHEN p.include_start_date = 1 THEN s.published_at ELSE date(s.published_at, '+1 day') END)
                  AND h.calendar_type = 'compensatory_workday' AND h.is_working_day = 1
            ) THEN 1
            WHEN p.exclude_public_holidays = 1 AND EXISTS (
                SELECT 1 FROM core_holiday h
                WHERE h.holiday_date = (CASE WHEN p.include_start_date = 1 THEN s.published_at ELSE date(s.published_at, '+1 day') END)
                  AND h.calendar_type = 'public_holiday'
            ) THEN 0
            WHEN p.exclude_university_breaks = 1 AND EXISTS (
                SELECT 1 FROM core_holiday h
                WHERE h.holiday_date = (CASE WHEN p.include_start_date = 1 THEN s.published_at ELSE date(s.published_at, '+1 day') END)
                  AND h.calendar_type = 'university_break'
            ) THEN 0
            WHEN p.exclude_weekends = 1 AND strftime('%w', CASE WHEN p.include_start_date = 1 THEN s.published_at ELSE date(s.published_at, '+1 day') END) IN ('0', '6') THEN 0
            ELSE 1
        END AS counted,
        1 AS step
    FROM ug_exam_score s
    JOIN core_deadline_policy p ON p.policy_code = 'grade_appeal'
    UNION ALL
    SELECT
        w.score_id,
        w.student_id,
        w.section_id,
        w.published_at,
        w.policy_code,
        w.duration_days,
        w.counting_mode,
        w.exclude_weekends,
        w.exclude_public_holidays,
        w.exclude_university_breaks,
        w.policy_summary,
        w.legal_basis,
        date(w.cur_date, '+1 day') AS cur_date,
        w.counted + CASE
            WHEN w.counting_mode = 'calendar_days' THEN 1
            WHEN EXISTS (
                SELECT 1 FROM core_holiday h
                WHERE h.holiday_date = date(w.cur_date, '+1 day')
                  AND h.calendar_type = 'compensatory_workday' AND h.is_working_day = 1
            ) THEN 1
            WHEN w.exclude_public_holidays = 1 AND EXISTS (
                SELECT 1 FROM core_holiday h
                WHERE h.holiday_date = date(w.cur_date, '+1 day')
                  AND h.calendar_type = 'public_holiday'
            ) THEN 0
            WHEN w.exclude_university_breaks = 1 AND EXISTS (
                SELECT 1 FROM core_holiday h
                WHERE h.holiday_date = date(w.cur_date, '+1 day')
                  AND h.calendar_type = 'university_break'
            ) THEN 0
            WHEN w.exclude_weekends = 1 AND strftime('%w', date(w.cur_date, '+1 day')) IN ('0', '6') THEN 0
            ELSE 1
        END AS counted,
        w.step + 1 AS step
    FROM walk w
    WHERE w.counted < w.duration_days AND w.step < 120
)
SELECT
    score_id,
    student_id,
    section_id,
    published_at,
    policy_code,
    duration_days,
    counting_mode,
    policy_summary,
    legal_basis,
    cur_date AS deadline_date
FROM walk
WHERE counted = duration_days;

CREATE TRIGGER trg_appeal_5_working_days
BEFORE INSERT ON qc_grade_appeal
FOR EACH ROW
BEGIN
    SELECT CASE
        WHEN julianday(NEW.submitted_date) < julianday((SELECT published_at FROM vw_exam_score_deadlines WHERE score_id = NEW.score_id))
        THEN RAISE(ABORT, 'BUSINESS_RULE: Ngay nop don khong duoc truoc ngay cong bo diem')
        WHEN julianday(NEW.submitted_date) > julianday((SELECT deadline_date FROM vw_exam_score_deadlines WHERE score_id = NEW.score_id))
        THEN RAISE(ABORT, 'BUSINESS_RULE: Qua thoi han 5 ngay lam viec ke tu ngay cong bo diem (khong tinh Thu 7, Chu nhat, ngay nghi le va lich nghi cua Truong)')
    END;
END;

CREATE TRIGGER trg_block_complete_without_approval
BEFORE UPDATE OF status ON fact_request
FOR EACH ROW
WHEN NEW.status = 'completed'
BEGIN
    SELECT CASE
        WHEN NOT EXISTS (
            SELECT 1 FROM core_approval
            WHERE request_id = NEW.request_id AND decision = 'approved'
        )
        THEN RAISE(ABORT, 'BUSINESS_RULE: Ho so phai duoc phe duyet trong core_approval moi duoc hoan tat')
    END;
END;

CREATE TRIGGER trg_audit_request_status
AFTER UPDATE OF status ON fact_request
FOR EACH ROW
WHEN OLD.status != NEW.status
BEGIN
    INSERT INTO qc_audit_log(table_name, record_id, action, old_value, new_value, changed_by)
    VALUES ('fact_request', NEW.request_id, 'STATUS_CHANGE', OLD.status, NEW.status, NEW.assignee_id);
END;

CREATE TRIGGER trg_audit_appeal_regrade
AFTER UPDATE OF regraded_score ON qc_grade_appeal
FOR EACH ROW
WHEN COALESCE(CAST(OLD.regraded_score AS TEXT), 'NULL') != COALESCE(CAST(NEW.regraded_score AS TEXT), 'NULL')
BEGIN
    INSERT INTO qc_audit_log(table_name, record_id, action, old_value, new_value, changed_by)
    VALUES (
        'qc_grade_appeal',
        NEW.appeal_id,
        'REGRADE_UPDATE',
        COALESCE(CAST(OLD.regraded_score AS TEXT), 'NULL'),
        COALESCE(CAST(NEW.regraded_score AS TEXT), 'NULL'),
        NEW.reviewer_id
    );
END;

CREATE VIEW vw_request_tracker AS
SELECT
    r.request_id,
    r.type,
    r.status,
    r.term,
    u.unit_code,
    u.unit_name,
    p.full_name AS requester_name,
    a.full_name AS assignee_name,
    r.opened_at,
    r.closed_at,
    r.retention_years,
    (SELECT COUNT(*) FROM core_approval ap WHERE ap.request_id = r.request_id AND ap.decision = 'approved') AS approved_steps
FROM fact_request r
JOIN core_unit u ON u.unit_id = r.unit_id
JOIN core_person p ON p.person_id = r.person_id
LEFT JOIN core_person a ON a.person_id = r.assignee_id;

CREATE VIEW vw_overdue_coordination AS
SELECT
    c.coord_id,
    c.request_id,
    r.type AS request_type,
    r.status AS request_status,
    u.unit_code AS target_unit_code,
    u.unit_name AS target_unit_name,
    c.task_summary,
    c.due_date,
    CAST(julianday('2026-12-26') - julianday(c.due_date) AS INTEGER) AS days_overdue,
    c.reminder_count,
    c.handoff_channel
FROM qc_unit_coordination c
JOIN fact_request r ON r.request_id = c.request_id
JOIN core_unit u ON u.unit_id = c.target_unit_id
WHERE c.responded_at IS NULL
  AND c.due_date < '2026-12-26';
"""

SQL_SEED = r"""
INSERT INTO core_unit(unit_id, unit_code, unit_name) VALUES
  (1, 'QC',      'Phòng Quản lý chất lượng và Tuân thủ'),
  (2, 'UG',      'Phòng Quản lý Đào tạo'),
  (3, 'SA',      'Phòng Công tác Chính trị & Sinh viên'),
  (4, 'IT',      'Trung tâm Công nghệ Thông tin'),
  (5, 'FAC_FBF', 'Khoa Tài chính Ngân hàng'),
  (6, 'FAC_IB',  'Viện Kinh tế và Kinh doanh quốc tế'),
  (7, 'FIN',     'Phòng Kế hoạch - Tài chính');

INSERT INTO core_term(term, year, semester) VALUES
  ('20252', 2025, 2),
  ('20261', 2026, 1),
  ('20262', 2026, 2);

INSERT INTO core_holiday(holiday_date, holiday_name, calendar_type, is_working_day, note) VALUES
  ('2026-09-02', 'Quốc khánh 2/9',           'public_holiday', 0, 'Nghỉ lễ theo Bộ luật Lao động'),
  ('2027-01-01', 'Tết Dương lịch 2027',      'public_holiday', 0, 'Nghỉ lễ Quốc gia đầu năm dương lịch'),
  ('2027-02-06', 'Nghỉ Tết Nguyên đán 2027', 'public_holiday', 0, 'Lịch nghỉ Tết Âm lịch Đinh Mùi'),
  ('2027-02-07', 'Nghỉ Tết Nguyên đán 2027', 'public_holiday', 0, 'Lịch nghỉ Tết Âm lịch Đinh Mùi'),
  ('2027-02-08', 'Nghỉ Tết Nguyên đán 2027', 'public_holiday', 0, 'Lịch nghỉ Tết Âm lịch Đinh Mùi'),
  ('2027-02-09', 'Nghỉ Tết Nguyên đán 2027', 'public_holiday', 0, 'Lịch nghỉ Tết Âm lịch Đinh Mùi'),
  ('2027-02-10', 'Nghỉ Tết Nguyên đán 2027', 'public_holiday', 0, 'Lịch nghỉ Tết Âm lịch Đinh Mùi'),
  ('2027-02-11', 'Nghỉ Tết Nguyên đán 2027', 'public_holiday', 0, 'Lịch nghỉ Tết Âm lịch Đinh Mùi'),
  ('2027-02-12', 'Nghỉ Tết Nguyên đán 2027', 'public_holiday', 0, 'Lịch nghỉ Tết Âm lịch Đinh Mùi');

INSERT INTO core_deadline_policy(policy_code, unit_id, duration_days, counting_mode, exclude_weekends, exclude_public_holidays, exclude_university_breaks, include_start_date, policy_summary, legal_basis) VALUES
  ('grade_appeal',   1, 5,  'working_days',  1, 1, 1, 0, '5 ngày làm việc kể từ ngày công bố điểm (không tính Thứ 7, Chủ nhật, ngày nghỉ lễ Quốc gia và lịch nghỉ của Trường)', 'QĐ 1641/QĐ-ĐHNT'),
  ('diploma_verify', 1, 3,  'working_days',  1, 1, 1, 0, '3 ngày làm việc kể từ ngày tiếp nhận đủ hồ sơ xác minh văn bằng, chứng chỉ (không tính cuối tuần và ngày nghỉ lễ)',   'Quy trình Một cửa FTU'),
  ('legal_review',   1, 7,  'working_days',  1, 1, 1, 0, '7 ngày làm việc cho rà soát tính hợp hiến, hợp pháp quy chế, hợp đồng và MOU (không tính cuối tuần và ngày nghỉ lễ)',  'Quy chế Pháp chế FTU'),
  ('complaint',      1, 15, 'calendar_days', 0, 0, 0, 0, '15 ngày dương lịch kể từ ngày tiếp nhận đơn phản ánh, khiếu nại (tính liên tục cả Thứ 7, Chủ nhật và ngày lễ)',       'Luật Khiếu nại');

INSERT INTO core_person(person_id, full_name, birth_date, email, person_role) VALUES
  (1,  'Nguyễn Minh Anh',    '2005-03-14', '2311110001@ftu.edu.vn', 'student'),
  (2,  'Trần Đức Huy',       '2005-07-22', '2311110002@ftu.edu.vn', 'student'),
  (3,  'Lê Thảo Vy',         '2005-11-05', '2311110003@ftu.edu.vn', 'student'),
  (4,  'Phạm Gia Khánh',     '2004-09-19', '2211110015@ftu.edu.vn', 'student'),
  (5,  'TS. Lê Hoàng Long',  '1982-04-12', 'longlh@ftu.edu.vn',     'lecturer'),
  (6,  'PGS.TS Vũ Thu Hà',   '1978-08-25', 'havt@ftu.edu.vn',       'lecturer'),
  (7,  'ThS. Hoàng Quốc Nam','1988-01-30', 'namhq@ftu.edu.vn',      'lecturer'),
  (8,  'Nguyễn Ngọc Ánh',    '1990-06-18', 'anhnn.qc@ftu.edu.vn',   'staff'),
  (9,  'TS. Đặng Quốc Việt', '1981-12-03', 'vietdq.qc@ftu.edu.vn',  'staff'),
  (10, 'Trần Hải Hương',     '1993-02-11', 'huongth.qc@ftu.edu.vn', 'staff'),
  (11, 'Đại diện Vietcombank - Hội sở', '1990-01-01', 'hr.verify@vietcombank.com.vn', 'external'),
  (12, 'Đại diện KPMG Việt Nam',        '1990-01-01', 'talent@kpmg.com.vn',           'external');

INSERT INTO core_identifier(identifier_id, person_id, system_name, external_code) VALUES
  (1,  1,  'Edusoft', '2311110001'),
  (2,  1,  'FTUGate', 'SV-2311110001'),
  (3,  2,  'Edusoft', '2311110002'),
  (4,  2,  'FTUGate', 'SV-2311110002'),
  (5,  3,  'Edusoft', '2311110003'),
  (6,  4,  'Edusoft', '2211110015'),
  (7,  5,  'HRM',     'GV-FTU-045'),
  (8,  5,  'Edusoft', 'LEC_8045'),
  (9,  5,  'AIS',     'AIS_GV_045'),
  (10, 6,  'HRM',     'GV-FTU-019'),
  (11, 6,  'Edusoft', 'LEC_8019'),
  (12, 7,  'HRM',     'GV-FTU-088'),
  (13, 8,  'HRM',     'CB-QC-001'),
  (14, 8,  'Zamora',  'staff_qc_anhnn'),
  (15, 9,  'HRM',     'CB-QC-002'),
  (16, 9,  'Zamora',  'staff_qc_vietdq');

INSERT INTO ug_program(program_id, program_code, program_name, faculty_id) VALUES
  (1, 'IB-CLC',   'Kinh doanh quốc tế CLC (FIBAA)', 6),
  (2, 'FIN-STD',  'Tài chính - Ngân hàng chuẩn (MOET)', 5),
  (3, 'IE-FIBAA', 'Kinh tế quốc tế (FIBAA)', 6);

INSERT INTO ug_course(course_id, course_code, course_name, credits, faculty_id) VALUES
  (1, 'TINE313', 'Quản trị cơ sở dữ liệu', 3, 6),
  (2, 'TCHE302', 'Tài chính doanh nghiệp', 3, 5),
  (3, 'KTEE401', 'Kinh tế lượng ứng dụng', 3, 6),
  (4, 'KLTN499', 'Khóa luận tốt nghiệp', 9, 5);

INSERT INTO ug_class_section(section_id, section_code, course_id, term, lecturer_id) VALUES
  (1, 'TINE313.20261.01', 1, '20261', 5),
  (2, 'TCHE302.20261.01', 2, '20261', 6),
  (3, 'KTEE401.20261.02', 3, '20261', 5),
  (4, 'KLTN499.20261.01', 4, '20261', 7);

INSERT INTO ug_exam_score(score_id, student_id, section_id, exam_kind, original_grade, published_at) VALUES
  (1, 1, 1, 'final_exam', 7.25, '2026-12-23'),
  (2, 1, 2, 'final_exam', 6.50, '2026-12-01'),
  (3, 2, 1, 'final_exam', 6.00, '2026-12-21'),
  (4, 2, 2, 'final_exam', 5.75, '2026-12-22'),
  (5, 3, 3, 'final_exam', 7.00, '2026-12-23'),
  (6, 4, 4, 'thesis',     8.00, '2026-12-22'),
  (7, 3, 1, 'final_exam', 8.50, '2026-12-23'),
  (8, 1, 3, 'final_exam', 7.75, '2026-12-29');

INSERT INTO ug_diploma(diploma_id, serial_no, student_id, program_id, grad_year, degree_type) VALUES
  (1, 'FTU-2025-CN-00142',    4, 2, 2025, 'bachelor'),
  (2, 'FTU-2026-VSTEP-00881', 1, 1, 2026, 'vstep_cert');

INSERT INTO fact_request(request_id, person_id, unit_id, assignee_id, term, type, status, retention_years, opened_at, closed_at) VALUES
  (1, 2,  1, 8,  '20261', 'grade_appeal',     'completed',  5,  '2026-12-22 09:00:00', '2026-12-24 15:30:00'),
  (2, 2,  1, 8,  '20261', 'grade_appeal',     'forwarded',  5,  '2026-12-23 10:15:00', NULL),
  (3, 3,  1, 10, '20261', 'grade_appeal',     'received',   5,  '2026-12-24 14:20:00', NULL),
  (4, 11, 1, 8,  '20261', 'diploma_verify',   'completed',  10, '2026-12-18 08:45:00', '2026-12-20 16:00:00'),
  (5, 12, 1, 10, '20261', 'diploma_verify',   'need_info',  10, '2026-12-23 11:00:00', NULL),
  (6, 5,  1, 9,  '20261', 'legal_review',     'processing', 10, '2026-12-19 09:30:00', NULL),
  (7, 8,  1, 9,  '20261', 'legal_review',     'completed',  10, '2026-12-10 10:00:00', '2026-12-16 17:00:00'),
  (8, 9,  1, 9,  '20261', 'internal_audit',   'completed',  10, '2026-12-05 08:30:00', '2026-12-18 16:40:00'),
  (9, 9,  1, 8,  '20261', 'evidence_request', 'forwarded',  10, '2026-12-15 09:00:00', NULL);

INSERT INTO core_approval(approval_id, request_id, unit_id, approver_id, decision, comment, decided_at) VALUES
  (1, 1, 6, 5, 'approved', 'Hội đồng Khoa xác nhận cộng sót 0.75 điểm bài thi', '2026-12-24 11:00:00'),
  (2, 1, 1, 9, 'approved', 'Phòng QLCL&TT phê duyệt và phát hành Zamora sang QLĐT', '2026-12-24 15:25:00'),
  (3, 4, 1, 9, 'approved', 'Khớp sổ gốc bằng Cử nhân FTU-2025-CN-00142', '2026-12-20 15:50:00'),
  (4, 7, 1, 9, 'approved', 'Quy chế khảo thí sửa đổi phù hợp quy định hiện hành', '2026-12-16 16:50:00'),
  (5, 8, 1, 9, 'approved', 'Đã ban hành kết luận kiểm soát nội bộ KL-KTNB-2026/18', '2026-12-18 16:30:00');

INSERT INTO qc_grade_appeal(appeal_id, request_id, score_id, reason, regraded_score, reviewer_id, submitted_date) VALUES
  (1, 1, 3, 'Đề nghị kiểm tra lại phần cộng điểm câu 3 bài thi KTHP', 6.75, 5, '2026-12-22'),
  (2, 2, 4, 'Đề nghị phúc khảo điểm bài thi Tài chính doanh nghiệp', NULL, 6, '2026-12-23'),
  (3, 3, 5, 'Đề nghị xem xét lại điểm thực hành KTEE401', NULL, NULL, '2026-12-24');

INSERT INTO qc_diploma_verification(verify_id, request_id, requester_org, submitted_serial, diploma_id, verify_result) VALUES
  (1, 4, 'Ngân hàng Vietcombank - Hội sở', 'FTU-2025-CN-00142', 1, 'valid'),
  (2, 5, 'Công ty Kiểm toán KPMG Việt Nam', 'FTU-2024-CN-99999', NULL, 'not_found');

INSERT INTO qc_accreditation_criterion(criterion_id, standard_name, program_id, criterion_code, description) VALUES
  (1, 'FIBAA',     1, 'TC 1.1', 'Mục tiêu và chuẩn đầu ra chương trình IB-CLC'),
  (2, 'FIBAA',     1, 'TC 5.1', 'Hệ thống đảm bảo chất lượng nội bộ & khảo thí'),
  (3, 'FIBAA',     1, 'TC 4.2', 'Minh chứng hợp tác doanh nghiệp quốc tế'),
  (4, 'MOET_2016', 2, 'TC 1.1', 'Mục tiêu chương trình Tài chính - Ngân hàng'),
  (5, 'MOET_2016', 2, 'TC 5.2', 'Đánh giá kết quả học tập & phúc khảo công bằng'),
  (6, 'MOET_2016', 2, 'TC 8.3', 'Tỷ lệ sinh viên tốt nghiệp có việc làm sau 12 tháng'),
  (7, 'FIBAA',     3, 'TC 1.1', 'Mục tiêu và cấu trúc chương trình Kinh tế quốc tế');

INSERT INTO qc_evidence(evidence_id, evidence_code, title, owner_unit_id, issue_date, file_uri) VALUES
  (1, 'H1.01.01', 'Quyết định ban hành chuẩn đầu ra các CTĐT FTU 2025-2030', 2, '2025-09-01', 'https://drive.ftu.edu.vn/qc/H1.01.01.pdf'),
  (2, 'H5.01.02', 'Quy chế thi kết thúc học phần và phúc khảo điểm FTU',     1, '2025-10-15', 'https://drive.ftu.edu.vn/qc/H5.01.02.pdf'),
  (3, 'H2.03.04', 'Báo cáo tổng hợp kết quả lấy ý kiến phản hồi người học',   1, '2026-06-20', 'https://drive.ftu.edu.vn/qc/H2.03.04.pdf'),
  (4, 'H7.02.01', 'Danh mục đề tài NCKH và giảng viên hướng dẫn KLTN',        6, '2026-05-10', 'https://drive.ftu.edu.vn/qc/H7.02.01.pdf');

INSERT INTO qc_evidence_criterion(evidence_id, criterion_id, mapped_by, mapped_at) VALUES
  (1, 1, 8,  '2026-12-10 09:00:00'),
  (1, 4, 8,  '2026-12-10 09:05:00'),
  (1, 7, 8,  '2026-12-10 09:10:00'),
  (2, 2, 9,  '2026-12-11 10:00:00'),
  (2, 5, 9,  '2026-12-11 10:05:00'),
  (3, 2, 10, '2026-12-12 14:00:00'),
  (4, 1, 8,  '2026-12-12 15:00:00');

INSERT INTO qc_legal_review(review_id, request_id, source_unit_id, doc_type, doc_title, compliance_status) VALUES
  (1, 6, 6, 'mou',        'Dự thảo MOU hợp tác trao đổi sinh viên FTU - Kobe Univ', 'revision_required'),
  (2, 7, 2, 'regulation', 'Quy chế đánh giá kết quả học phần trình độ đại học',     'compliant');

INSERT INTO qc_internal_audit(audit_id, request_id, target_unit_id, audit_scope, finding_level, conclusion_text, zamora_doc_no) VALUES
  (1, 8, 5, 'Kiểm tra tuân thủ quy trình lưu trữ bài thi và biên bản chấm KTHP', 'minor', 'Hoàn tất khắc phục 2 điểm thiếu chữ ký nháy tại bìa túi bài thi', 'KL-KTNB-2026/18');

INSERT INTO qc_unit_coordination(coord_id, request_id, target_unit_id, task_summary, due_date, responded_at, reminder_count, handoff_channel) VALUES
  (1, 1, 2, 'Bàn giao điểm sau phúc khảo lên Edusoft',                        '2026-12-25', '2026-12-24 15:30:00', 0, 'Zamora+Hardcopy'),
  (2, 2, 5, 'Lập hội đồng chấm lại bài thi phúc khảo TCHE302',                '2026-12-20', NULL,                  2, 'Zamora'),
  (3, 6, 3, 'Bổ sung ý kiến pháp lý điều khoản hỗ trợ sinh viên quốc tế MOU',  '2026-12-22', NULL,                  1, 'Zamora'),
  (4, 9, 6, 'Cung cấp minh chứng hợp tác doanh nghiệp tiêu chí FIBAA TC 4.2', '2026-12-21', NULL,                  3, 'System'),
  (5, 7, 2, 'Hoàn tất rà soát quy chế đánh giá học phần',                     '2026-12-17', '2026-12-16 17:00:00', 0, 'Zamora');

INSERT INTO qc_audit_log(log_id, table_name, record_id, action, old_value, new_value, changed_by, changed_at) VALUES
  (1, 'qc_grade_appeal', 1, 'REGRADE_UPDATE', 'NULL', '6.75', 5, '2026-12-24 11:05:00');
"""

SQL_MIGRATION_001 = r"""
CREATE TABLE IF NOT EXISTS qc_complaint (
    complaint_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id      INTEGER NOT NULL UNIQUE REFERENCES fact_request(request_id),
    category        TEXT NOT NULL CHECK (category IN ('academic', 'tuition', 'conduct', 'administrative')),
    is_anonymous    INTEGER NOT NULL DEFAULT 0 CHECK (is_anonymous IN (0, 1)),
    accused_unit_id INTEGER REFERENCES core_unit(unit_id),
    summary         TEXT NOT NULL,
    resolution_due  TEXT NOT NULL
);

INSERT INTO fact_request(person_id, unit_id, assignee_id, term, type, status, retention_years, opened_at)
SELECT
    (SELECT MIN(person_id) FROM core_person WHERE person_role = 'student'),
    1,
    (SELECT MIN(person_id) FROM core_person WHERE person_role = 'staff'),
    '20261',
    'complaint',
    'processing',
    10,
    '2026-12-25 10:00:00'
WHERE NOT EXISTS (SELECT 1 FROM qc_complaint);

INSERT INTO qc_complaint(request_id, category, is_anonymous, accused_unit_id, summary, resolution_due)
SELECT
    (SELECT MAX(request_id) FROM fact_request WHERE type = 'complaint'),
    'academic',
    1,
    5,
    'Phản ánh chậm công bố lịch phúc khảo học kỳ 20261',
    '2027-01-10'
WHERE NOT EXISTS (SELECT 1 FROM qc_complaint);
"""

QUERIES = [
    (
        "OP-01",
        "Tiếp nhận & kiểm tra điều kiện 5 ngày làm việc đơn phúc khảo điểm",
        False,
        """SELECT a.appeal_id, r.request_id, i.external_code AS mssv, p.full_name,
       c.course_code, s.original_grade, s.published_at, a.submitted_date,
       CAST(julianday(a.submitted_date) - julianday(s.published_at) AS INTEGER) AS calendar_days,
       r.status,
       d.deadline_date,
       '5 ngày làm việc (trừ T7, CN, lễ)' AS counting_rule
FROM qc_grade_appeal a
JOIN fact_request r ON r.request_id = a.request_id
JOIN ug_exam_score s ON s.score_id = a.score_id
LEFT JOIN vw_exam_score_deadlines d ON d.score_id = s.score_id
JOIN ug_class_section cs ON cs.section_id = s.section_id
JOIN ug_course c ON c.course_id = cs.course_id
JOIN core_person p ON p.person_id = r.person_id
LEFT JOIN core_identifier i ON i.person_id = p.person_id AND i.system_name = 'Edusoft'
ORDER BY a.appeal_id;""",
    ),
    (
        "OP-02",
        "Phúc khảo đã hoàn tất, phê duyệt & bàn giao điểm mới sang QLĐT",
        False,
        """SELECT r.request_id, p.full_name AS student_name, c.course_code,
       s.original_grade, a.regraded_score,
       (SELECT COUNT(*) FROM core_approval ap WHERE ap.request_id = r.request_id AND ap.decision = 'approved') AS approvals,
       uc.handoff_channel, uc.responded_at
FROM fact_request r
JOIN qc_grade_appeal a ON a.request_id = r.request_id
JOIN ug_exam_score s ON s.score_id = a.score_id
JOIN ug_class_section cs ON cs.section_id = s.section_id
JOIN ug_course c ON c.course_id = cs.course_id
JOIN core_person p ON p.person_id = r.person_id
LEFT JOIN qc_unit_coordination uc ON uc.request_id = r.request_id
WHERE r.type = 'grade_appeal' AND r.status = 'completed'
ORDER BY r.request_id;""",
    ),
    (
        "OP-03",
        "Kho minh chứng kiểm định dùng chung N–N cho nhiều tiêu chí và CTĐT",
        False,
        """SELECT e.evidence_code, e.title, u.unit_code AS owner_unit,
       COUNT(ec.criterion_id) AS criterion_count,
       COUNT(DISTINCT pr.program_code) AS program_count,
       GROUP_CONCAT(pr.program_code || ':' || cr.criterion_code, ' | ') AS mapped_criteria
FROM qc_evidence e
JOIN core_unit u ON u.unit_id = e.owner_unit_id
LEFT JOIN qc_evidence_criterion ec ON ec.evidence_id = e.evidence_id
LEFT JOIN qc_accreditation_criterion cr ON cr.criterion_id = ec.criterion_id
LEFT JOIN ug_program pr ON pr.program_id = cr.program_id
GROUP BY e.evidence_id, e.evidence_code, e.title, u.unit_code
ORDER BY criterion_count DESC, e.evidence_code;""",
    ),
    (
        "OP-04",
        "Thống kê tỷ lệ phủ minh chứng theo từng CTĐT & bộ tiêu chuẩn",
        False,
        """SELECT pr.program_code, pr.program_name, cr.standard_name,
       COUNT(DISTINCT cr.criterion_id) AS total_criteria,
       COUNT(DISTINCT ec.criterion_id) AS covered_criteria,
       ROUND(100.0 * COUNT(DISTINCT ec.criterion_id) / COUNT(DISTINCT cr.criterion_id), 1) AS coverage_pct
FROM ug_program pr
JOIN qc_accreditation_criterion cr ON cr.program_id = pr.program_id
LEFT JOIN qc_evidence_criterion ec ON ec.criterion_id = cr.criterion_id
GROUP BY pr.program_id, pr.program_code, pr.program_name, cr.standard_name
ORDER BY coverage_pct ASC, pr.program_code;""",
    ),
    (
        "OP-05",
        "Xác minh văn bằng, chứng chỉ đối chiếu sổ gốc QLĐT",
        False,
        """SELECT v.verify_id, r.request_id, v.requester_org, v.submitted_serial,
       v.verify_result, d.serial_no AS official_serial,
       p.full_name AS graduate_name, pr.program_code, r.status
FROM qc_diploma_verification v
JOIN fact_request r ON r.request_id = v.request_id
LEFT JOIN ug_diploma d ON d.diploma_id = v.diploma_id
LEFT JOIN core_person p ON p.person_id = d.student_id
LEFT JOIN ug_program pr ON pr.program_id = d.program_id
ORDER BY v.verify_id;""",
    ),
    (
        "OP-06",
        "Tiếp nhận, phân công & theo dõi rà soát pháp lý quy chế, hợp đồng, MOU",
        False,
        """SELECT lr.review_id, r.request_id, u.unit_code AS source_unit,
       lr.doc_type, lr.doc_title, lr.compliance_status,
       st.full_name AS assignee_name, r.status
FROM qc_legal_review lr
JOIN fact_request r ON r.request_id = lr.request_id
JOIN core_unit u ON u.unit_id = lr.source_unit_id
LEFT JOIN core_person st ON st.person_id = r.assignee_id
ORDER BY lr.review_id;""",
    ),
    (
        "OP-07",
        "Kết luận kiểm tra/kiểm soát nội bộ kèm mã văn bản Zamora",
        False,
        """SELECT ia.audit_id, r.request_id, u.unit_code AS target_unit, u.unit_name,
       ia.audit_scope, ia.finding_level, ia.zamora_doc_no, ia.conclusion_text, r.status
FROM qc_internal_audit ia
JOIN fact_request r ON r.request_id = ia.request_id
JOIN core_unit u ON u.unit_id = ia.target_unit_id
ORDER BY ia.audit_id;""",
    ),
    (
        "OP-08",
        "Tổng hợp điều phối liên đơn vị toàn trường & số lần nhắc nhở quá hạn",
        False,
        """SELECT u.unit_code, u.unit_name,
       COUNT(*) AS total_tasks,
       SUM(CASE WHEN c.responded_at IS NULL AND c.due_date < '2026-12-26' THEN 1 ELSE 0 END) AS overdue_tasks,
       SUM(c.reminder_count) AS total_reminders
FROM qc_unit_coordination c
JOIN core_unit u ON u.unit_id = c.target_unit_id
GROUP BY u.unit_id, u.unit_code, u.unit_name
ORDER BY overdue_tasks DESC, total_reminders DESC, u.unit_code;""",
    ),
    (
        "Q-01",
        "Đơn phúc khảo của em đang ở trạng thái nào, đã có điểm mới chưa?",
        False,
        """SELECT r.request_id, i.external_code AS mssv, p.full_name,
       c.course_code, s.original_grade, a.regraded_score,
       r.status, a.submitted_date
FROM qc_grade_appeal a
JOIN fact_request r ON r.request_id = a.request_id
JOIN ug_exam_score s ON s.score_id = a.score_id
JOIN ug_class_section cs ON cs.section_id = s.section_id
JOIN ug_course c ON c.course_id = cs.course_id
JOIN core_person p ON p.person_id = r.person_id
LEFT JOIN core_identifier i ON i.person_id = p.person_id AND i.system_name = 'Edusoft'
ORDER BY r.request_id;""",
    ),
    (
        "Q-02",
        "Hồ sơ xác minh văn bằng/chứng chỉ này có khớp sổ gốc không?",
        False,
        """SELECT v.request_id, v.requester_org, v.submitted_serial,
       v.verify_result,
       CASE WHEN d.diploma_id IS NOT NULL THEN 'Khớp sổ gốc' ELSE 'Không tìm thấy trên sổ gốc' END AS match_status,
       d.grad_year, d.degree_type, r.status
FROM qc_diploma_verification v
JOIN fact_request r ON r.request_id = v.request_id
LEFT JOIN ug_diploma d ON d.diploma_id = v.diploma_id
ORDER BY v.request_id;""",
    ),
    (
        "Q-03",
        "Chương trình đào tạo nào còn thiếu minh chứng ở những tiêu chí nào?",
        False,
        """SELECT pr.program_code, pr.program_name, cr.standard_name,
       cr.criterion_code, cr.description
FROM qc_accreditation_criterion cr
JOIN ug_program pr ON pr.program_id = cr.program_id
LEFT JOIN qc_evidence_criterion ec ON ec.criterion_id = cr.criterion_id
WHERE ec.evidence_id IS NULL
ORDER BY pr.program_code, cr.criterion_code;""",
    ),
    (
        "Q-04",
        "Đề nghị rà soát quy chế/hợp đồng đang do ai phụ trách và hạn bổ sung là khi nào?",
        False,
        """SELECT r.request_id, lr.doc_type, lr.doc_title, lr.compliance_status,
       st.full_name AS assignee_name, uc.due_date AS supplement_due_date, r.status
FROM qc_legal_review lr
JOIN fact_request r ON r.request_id = lr.request_id
LEFT JOIN core_person st ON st.person_id = r.assignee_id
LEFT JOIN qc_unit_coordination uc ON uc.request_id = r.request_id
ORDER BY r.request_id;""",
    ),
    (
        "Q-05",
        "Những đơn vị nào đang trễ hạn phản hồi dữ liệu cần Phòng nhắc nhở ngay?",
        False,
        """SELECT coord_id, request_id, request_type, target_unit_code,
       target_unit_name, task_summary, due_date, days_overdue,
       reminder_count, handoff_channel
FROM vw_overdue_coordination
ORDER BY days_overdue DESC, reminder_count DESC, coord_id;""",
    ),
    (
        "Q-06",
        "Danh sách phản ánh/khiếu nại (Mảng 5), phân loại ẩn danh & hạn giải quyết",
        True,
        """SELECT cp.complaint_id, r.request_id, cp.category,
       CASE WHEN cp.is_anonymous = 1 THEN 'Ẩn danh' ELSE p.full_name END AS complainant,
       u.unit_code AS accused_unit, cp.summary, cp.resolution_due, r.status
FROM qc_complaint cp
JOIN fact_request r ON r.request_id = cp.request_id
JOIN core_person p ON p.person_id = r.person_id
LEFT JOIN core_unit u ON u.unit_id = cp.accused_unit_id
ORDER BY cp.complaint_id;""",
    ),
]

INDEX_HTML = r"""<!DOCTYPE html>
<html lang="vi">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>FTU · Cổng Quản lý chất lượng và Tuân thủ</title>
<style>
  :root {
    --canvas: #f6f5f1;
    --surface: #ffffff;
    --surface-sub: #faf9f6;
    --ink: #17191c;
    --ink-2: #3d434d;
    --muted: #646c78;
    --border: #e2dfd8;
    --border-strong: #cfc9be;
    --crimson: #a6192e;
    --crimson-dark: #841223;
    --crimson-tint: #fdf2f4;
    --crimson-border: #f2c6cd;
    --ok: #166534;
    --ok-bg: #eef7f1;
    --ok-border: #b8dfc4;
    --err: #991b1b;
    --err-bg: #fef2f2;
    --err-border: #f3c4c4;
    --warn: #92400e;
    --warn-bg: #fef9ec;
    --warn-border: #edd39c;
    --info: #1e40af;
    --info-bg: #eff4ff;
    --info-border: #c5d6fc;
    --r-sm: 4px;
    --r-md: 6px;
    --sans: "Segoe UI", -apple-system, BlinkMacSystemFont, "Helvetica Neue", Roboto, Arial, sans-serif;
    --mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", monospace;
  }

  * { box-sizing: border-box; }
  html, body { margin: 0; min-height: 100%; }
  body {
    font-family: var(--sans);
    background: var(--canvas);
    color: var(--ink);
    font-size: 14px;
    line-height: 1.5;
    -webkit-font-smoothing: antialiased;
  }
  .hidden { display: none !important; }

  /* Login Screen */
  .login-wrap {
    min-height: 100vh;
    display: flex;
    align-items: center;
    justify-content: center;
    padding: 24px 16px;
    border-top: 4px solid var(--crimson);
  }
  .login-card {
    width: 100%;
    max-width: 430px;
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--r-md);
    padding: 26px 26px 22px;
    box-shadow: 0 8px 24px rgba(15, 23, 42, 0.06);
  }
  .login-hd {
    display: flex;
    align-items: center;
    gap: 12px;
    margin-bottom: 18px;
  }
  .crest {
    width: 36px;
    height: 36px;
    flex-shrink: 0;
    border-radius: var(--r-sm);
    background: var(--crimson);
    color: #fff;
    display: grid;
    place-items: center;
  }
  .login-hd h1 { margin: 0; font-size: 16px; line-height: 1.3; }
  .login-hd p { margin: 2px 0 0; font-size: 12px; color: var(--muted); }
  .role-switch {
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 4px;
    padding: 3px;
    margin-bottom: 16px;
    background: #eceae3;
    border: 1px solid var(--border);
    border-radius: var(--r-sm);
  }
  .role-switch button {
    border: none;
    background: transparent;
    padding: 8px 10px;
    font-family: inherit;
    font-size: 13px;
    font-weight: 600;
    color: var(--ink-2);
    border-radius: 3px;
    cursor: pointer;
  }
  .role-switch button.active {
    background: var(--surface);
    color: var(--crimson);
    box-shadow: 0 1px 2px rgba(0,0,0,0.08);
  }
  .field { margin-bottom: 14px; }
  .field label {
    display: block;
    font-size: 12.5px;
    font-weight: 600;
    color: var(--ink-2);
    margin-bottom: 5px;
  }
  .field input { width: 100%; padding: 9px 11px; font-size: 13.5px; }
  .demo-hint {
    margin-top: 6px;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 6px;
    font-size: 11.5px;
    color: var(--muted);
  }
  .login-foot {
    margin-top: 14px;
    padding-top: 12px;
    border-top: 1px solid var(--border);
    font-size: 12px;
    color: var(--muted);
    display: flex;
    justify-content: space-between;
    gap: 8px;
  }

  /* Header & Tabs */
  .topbar {
    background: var(--surface);
    border-top: 3px solid var(--crimson);
    border-bottom: 1px solid var(--border);
    position: sticky;
    top: 0;
    z-index: 20;
  }
  .topbar-inner {
    max-width: 1220px;
    margin: 0 auto;
    padding: 10px 20px;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
  }
  .brand { display: flex; align-items: center; gap: 10px; }
  .brand-title { font-size: 15px; font-weight: 700; color: var(--ink); line-height: 1.25; }
  .brand-sub { font-size: 12px; color: var(--muted); }
  .hdr-right { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
  .pill-stat {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 4px 9px;
    border-radius: var(--r-sm);
    font-size: 12px;
    background: var(--surface-sub);
    border: 1px solid var(--border);
    color: var(--ink-2);
  }
  .pill-stat.ok { background: var(--ok-bg); border-color: var(--ok-border); color: var(--ok); }
  .pill-stat.warn { background: var(--warn-bg); border-color: var(--warn-border); color: var(--warn); }
  .dot { width: 7px; height: 7px; border-radius: 50%; background: #16a34a; }
  .dot.warn { background: #d97706; }

  .tabbar { background: var(--surface); border-bottom: 1px solid var(--border); }
  .tabbar-inner {
    max-width: 1220px;
    margin: 0 auto;
    padding: 0 20px;
    display: flex;
    flex-wrap: wrap;
    gap: 4px;
  }
  .tab-btn {
    border: none;
    border-bottom: 2px solid transparent;
    background: transparent;
    padding: 11px 15px;
    font-family: inherit;
    font-size: 13.5px;
    font-weight: 600;
    color: var(--muted);
    cursor: pointer;
    transition: color .12s, border-color .12s, background .12s;
  }
  .tab-btn:hover { color: var(--ink); background: var(--surface-sub); }
  .tab-btn.active { color: var(--crimson); border-bottom-color: var(--crimson); }

  /* Workspace */
  .main { max-width: 1220px; margin: 20px auto 48px; padding: 0 20px; }
  .panel { display: none; }
  .panel.active { display: block; }

  /* Buttons & Inputs */
  .btn, button.btn {
    font-family: inherit;
    display: inline-flex;
    align-items: center;
    justify-content: center;
    gap: 6px;
    padding: 7px 13px;
    font-size: 13px;
    font-weight: 600;
    border-radius: var(--r-sm);
    border: 1px solid var(--border-strong);
    background: var(--surface);
    color: var(--ink);
    cursor: pointer;
    white-space: nowrap;
    transition: background .12s, border-color .12s;
  }
  .btn:hover:not(:disabled) { background: var(--surface-sub); border-color: #aeb6c2; }
  .btn:disabled { opacity: 0.45; cursor: not-allowed; }
  .btn.primary { background: var(--crimson); border-color: var(--crimson); color: #fff; }
  .btn.primary:hover:not(:disabled) { background: var(--crimson-dark); border-color: var(--crimson-dark); }
  .btn.ok { background: var(--ok); border-color: var(--ok); color: #fff; }
  .btn.ok:hover:not(:disabled) { background: #125329; }
  .btn.danger { background: var(--surface); border-color: var(--err-border); color: var(--err); }
  .btn.danger:hover:not(:disabled) { background: var(--err-bg); border-color: var(--err); }
  .btn.sm { padding: 4px 10px; font-size: 12px; }
  .btn.xs { padding: 2px 7px; font-size: 11px; }
  .btn.block { width: 100%; }

  input[type="text"], input[type="password"], input[type="number"], input[type="search"], select, textarea {
    font-family: inherit;
    font-size: 13px;
    padding: 7px 10px;
    border: 1px solid var(--border-strong);
    border-radius: var(--r-sm);
    background: var(--surface);
    color: var(--ink);
    outline: none;
  }
  input:focus, select:focus, textarea:focus {
    border-color: var(--crimson);
    box-shadow: 0 0 0 2px rgba(166, 25, 46, 0.12);
  }

  /* KPI Strip & Cards */
  .kpi-strip {
    display: grid;
    grid-template-columns: repeat(4, minmax(0, 1fr));
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--r-md);
    margin-bottom: 16px;
    overflow: hidden;
  }
  .kpi-cell { padding: 15px 18px; border-right: 1px solid var(--border); }
  .kpi-cell:last-child { border-right: none; }
  .kpi-lbl { font-size: 12px; font-weight: 600; color: var(--muted); }
  .kpi-num { font-size: 26px; font-weight: 700; margin-top: 3px; line-height: 1.15; font-variant-numeric: tabular-nums; }
  .kpi-num.alert-txt { color: var(--crimson); }
  .kpi-sub { font-size: 11.5px; color: var(--muted); margin-top: 3px; }

  .quick-bar {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    padding: 12px 16px;
    margin-bottom: 16px;
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: var(--r-md);
  }

  .grid-2 { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 16px; margin-bottom: 16px; }
  .card { background: var(--surface); border: 1px solid var(--border); border-radius: var(--r-md); margin-bottom: 16px; overflow: hidden; }
  .card-hd {
    padding: 12px 16px;
    background: var(--surface-sub);
    border-bottom: 1px solid var(--border);
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
  }
  .card-title { font-size: 14px; font-weight: 700; color: var(--ink); }
  .card-bd { padding: 14px 16px; }

  /* Distribution Bars */
  .dist-list { display: flex; flex-direction: column; gap: 10px; }
  .dist-meta { display: flex; justify-content: space-between; font-size: 12.5px; margin-bottom: 4px; }
  .dist-val { font-family: var(--mono); color: var(--ink-2); font-variant-numeric: tabular-nums; }
  .bar-track { height: 7px; border-radius: 3px; background: #efede8; overflow: hidden; }
  .bar-fill { height: 100%; border-radius: 3px; background: var(--crimson); }
  .bar-fill.s-completed { background: #166534; }
  .bar-fill.s-forwarded { background: #6b21a8; }
  .bar-fill.s-processing { background: #b45309; }
  .bar-fill.s-need_info { background: #b91c1c; }
  .bar-fill.s-received { background: #1d4ed8; }

  /* Collapsible Details */
  details.box { background: var(--surface); border: 1px solid var(--border); border-radius: var(--r-md); margin-bottom: 16px; }
  details.box > summary {
    padding: 12px 16px;
    font-weight: 700;
    font-size: 13.5px;
    cursor: pointer;
    background: var(--surface-sub);
    list-style: none;
    display: flex;
    align-items: center;
    justify-content: space-between;
  }
  details.box[open] > summary { border-bottom: 1px solid var(--border); }
  .details-body { padding: 14px 16px; }

  /* Segmented Control */
  .seg { display: inline-flex; padding: 2px; background: #eceae3; border-radius: var(--r-sm); border: 1px solid var(--border); }
  .seg button { border: none; background: transparent; padding: 4px 10px; font-size: 12px; font-weight: 600; color: var(--ink-2); border-radius: 3px; cursor: pointer; }
  .seg button.active { background: var(--surface); color: var(--crimson); }

  /* Visual ERD Explorer */
  .erd-focus-bar {
    padding: 9px 12px;
    border-radius: var(--r-sm);
    background: var(--crimson-tint);
    border: 1px solid var(--crimson-border);
    font-size: 12.5px;
    margin-bottom: 12px;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
  }
  .erd-layers { display: flex; flex-direction: column; gap: 14px; }
  .erd-layer-hd {
    font-size: 11px;
    font-weight: 700;
    text-transform: uppercase;
    letter-spacing: 0.05em;
    color: var(--muted);
    padding-bottom: 5px;
    border-bottom: 1px solid var(--border);
    margin-bottom: 8px;
    display: flex;
    justify-content: space-between;
  }
  .erd-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(230px, 1fr)); gap: 10px; }
  .erd-tbl { border: 1px solid var(--border); border-radius: var(--r-sm); background: var(--surface); cursor: pointer; overflow: hidden; }
  .erd-tbl.selected { border-color: var(--crimson); box-shadow: 0 0 0 2px rgba(166, 25, 46, 0.14); }
  .erd-tbl.related { border-color: #1d4ed8; background: #fbfcff; }
  .erd-tbl.dimmed { opacity: 0.42; }
  .erd-tbl-hd { padding: 6px 10px; background: var(--surface-sub); border-bottom: 1px solid var(--border); display: flex; justify-content: space-between; font-family: var(--mono); font-size: 12px; font-weight: 700; }
  .erd-cols { padding: 4px 0; }
  .erd-col { display: flex; justify-content: space-between; gap: 6px; padding: 2px 10px; font-size: 11.5px; font-family: var(--mono); }
  .ktag { font-size: 9.5px; font-weight: 700; padding: 0 4px; border-radius: 2px; margin-left: 3px; }
  .ktag.pk { background: #fef3c7; color: #92400e; }
  .ktag.fk { background: #dbeafe; color: #1e40af; }

  /* Tables & Tags */
  .tbl-wrap { overflow-x: auto; max-height: 450px; }
  table { width: 100%; border-collapse: collapse; font-size: 13px; font-variant-numeric: tabular-nums; }
  th, td { text-align: left; padding: 8px 10px; border-bottom: 1px solid var(--border); vertical-align: middle; }
  th { position: sticky; top: 0; background: var(--surface-sub); color: var(--ink-2); font-size: 11.5px; font-weight: 700; text-transform: uppercase; border-bottom: 1px solid var(--border-strong); white-space: nowrap; }
  td.num, th.num { text-align: right; font-family: var(--mono); }
  tbody tr:hover td { background: #faf8f4; }

  .tag { display: inline-flex; align-items: center; gap: 5px; padding: 2px 7px; border-radius: 3px; font-size: 11.5px; font-weight: 600; font-family: var(--mono); border: 1px solid transparent; white-space: nowrap; }
  .tag.received { background: var(--info-bg); color: var(--info); border-color: var(--info-border); }
  .tag.processing { background: var(--warn-bg); color: var(--warn); border-color: var(--warn-border); }
  .tag.need_info, .tag.fail { background: var(--err-bg); color: var(--err); border-color: var(--err-border); }
  .tag.forwarded { background: #f5f0ff; color: #6b21a8; border-color: #decffa; }
  .tag.completed, .tag.pass { background: var(--ok-bg); color: var(--ok); border-color: var(--ok-border); }
  .tag.neutral { background: var(--surface-sub); color: var(--ink-2); border-color: var(--border); }

  .id-strip {
    display: flex;
    flex-wrap: wrap;
    justify-content: space-between;
    gap: 10px;
    padding: 10px 14px;
    margin: 10px 0 12px;
    background: var(--surface-sub);
    border: 1px solid var(--border);
    border-left: 3px solid var(--ok);
    border-radius: var(--r-sm);
  }
  .chip { font-family: var(--mono); font-size: 11.5px; padding: 2px 7px; border-radius: 3px; background: var(--surface); border: 1px solid var(--border-strong); }
  .policy-card {
    padding: 12px 14px;
    margin: 0 0 12px;
    background: var(--surface-sub);
    border: 1px solid var(--border);
    border-left: 3px solid var(--crimson);
    border-radius: var(--r-sm);
  }
  .policy-card-hd { display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 8px; margin-bottom: 8px; }
  .policy-pills { display: flex; flex-wrap: wrap; gap: 6px; }
  .policy-pill {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    padding: 3px 8px;
    border-radius: 3px;
    background: var(--surface);
    border: 1px solid var(--border-strong);
    font-size: 12px;
    color: var(--ink-2);
  }
  .policy-pill b { color: var(--ink); }
  .policy-pill.hl { background: var(--crimson-tint); border-color: var(--crimson-border); color: var(--crimson-dark); }
  .skip-chip {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    padding: 2px 7px;
    border-radius: 3px;
    font-size: 11.5px;
    font-family: var(--mono);
    border: 1px solid var(--border-strong);
    background: var(--surface);
    color: var(--ink-2);
  }
  .skip-chip.public_holiday, .skip-chip.university_break { background: var(--warn-bg); border-color: var(--warn-border); color: var(--warn); font-weight: 600; }
  .skip-chip.weekend { background: var(--surface-sub); border-color: var(--border); color: var(--muted); }
  .skip-chip.compensatory { background: var(--info-bg); border-color: var(--info-border); color: var(--info); font-weight: 600; }
  .breakdown-box {
    margin: 12px 0;
    padding: 12px 14px;
    background: var(--surface);
    border: 1px solid var(--border-strong);
    border-radius: var(--r-sm);
  }
  .breakdown-grid { display: flex; flex-wrap: wrap; align-items: center; gap: 12px; margin: 6px 0 8px; font-size: 13px; }
  .breakdown-arrow { color: var(--muted); font-weight: 700; }
  tr.row-selected td { background: var(--crimson-tint); }
  .callout { padding: 10px 14px; border-radius: var(--r-sm); margin: 10px 0; font-size: 13px; border: 1px solid; border-left-width: 3px; }
  .callout.ok { background: var(--ok-bg); color: var(--ok); border-color: var(--ok-border); border-left-color: var(--ok); }
  .callout.err { background: var(--err-bg); color: var(--err); border-color: var(--err-border); border-left-color: var(--err); }
  .callout.warn { background: var(--warn-bg); color: var(--warn); border-color: var(--warn-border); border-left-color: var(--warn); }

  pre.code-box { background: #14171d; color: #e4e7ec; padding: 12px 14px; border-radius: var(--r-sm); font-family: var(--mono); font-size: 12px; line-height: 1.55; overflow-x: auto; margin: 0; white-space: pre-wrap; word-break: break-word; }
  .sql-kw { color: #f472b6; font-weight: 600; }
  .sql-fn { color: #93c5fd; }
  .sql-str { color: #86efac; }
  .sql-num { color: #fcd34d; }
  .sql-cmt { color: #6b7280; font-style: italic; }

  .q-layout { display: grid; grid-template-columns: 310px minmax(0, 1fr); gap: 16px; align-items: start; }
  .q-list { max-height: 520px; overflow-y: auto; display: flex; flex-direction: column; gap: 4px; }
  .q-group-lbl { font-size: 11px; font-weight: 700; text-transform: uppercase; color: var(--muted); margin: 8px 0 4px; }
  .q-item { display: flex; align-items: flex-start; gap: 8px; width: 100%; text-align: left; padding: 8px 10px; border: 1px solid var(--border); border-radius: var(--r-sm); background: var(--surface); color: var(--ink); font-size: 12.5px; cursor: pointer; }
  .q-item:hover:not(:disabled) { background: var(--surface-sub); border-color: var(--border-strong); }
  .q-item.active { background: var(--crimson-tint); border-color: var(--crimson); color: var(--crimson-dark); }
  .q-item:disabled { opacity: 0.55; cursor: not-allowed; }
  .q-code { font-family: var(--mono); font-size: 11px; font-weight: 700; padding: 1px 5px; border-radius: 3px; background: #efede8; flex-shrink: 0; }
  .q-item.active .q-code { background: var(--crimson); color: #fff; }

  .prog-bar { display: flex; height: 8px; border-radius: 3px; overflow: hidden; background: #eceae3; margin-top: 8px; }
  .prog-ok { background: var(--ok); }
  .prog-err { background: var(--err); }

  .backdrop { position: fixed; inset: 0; background: rgba(15, 18, 24, 0.52); z-index: 60; display: none; align-items: center; justify-content: center; padding: 16px; }
  .backdrop.open { display: flex; }
  .modal-box { width: 100%; max-width: 440px; background: var(--surface); border: 1px solid var(--border-strong); border-radius: var(--r-md); box-shadow: 0 20px 50px rgba(0,0,0,0.25); overflow: hidden; }
  .toast-stack { position: fixed; right: 18px; bottom: 18px; z-index: 80; display: flex; flex-direction: column; gap: 8px; max-width: 360px; }
  .toast { padding: 10px 14px; border-radius: var(--r-sm); background: #17191c; color: #fff; border-left: 3px solid var(--crimson); font-size: 12.5px; box-shadow: 0 8px 24px rgba(0,0,0,0.2); }
  .toast.ok { border-left-color: #22c55e; }
  .toast.err { border-left-color: #ef4444; }

  .row { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
  .muted { color: var(--muted); font-size: 12px; }
  code { font-family: var(--mono); font-size: 0.88em; background: #efede7; padding: 1px 5px; border-radius: 3px; }

  @media (max-width: 960px) {
    .kpi-strip { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    .kpi-cell:nth-child(2) { border-right: none; }
    .kpi-cell:nth-child(1), .kpi-cell:nth-child(2) { border-bottom: 1px solid var(--border); }
    .grid-2, .q-layout { grid-template-columns: 1fr; }
  }
</style>
</head>
<body>

<!-- SPLIT LOGIN PAGE (Sinh viên / Cán bộ & Giảng viên) -->
<section id="loginView" class="login-wrap hidden">
  <form class="login-card" onsubmit="submitLogin(event)">
    <div class="login-hd">
      <div class="crest" aria-hidden="true">
        <svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="2">
          <path d="M4 6h16M4 12h11M4 18h7"/>
          <circle cx="18" cy="15" r="3"/>
        </svg>
      </div>
      <div>
        <h1>Phòng Quản lý chất lượng và Tuân thủ</h1>
        <p>Trường Đại học Ngoại thương (FTU) · Hệ thống dịch vụ nội bộ</p>
      </div>
    </div>

    <div class="role-switch" role="tablist" aria-label="Chọn đối tượng đăng nhập">
      <button type="button" id="roleStudentBtn" class="active" onclick="setLoginRole('student')">Sinh viên</button>
      <button type="button" id="roleStaffBtn" onclick="setLoginRole('staff')">Cán bộ / Giảng viên</button>
    </div>

    <div id="loginErr"></div>
    <div class="field">
      <label for="loginUser" id="loginUserLbl">Mã sinh viên (Edusoft)</label>
      <input type="text" id="loginUser" value="" placeholder="Nhập mã sinh viên (vd: 2311110001)" autocomplete="username" required>
    </div>
    <div class="field">
      <label for="loginPass">Mật khẩu</label>
      <input type="password" id="loginPass" autocomplete="current-password" placeholder="Nhập mật khẩu" required>
    </div>
    <button type="submit" class="btn primary block" id="loginBtn">Đăng nhập Cổng Sinh viên</button>
    <div class="login-foot">
      <span>Trường Đại học Ngoại thương · FTU</span>
      <span>Phiên đăng nhập an toàn</span>
    </div>
  </form>
</section>

<!-- STUDENT PORTAL -->
<div id="studentView" class="hidden">
  <header class="topbar">
    <div class="topbar-inner">
      <div class="brand">
        <div class="crest" aria-hidden="true">
          <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2">
            <path d="M4 6h16M4 12h11M4 18h7"/>
            <circle cx="18" cy="15" r="3"/>
          </svg>
        </div>
        <div>
          <div class="brand-title">Cổng Sinh viên · Phòng Quản lý chất lượng và Tuân thủ</div>
          <div class="brand-sub">Tra cứu điểm · Nộp phúc khảo trực tuyến · Theo dõi kết quả &amp; Gửi phản ánh</div>
        </div>
      </div>
      <div class="hdr-right">
        <span class="pill-stat"><span class="dot"></span><span id="stuHeaderChip">Đang tải...</span></span>
        <select id="stuDemoSwitch" class="hidden" aria-label="Chọn tài khoản sinh viên" onchange="loadStudentPortal(this.value)">
          <option value="2311110001">SV: Nguyễn Minh Anh (2311110001)</option>
          <option value="2311110002">SV: Trần Đức Huy (2311110002)</option>
          <option value="2311110003">SV: Lê Thảo Vy (2311110003)</option>
        </select>
        <button class="btn sm hidden" id="toStaffBtn" onclick="enterStaffView()">Sang Cổng Cán bộ</button>
        <button class="btn sm hidden" id="stuLogoutBtn" onclick="doLogout()">Đăng xuất</button>
      </div>
    </div>
  </header>

  <nav class="tabbar" aria-label="Chức năng sinh viên">
    <div class="tabbar-inner">
      <button class="tab-btn active" data-stab="0" onclick="switchStuTab(0, this)">1. Bảng điểm &amp; Nộp phúc khảo</button>
      <button class="tab-btn" data-stab="1" onclick="switchStuTab(1, this)">2. Đơn của tôi &amp; Văn bằng</button>
      <button class="tab-btn" data-stab="2" onclick="switchStuTab(2, this)">3. Gửi phản ánh / Khiếu nại</button>
    </div>
  </nav>

  <main class="main">
    <!-- STU TAB 0 -->
    <section class="panel active" id="stab0">
      <div class="card">
        <div class="card-hd">
          <div class="card-title">Hồ sơ sinh viên &amp; Bảng điểm học kỳ</div>
          <span class="muted" id="stuDeadlineHeadline">Học kỳ hiện tại: <code>20261</code></span>
        </div>
        <div class="card-bd">
          <div id="stuProfileBar"></div>
          <div id="stuPolicyBox"></div>
          <div class="grid-2" style="margin-top:10px;align-items:end;">
            <div class="field" style="margin:0;">
              <label for="stuAppealReason">Lý do đề nghị phúc khảo (áp dụng khi bấm Nộp phúc khảo)</label>
              <input type="text" id="stuAppealReason" value="" placeholder="Nhập lý do đề nghị phúc khảo (tùy chọn)..." maxlength="500">
            </div>
            <div class="field" style="margin:0;">
              <label for="stuAsOfDate">Ngày nộp / kiểm tra hạn phúc khảo</label>
              <input type="date" id="stuAsOfDate" value="2026-12-26" onchange="loadStudentPortal()">
            </div>
          </div>
          <div id="stuScoreMsg"></div>
          <div class="tbl-wrap" id="stuScoreBox"></div>
          <div id="stuBreakdownBox"></div>
        </div>
      </div>
    </section>

    <!-- STU TAB 1 -->
    <section class="panel" id="stab1">
      <div class="card">
        <div class="card-hd"><div class="card-title">Đơn phúc khảo đã gửi &amp; Kết quả xử lý</div></div>
        <div class="card-bd"><div class="tbl-wrap"><table id="stuAppealsTbl"></table></div></div>
      </div>
      <div class="grid-2">
        <div class="card">
          <div class="card-hd"><div class="card-title">Văn bằng &amp; Chứng chỉ đã cấp</div></div>
          <div class="card-bd"><div class="tbl-wrap"><table id="stuDiplomasTbl"></table></div></div>
        </div>
        <div class="card">
          <div class="card-hd"><div class="card-title">Phản ánh / Khiếu nại đã gửi</div></div>
          <div class="card-bd"><div class="tbl-wrap"><table id="stuComplaintsTbl"></table></div></div>
        </div>
      </div>
    </section>

    <!-- STU TAB 2 -->
    <section class="panel" id="stab2">
      <div class="card" style="max-width:720px;">
        <div class="card-hd"><div class="card-title">Gửi phản ánh / Khiếu nại tới Phòng QLCL&amp;TT</div></div>
        <div class="card-bd">
          <div id="stuCompGateMsg"></div>
          <form id="stuCompForm" onsubmit="submitStudentComplaint(event)">
            <div class="grid-2" style="margin-bottom:10px;">
              <div class="field" style="margin:0;">
                <label for="compCategory">Lĩnh vực phản ánh</label>
                <select id="compCategory" style="width:100%;">
                  <option value="academic">Học tập &amp; Khảo thí</option>
                  <option value="tuition">Học phí &amp; Tài chính</option>
                  <option value="conduct">Công tác sinh viên &amp; Kỷ luật</option>
                  <option value="administrative">Thủ tục hành chính</option>
                </select>
              </div>
              <div class="field" style="margin:0;">
                <label for="compUnit">Đơn vị liên quan</label>
                <select id="compUnit" style="width:100%;"></select>
              </div>
            </div>
            <div class="field">
              <label for="compSummary">Nội dung chi tiết</label>
              <textarea id="compSummary" rows="4" style="width:100%;" placeholder="Mô tả rõ sự việc, học phần hoặc quy trình cần Phòng xem xét..." required></textarea>
            </div>
            <div class="row" style="justify-content:space-between;">
              <label class="row" style="cursor:pointer;"><input type="checkbox" id="compAnon"> <span>Gửi phản ánh ẩn danh</span></label>
              <button type="submit" class="btn primary" id="compSubmitBtn">Gửi phản ánh</button>
            </div>
          </form>
          <div id="stuCompMsg"></div>
        </div>
      </div>
    </section>
  </main>
</div>

<!-- STAFF / TEACHER PORTAL -->
<div id="appView" class="hidden">
  <header class="topbar">
    <div class="topbar-inner">
      <div class="brand">
        <div class="crest" aria-hidden="true">
          <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" stroke-width="2">
            <path d="M4 6h16M4 12h11M4 18h7"/>
            <circle cx="18" cy="15" r="3"/>
          </svg>
        </div>
        <div>
          <div class="brand-title">Phòng Quản lý chất lượng và Tuân thủ · FTU</div>
          <div class="brand-sub">Cổng Cán bộ &amp; Giảng viên — Kiểm định · Khảo thí · Pháp chế · Kiểm soát nội bộ</div>
        </div>
      </div>
      <div class="hdr-right">
        <span class="pill-stat"><span class="dot" id="engineDot"></span><span id="engineBadge">Hệ thống trực tuyến</span></span>
        <span class="pill-stat warn" id="migBadge">4 phân hệ hoạt động</span>
        <button class="btn sm hidden" id="toStudentBtn" onclick="enterStudentView()">Xem Cổng Sinh viên</button>
        <span class="pill-stat hidden" id="userChip"></span>
        <button class="btn sm hidden" id="logoutBtn" onclick="doLogout()">Đăng xuất</button>
      </div>
    </div>
  </header>

  <nav class="tabbar" aria-label="Chức năng cán bộ">
    <div class="tabbar-inner">
      <button class="tab-btn active" data-tab="0" onclick="switchTab(0, this)">1. Tổng quan</button>
      <button class="tab-btn" data-tab="1" onclick="switchTab(1, this)">2. Phúc khảo điểm</button>
      <button class="tab-btn" data-tab="2" onclick="switchTab(2, this)">3. Tra cứu &amp; Báo cáo</button>
      <button class="tab-btn" data-tab="3" onclick="switchTab(3, this)">4. Quản trị hệ thống</button>
    </div>
  </nav>

  <main class="main">
    <!-- TAB 0: OVERVIEW -->
    <section class="panel active" id="tab0">
      <div class="kpi-strip" id="kpiGrid">
        <div class="kpi-cell"><div class="kpi-lbl">Phân hệ dữ liệu</div><div class="kpi-num">-</div><div class="kpi-sub">Đang tải...</div></div>
        <div class="kpi-cell"><div class="kpi-lbl">Tổng hồ sơ tiếp nhận</div><div class="kpi-num">-</div><div class="kpi-sub">Đang tải...</div></div>
        <div class="kpi-cell"><div class="kpi-lbl">Đơn vị đang trễ hạn</div><div class="kpi-num">-</div><div class="kpi-sub">Đang tải...</div></div>
        <div class="kpi-cell"><div class="kpi-lbl">Minh chứng kiểm định</div><div class="kpi-num">-</div><div class="kpi-sub">Đang tải...</div></div>
      </div>

      <div class="quick-bar">
        <div class="row">
          <b>Thao tác nhanh:</b>
          <button class="btn sm primary" onclick="switchTab(1)">Xử lý phúc khảo điểm</button>
          <button class="btn sm" onclick="switchTab(2); runQuery('Q-05');">Đơn vị trễ hạn</button>
          <button class="btn sm" onclick="switchTab(2); runQuery('Q-03');">Tiêu chí thiếu minh chứng</button>
          <button class="btn sm ok" onclick="switchTab(3); runTests();">Kiểm tra toàn vẹn hệ thống</button>
        </div>
      </div>

      <div class="grid-2">
        <div class="card">
          <div class="card-hd"><div class="card-title">Trạng thái xử lý hồ sơ</div></div>
          <div class="card-bd"><div class="dist-list" id="statusDist"></div></div>
        </div>
        <div class="card">
          <div class="card-hd"><div class="card-title">Phân bố theo mảng nghiệp vụ</div></div>
          <div class="card-bd"><div class="dist-list" id="typeDist"></div></div>
        </div>
      </div>

      <div class="card">
        <div class="card-hd">
          <div class="card-title">Quy định thời hạn xử lý nghiệp vụ</div>
          <span class="muted" id="slaPolicyMeta">Đang tải...</span>
        </div>
        <div class="card-bd"><div class="tbl-wrap"><table id="slaPolicyTbl"></table></div></div>
      </div>

      <details class="box">
        <summary>
          <span>Sơ đồ cấu trúc dữ liệu (ERD 3NF)</span>
          <span class="tag neutral" id="erdStatsTag">Bấm để mở rộng</span>
        </summary>
        <div class="details-body">
          <div class="row" style="justify-content:space-between;margin-bottom:12px;">
            <div class="row">
              <div class="seg">
                <button class="active" id="erdModeVisualBtn" onclick="setErdMode('visual')">Theo 4 tầng</button>
                <button id="erdModeRawBtn" onclick="setErdMode('raw')">Mã Mermaid</button>
              </div>
              <input type="search" id="erdFilter" placeholder="Tìm bảng hoặc cột..." oninput="renderErdVisual()" style="width:220px;">
            </div>
            <div class="row">
              <button class="btn sm" onclick="copyErd()">Sao chép Mermaid</button>
              <button class="btn sm" onclick="downloadErd()">Tải .mmd</button>
            </div>
          </div>
          <div id="erdVisualPane">
            <div id="erdFocusBar" class="hidden"></div>
            <div class="erd-layers" id="erdLayers">Đang tải...</div>
          </div>
          <div id="erdRawPane" class="hidden">
            <pre class="code-box" id="erdBox"></pre>
          </div>
        </div>
      </details>
    </section>

    <!-- TAB 1: STAFF APPEALS APPROVAL & LOOKUP -->
    <section class="panel" id="tab1">
      <div class="card">
        <div class="card-hd">
          <div class="card-title">1. Danh sách hồ sơ phúc khảo &amp; Phê duyệt</div>
          <div class="seg" id="appealFilterSeg">
            <button class="active" onclick="setAppealFilter('all', this)">Tất cả</button>
            <button onclick="setAppealFilter('open', this)">Chờ xử lý</button>
            <button onclick="setAppealFilter('completed', this)">Hoàn tất</button>
          </div>
        </div>
        <div class="card-bd">
          <div id="appealMsg"></div>
          <div class="tbl-wrap"><table id="appealsTbl"></table></div>
        </div>
      </div>

      <div class="card">
        <div class="card-hd">
          <div class="card-title">2. Tra cứu mã định danh &amp; Tiếp nhận đơn tại Một cửa (Edusoft · HRM · AIS)</div>
        </div>
        <div class="card-bd">
          <div id="staffPolicyBox"></div>
          <div class="row">
            <input type="text" id="lookupCode" value="" placeholder="Nhập mã Edusoft, mã HRM hoặc FTUGate..." style="width:260px;" onkeydown="if(event.key==='Enter') doLookup()">
            <label for="submitDate" class="muted" style="font-weight:600;">Ngày tiếp nhận:</label>
            <input type="date" id="submitDate" value="2026-12-26" onchange="onStaffDateChange()">
            <button class="btn primary" onclick="doLookup()">Tra cứu</button>
          </div>
          <div id="lookupMsg"></div>
          <div id="lookupResult"></div>
          <div id="staffBreakdownBox"></div>
        </div>
      </div>

      <details class="box" id="auditDetails">
        <summary>
          <span>Lịch sử cập nhật điểm &amp; trạng thái hồ sơ</span>
          <span class="tag neutral" id="auditCntTag">0 bản ghi</span>
        </summary>
        <div class="details-body">
          <div class="tbl-wrap"><table id="auditTbl"></table></div>
        </div>
      </details>
    </section>

    <!-- TAB 2: QUERIES -->
    <section class="panel" id="tab2">
      <div class="q-layout">
        <div class="card">
          <div class="card-hd"><div class="card-title">Danh mục báo cáo &amp; tra cứu</div></div>
          <div class="card-bd">
            <input type="search" id="querySearch" placeholder="Tìm nhanh (vd: phúc khảo, trễ hạn, Q-03)..." oninput="renderQueryList()" style="width:100%;margin-bottom:8px;">
            <div class="q-list" id="queryList"></div>
          </div>
        </div>

        <div>
          <div class="card">
            <div class="card-hd">
              <div>
                <div class="card-title" id="qTitle">Chọn một mục bên trái để xem kết quả</div>
                <div class="muted" id="qMeta"></div>
              </div>
              <div class="row">
                <input type="search" id="qRowFilter" placeholder="Lọc trong bảng..." oninput="filterQueryRows()" style="width:180px;">
                <button class="btn sm" onclick="exportQueryCsv()">Tải CSV</button>
              </div>
            </div>
            <div class="card-bd">
              <div id="qErr"></div>
              <div class="tbl-wrap"><table id="qTbl"></table></div>
            </div>
          </div>

          <details class="box">
            <summary>
              <span>Xem câu lệnh SQL chi tiết</span>
              <button class="btn sm" onclick="event.preventDefault(); copyQuerySql();">Sao chép SQL</button>
            </summary>
            <div class="details-body">
              <pre class="code-box" id="qSql">-- Chọn một truy vấn để xem SQL</pre>
            </div>
          </details>
        </div>
      </div>
    </section>

    <!-- TAB 3: SYSTEM ADMIN -->
    <section class="panel" id="tab3">
      <div class="grid-2">
        <div class="card">
          <div class="card-hd">
            <div class="card-title">Phân hệ Tiếp công dân &amp; Khiếu nại</div>
            <button class="btn primary sm" id="migBtn" onclick="applyMigration()">Kích hoạt phân hệ</button>
          </div>
          <div class="card-bd">
            <p class="muted" style="margin-top:0;">Kích hoạt phân hệ tiếp nhận, phân loại và theo dõi giải quyết phản ánh/khiếu nại trực tuyến cho sinh viên và các đơn vị trong trường.</p>
            <div id="migMsg"></div>
            <details class="box" style="margin:10px 0 0;">
              <summary><span>Xem chi tiết cập nhật cấu trúc dữ liệu</span></summary>
              <div class="details-body"><pre class="code-box" id="migSql">Đang tải...</pre></div>
            </details>
          </div>
        </div>

        <div class="card">
          <div class="card-hd">
            <div class="card-title">Kiểm tra toàn vẹn &amp; Hồi quy dữ liệu</div>
            <button class="btn ok sm" id="runTestsBtn" onclick="runTests()">Kiểm tra hệ thống</button>
          </div>
          <div class="card-bd">
            <p class="muted" style="margin-top:0;">Kiểm tra tự động các quy tắc ràng buộc dữ liệu, quy trình phê duyệt và toàn bộ danh mục báo cáo trên môi trường kiểm định độc lập.</p>
            <div id="testSummary"></div>
            <div class="tbl-wrap" style="margin-top:10px;"><table id="testTbl"></table></div>
          </div>
        </div>
      </div>

      <details class="box">
        <summary>
          <span>Bảo trì &amp; Khôi phục dữ liệu</span>
          <span class="tag neutral">Quản trị viên</span>
        </summary>
        <div class="details-body">
          <div class="row" style="justify-content:space-between;">
            <span class="muted">Đặt lại dữ liệu nghiệp vụ về trạng thái khởi tạo ban đầu của hệ thống.</span>
            <button class="btn sm danger" onclick="openResetModal()">Khôi phục dữ liệu mặc định</button>
          </div>
        </div>
      </details>
    </section>
  </main>
</div>

<!-- RESET MODAL -->
<div class="backdrop" id="resetBackdrop" onclick="if(event.target===this) closeResetModal()">
  <div class="modal-box" role="dialog" aria-modal="true">
    <div class="card-hd"><div class="card-title">Khôi phục dữ liệu mặc định?</div></div>
    <div class="card-bd">
      <p style="margin:0 0 14px;color:var(--ink-2);">Toàn bộ dữ liệu phát sinh sẽ được đặt lại về trạng thái khởi tạo ban đầu của hệ thống.</p>
      <div class="row" style="justify-content:flex-end;">
        <button class="btn" onclick="closeResetModal()">Hủy</button>
        <button class="btn primary" onclick="confirmResetDb()">Xác nhận khôi phục</button>
      </div>
    </div>
  </div>
</div>

<div class="toast-stack" id="toastStack"></div>

<script>
const STATUS_LABELS = {
  received: "Đã tiếp nhận",
  processing: "Đang xử lý",
  need_info: "Chờ bổ sung",
  forwarded: "Đã chuyển Khoa",
  completed: "Đã hoàn tất"
};

const TYPE_LABELS = {
  grade_appeal: "Phúc khảo điểm",
  diploma_verify: "Xác minh văn bằng",
  evidence_request: "Minh chứng kiểm định",
  legal_review: "Rà soát pháp chế",
  internal_audit: "Kiểm soát nội bộ",
  complaint: "Tiếp công dân & Khiếu nại"
};

const state = {
  tab: 0,
  stab: 0,
  loginRole: "student",
  authRequired: false,
  authenticated: false,
  role: "staff",
  username: "",
  fullName: "",
  studentCode: "2311110001",
  erdRaw: "",
  erdParsed: { tables: [], rels: [] },
  selectedErdTable: null,
  appeals: [],
  appealFilter: "all",
  queries: [],
  activeQueryCode: null,
  activeQueryData: null,
  policies: [],
  holidays: [],
  stuScores: [],
  stuSelectedScoreId: null,
  lookupScores: [],
  lookupSelectedScoreId: null
};

const CALENDAR_TYPE_LABELS = {
  public_holiday: "Nghỉ lễ Quốc gia",
  university_break: "Lịch nghỉ của Trường",
  compensatory_workday: "Ngày làm bù"
};

function fmtShortDate(dateStr) {
  if (!dateStr || String(dateStr).length < 10) return String(dateStr || "");
  const parts = String(dateStr).slice(0, 10).split("-");
  return parts[2] + "/" + parts[1];
}

function renderPolicyCalloutHtml(policy, holidays) {
  if (!policy) return "";
  const isWork = policy.counting_mode === "working_days";
  const durLabel = `${Number(policy.duration_days)} ${isWork ? "ngày làm việc" : "ngày dương lịch"}`;
  const startLabel = policy.include_start_date ? "tính từ ngày công bố điểm" : "tính từ ngày sau ngày công bố điểm";
  const wkndLabel = policy.exclude_weekends ? "Không tính (được trừ ra)" : "Có tính";
  const holLabel = (policy.exclude_public_holidays || policy.exclude_university_breaks) ? "Không tính (tự động cộng bù)" : "Có tính";
  const basis = policy.legal_basis || "Quy định hiện hành";

  const holRows = (holidays || []).map(h => `
    <tr>
      <td><code>${esc(h.holiday_date)}</code></td>
      <td><b>${esc(h.holiday_name)}</b></td>
      <td><span class="skip-chip ${esc(h.is_working_day ? "compensatory" : h.calendar_type)}">${esc(CALENDAR_TYPE_LABELS[h.calendar_type] || h.calendar_type)}</span></td>
      <td class="muted">${esc(h.note || "")}</td>
    </tr>`).join("");

  return `
    <div class="policy-card">
      <div class="policy-card-hd">
        <b>Quy định tính thời hạn nộp đơn phúc khảo</b>
        <span class="tag neutral">Căn cứ: ${esc(basis)}</span>
      </div>
      <div class="policy-pills">
        <span class="policy-pill hl">Thời hạn: <b>${esc(durLabel)}</b> <span>(${esc(startLabel)})</span></span>
        <span class="policy-pill">Thứ 7 &amp; Chủ nhật: <b>${esc(wkndLabel)}</b></span>
        <span class="policy-pill">Ngày nghỉ lễ / nghỉ Trường: <b>${esc(holLabel)}</b></span>
        <span class="policy-pill">Ngày làm bù (nếu có): <b>Có tính theo lịch Nhà trường</b></span>
      </div>
      <details class="box" style="margin:10px 0 0;background:var(--surface);">
        <summary style="padding:7px 12px;font-size:12.5px;">
          <span>Xem lịch ngày nghỉ lễ &amp; lịch nghỉ Trường đang áp dụng</span>
          <span class="tag neutral">${(holidays || []).length} ngày</span>
        </summary>
        <div class="details-body" style="padding:10px 12px;">
          <div class="tbl-wrap" style="max-height:220px;">
            <table>
              <thead><tr><th>Ngày</th><th>Tên dịp nghỉ / lịch</th><th>Phân loại</th><th>Ghi chú</th></tr></thead>
              <tbody>${holRows || '<tr><td colspan="4" class="muted">Chưa có ngày nghỉ lễ nào được cấu hình.</td></tr>'}</tbody>
            </table>
          </div>
        </div>
      </details>
    </div>`;
}

function renderDeadlineBreakdownHtml(score, asOfDate) {
  if (!score) return "";
  const statusTag = score.deadline_status === "before_publish"
    ? '<span class="tag processing">Trước ngày công bố</span>'
    : (score.is_expired ? '<span class="tag need_info">Đã quá hạn</span>' : '<span class="tag completed">Còn hạn</span>');

  const skipped = score.skipped_dates || [];
  const skipChips = skipped.length
    ? skipped.map(d => `<span class="skip-chip ${esc(d.type)}">${esc(fmtShortDate(d.date))} (${esc(d.reason)})</span>`).join(" ")
    : '<span class="muted">Không có ngày nghỉ lễ hoặc cuối tuần nào trong khoảng thời gian này.</span>';

  const comp = score.compensatory_workdays || [];
  const compLine = comp.length
    ? `<div style="margin-top:6px;" class="row"><span class="muted">Ngày làm bù được tính:</span> ${comp.map(c => `<span class="skip-chip compensatory">${esc(fmtShortDate(c.date))} (${esc(c.reason)})</span>`).join(" ")}</div>`
    : "";

  return `
    <div class="breakdown-box">
      <div class="row" style="justify-content:space-between;">
        <b>Chi tiết tính hạn chót — ${esc(score.course_code)} (${esc(score.course_name)})</b>
        <span class="muted">Đủ <b>${Number(score.counted_working_days || 5)}</b> ngày làm việc · Tổng khoảng cách <b>${Number(score.total_calendar_span || 0)}</b> ngày dương lịch</span>
      </div>
      <div class="breakdown-grid">
        <span>Ngày công bố điểm: <code>${esc(score.published_at)}</code></span>
        <span class="breakdown-arrow">&rarr;</span>
        <span>Hạn chót nộp đơn: <code style="background:var(--crimson-tint);color:var(--crimson-dark);font-weight:700;">${esc(score.deadline_date)}</code></span>
        <span class="breakdown-arrow">&rarr;</span>
        <span>Trạng thái theo ngày <code>${esc(asOfDate)}</code>: ${statusTag}</span>
      </div>
      <div class="row" style="gap:6px;">
        <span class="muted">Khoảng thời gian này đã tự động bỏ qua <b>${skipped.length}</b> ngày không làm việc:</span>
        ${skipChips}
      </div>
      ${compLine}
    </div>`;
}

async function ensurePoliciesLoaded() {
  try {
    const d = await API("/api/policies");
    state.policies = d.policies || [];
    state.holidays = d.holidays || [];
    const gp = state.policies.find(p => p.policy_code === "grade_appeal") || state.policies[0];
    const staffBox = document.getElementById("staffPolicyBox");
    if (staffBox) staffBox.innerHTML = renderPolicyCalloutHtml(gp, state.holidays);
    renderSlaPoliciesTable();
  } catch (_) {}
}

function renderSlaPoliciesTable() {
  const tbl = document.getElementById("slaPolicyTbl");
  const meta = document.getElementById("slaPolicyMeta");
  if (!tbl) return;
  const rows = state.policies || [];
  if (meta) meta.textContent = `${rows.length} quy định đang áp dụng · ${(state.holidays || []).length} ngày nghỉ lễ trong lịch`;
  if (!rows.length) {
    tbl.innerHTML = '<tbody><tr><td class="muted">Không có dữ liệu quy định thời hạn.</td></tr></tbody>';
    return;
  }
  const html = "<thead><tr><th>Nghiệp vụ</th><th class=\"num\">Thời hạn</th><th>Cách tính</th><th>Thứ 7 &amp; CN</th><th>Nghỉ lễ / Nghỉ Trường</th><th>Căn cứ</th></tr></thead><tbody>" +
    rows.map(p => {
      const isWork = p.counting_mode === "working_days";
      const modeTag = isWork
        ? '<span class="tag completed">Ngày làm việc</span>'
        : '<span class="tag received">Ngày dương lịch</span>';
      return `<tr>
        <td><b>${esc(TYPE_LABELS[p.policy_code] || p.policy_code)}</b><div class="muted">${esc(p.policy_summary)}</div></td>
        <td class="num"><b>${Number(p.duration_days)}</b> ngày</td>
        <td>${modeTag}</td>
        <td>${p.exclude_weekends ? "Không tính (trừ ra)" : "Có tính"}</td>
        <td>${(p.exclude_public_holidays || p.exclude_university_breaks) ? "Không tính (cộng bù)" : "Có tính"}</td>
        <td><code>${esc(p.legal_basis || "-")}</code></td>
      </tr>`;
    }).join("") + "</tbody>";
  tbl.innerHTML = html;
}

function esc(v) {
  if (v === null || v === undefined) return '<span class="muted">NULL</span>';
  return String(v).replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;" }[c]));
}

function toast(message, kind = "info") {
  const stack = document.getElementById("toastStack");
  const el = document.createElement("div");
  el.className = "toast " + kind;
  el.textContent = message;
  stack.appendChild(el);
  setTimeout(() => { el.remove(); }, 3200);
}

async function API_RAW(url, opts = {}) {
  const res = await fetch(url, opts);
  const data = await res.json().catch(() => ({}));
  if (res.status === 401 && url !== "/api/auth/login") {
    state.authenticated = false;
    showAuthScreen();
  }
  if (!res.ok) {
    const err = new Error(data.error || data.detail || ("HTTP " + res.status));
    err.payload = data;
    throw err;
  }
  return { data, cache: res.headers.get("X-Cache") || "" };
}

async function API(url, opts = {}) {
  const { data } = await API_RAW(url, opts);
  return data;
}

/* Split Login Role Switch */
function setLoginRole(role) {
  state.loginRole = role;
  document.getElementById("roleStudentBtn").classList.toggle("active", role === "student");
  document.getElementById("roleStaffBtn").classList.toggle("active", role === "staff");
  const uInput = document.getElementById("loginUser");
  const pInput = document.getElementById("loginPass");
  const lbl = document.getElementById("loginUserLbl");
  const btn = document.getElementById("loginBtn");
  document.getElementById("loginErr").innerHTML = "";
  uInput.value = "";
  pInput.value = "";
  if (role === "student") {
    lbl.textContent = "Mã sinh viên (Edusoft)";
    uInput.placeholder = "Nhập mã sinh viên (vd: 2311110001)";
    pInput.placeholder = "Nhập mật khẩu";
    btn.textContent = "Đăng nhập Cổng Sinh viên";
  } else {
    lbl.textContent = "Tên đăng nhập";
    uInput.placeholder = "Nhập tài khoản cán bộ / giảng viên";
    pInput.placeholder = "Nhập mật khẩu";
    btn.textContent = "Đăng nhập Cổng Cán bộ";
  }
}

function showAuthScreen() {
  document.getElementById("appView").classList.add("hidden");
  document.getElementById("studentView").classList.add("hidden");
  document.getElementById("loginView").classList.remove("hidden");
  setLoginRole(state.loginRole || "student");
}

function enterStudentView() {
  document.getElementById("loginView").classList.add("hidden");
  document.getElementById("appView").classList.add("hidden");
  document.getElementById("studentView").classList.remove("hidden");
  document.getElementById("stuDemoSwitch").classList.toggle("hidden", state.authRequired);
  document.getElementById("toStaffBtn").classList.toggle("hidden", state.authRequired);
  document.getElementById("stuLogoutBtn").classList.toggle("hidden", !state.authRequired);
  const code = state.authRequired ? state.studentCode : document.getElementById("stuDemoSwitch").value;
  loadStudentPortal(code);
}

function enterStaffView() {
  document.getElementById("loginView").classList.add("hidden");
  document.getElementById("studentView").classList.add("hidden");
  document.getElementById("appView").classList.remove("hidden");
  document.getElementById("toStudentBtn").classList.toggle("hidden", state.authRequired);
  const uChip = document.getElementById("userChip");
  const lOut = document.getElementById("logoutBtn");
  if (state.authRequired) {
    uChip.textContent = "Tài khoản: " + (state.username || "admin");
    uChip.classList.remove("hidden");
    lOut.classList.remove("hidden");
  } else {
    uChip.classList.add("hidden");
    lOut.classList.add("hidden");
  }
  loadOverview();
  loadAppeals().catch(() => {});
  loadQueriesList().catch(() => {});
}

async function submitLogin(ev) {
  ev.preventDefault();
  const btn = document.getElementById("loginBtn");
  const errBox = document.getElementById("loginErr");
  const username = document.getElementById("loginUser").value.trim();
  const password = document.getElementById("loginPass").value;
  errBox.innerHTML = "";
  btn.disabled = true;
  try {
    const d = await API("/api/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, password, role: state.loginRole })
    });
    state.authenticated = true;
    state.role = d.role || state.loginRole;
    state.username = d.username || username;
    state.fullName = d.full_name || "";
    state.studentCode = d.student_code || username;
    document.getElementById("loginPass").value = "";
    if (state.role === "student") {
      enterStudentView();
    } else {
      enterStaffView();
    }
    toast("Đăng nhập thành công.", "ok");
  } catch (e) {
    errBox.innerHTML = `<div class="callout err">${esc(e.message)}</div>`;
  } finally {
    btn.disabled = false;
  }
}

async function doLogout() {
  try { await API("/api/auth/logout", { method: "POST" }); } catch (_) {}
  state.authenticated = false;
  showAuthScreen();
  toast("Đã đăng xuất.", "info");
}

/* Student Portal Logic */
function switchStuTab(idx, btn) {
  state.stab = idx;
  document.querySelectorAll('#studentView .tab-btn').forEach(b => b.classList.remove("active"));
  if (btn) btn.classList.add("active");
  document.querySelectorAll('#studentView .panel').forEach(p => p.classList.remove("active"));
  document.getElementById("stab" + idx).classList.add("active");
}

function stuQuerySuffix() {
  return state.authRequired ? "" : ("?code=" + encodeURIComponent(state.studentCode));
}

async function loadStudentPortal(codeOpt) {
  if (codeOpt) state.studentCode = codeOpt;
  const asOfInput = document.getElementById("stuAsOfDate");
  const asOf = (asOfInput && asOfInput.value) ? asOfInput.value : "2026-12-26";
  const baseUrl = state.authRequired ? "/api/student/me?" : ("/api/student/me?code=" + encodeURIComponent(state.studentCode) + "&");
  const d = await API(baseUrl + "as_of=" + encodeURIComponent(asOf));
  state.studentCode = d.student_code || state.studentCode;
  state.stuScores = d.scores || [];
  document.getElementById("stuHeaderChip").textContent = `${d.person.full_name} (${state.studentCode})`;

  const pol = d.deadline_policy || null;
  if (pol) {
    document.getElementById("stuDeadlineHeadline").innerHTML = `Học kỳ hiện tại: <code>20261</code> · Thời hạn phúc khảo: <b>${Number(pol.duration_days)} ngày làm việc</b> (trừ T7, CN &amp; lễ)`;
  }
  document.getElementById("stuPolicyBox").innerHTML = renderPolicyCalloutHtml(pol, d.holidays || []);

  const chips = (d.identifiers || []).map(i => `<span class="chip">${esc(i.system_name)}: <b>${esc(i.external_code)}</b></span>`).join(" ");
  document.getElementById("stuProfileBar").innerHTML = `
    <div class="id-strip">
      <div><b>${esc(d.person.full_name)}</b> · <span class="muted">${esc(d.person.email)}</span> · <span class="muted">Ngày sinh: ${esc(d.person.birth_date)}</span></div>
      <div class="row">${chips}</div>
    </div>`;

  const scores = state.stuScores;
  if (!scores.some(s => Number(s.score_id) === Number(state.stuSelectedScoreId))) {
    state.stuSelectedScoreId = scores.length ? Number(scores[0].score_id) : null;
  }
  renderStudentScoresTable(asOf);

  renderTable(document.getElementById("stuAppealsTbl"), d.appeals || []);
  renderTable(document.getElementById("stuDiplomasTbl"), d.diplomas || []);
  renderTable(document.getElementById("stuComplaintsTbl"), d.complaints || []);

  const unitSel = document.getElementById("compUnit");
  unitSel.innerHTML = '<option value="">-- Không chọn cụ thể --</option>' + (d.units || []).map(u => `<option value="${Number(u.unit_id)}">${esc(u.unit_name)}</option>`).join("");

  const gateMsg = document.getElementById("stuCompGateMsg");
  const compBtn = document.getElementById("compSubmitBtn");
  if (!d.migrated) {
    gateMsg.innerHTML = '<div class="callout warn">Chức năng Tiếp công dân &amp; Khiếu nại trực tuyến hiện chưa mở tiếp nhận. Vui lòng liên hệ trực tiếp Phòng Quản lý chất lượng và Tuân thủ.</div>';
    compBtn.disabled = true;
  } else {
    gateMsg.innerHTML = "";
    compBtn.disabled = false;
  }
}

function selectStudentScore(scoreId) {
  state.stuSelectedScoreId = Number(scoreId);
  const asOf = (document.getElementById("stuAsOfDate").value || "2026-12-26");
  renderStudentScoresTable(asOf);
}

function renderStudentScoresTable(asOf) {
  const scores = state.stuScores || [];
  let sHtml = '<table><thead><tr><th>Học phần</th><th>Kỳ</th><th class="num">Điểm gốc</th><th>Công bố</th><th>Hạn chót</th><th>Trạng thái</th><th>Nộp phúc khảo</th></tr></thead><tbody>';
  for (const s of scores) {
    const sid = Number(s.score_id);
    const isSel = sid === Number(state.stuSelectedScoreId);
    let badge = '<span class="tag completed">Còn hạn</span>';
    if (s.already_appealed) badge = '<span class="tag forwarded">Đã nộp đơn</span>';
    else if (s.deadline_status === "before_publish") badge = '<span class="tag processing">Trước ngày công bố</span>';
    else if (s.is_expired) badge = '<span class="tag need_info">Đã quá hạn</span>';

    let btn = '<span class="muted">Đã tiếp nhận</span>';
    if (!s.already_appealed) {
      if (s.eligible) {
        btn = `<button class="btn sm ok" onclick="event.stopPropagation(); submitStudentAppeal(${sid})">Nộp phúc khảo</button>`;
      } else if (s.deadline_status === "before_publish") {
        btn = '<button class="btn sm" disabled title="Chưa đến ngày công bố điểm">Chưa mở nộp</button>';
      } else {
        btn = '<button class="btn sm" disabled title="Đã quá thời hạn 5 ngày làm việc kể từ ngày công bố điểm">Hết hạn nộp</button>';
      }
    }
    const skipCnt = (s.skipped_dates || []).length;
    const dlCell = `<code>${esc(s.deadline_date)}</code>` + (skipCnt ? `<div class="muted">Bỏ qua ${skipCnt} ngày nghỉ</div>` : "");
    sHtml += `<tr class="${isSel ? "row-selected" : ""}" style="cursor:pointer;" onclick="selectStudentScore(${sid})"><td><b>${esc(s.course_code)}</b> — ${esc(s.course_name)}</td><td><code>${esc(s.term)}</code></td><td class="num"><b>${esc(s.original_grade)}</b></td><td><code>${esc(s.published_at)}</code></td><td>${dlCell}</td><td>${badge}</td><td>${btn}</td></tr>`;
  }
  sHtml += "</tbody></table>";
  document.getElementById("stuScoreBox").innerHTML = scores.length ? sHtml : '<div class="muted">Chưa có dữ liệu điểm thi.</div>';
  const activeScore = scores.find(s => Number(s.score_id) === Number(state.stuSelectedScoreId)) || scores[0] || null;
  document.getElementById("stuBreakdownBox").innerHTML = renderDeadlineBreakdownHtml(activeScore, asOf);
}

async function submitStudentAppeal(scoreId) {
  const msg = document.getElementById("stuScoreMsg");
  const reason = (document.getElementById("stuAppealReason").value || "").trim() || "Đề nghị phúc khảo điểm bài thi kết thúc học phần";
  const subDate = (document.getElementById("stuAsOfDate").value || "2026-12-26");
  msg.innerHTML = "";
  try {
    const res = await API("/api/student/appeals" + stuQuerySuffix(), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ score_id: scoreId, reason, submitted_date: subDate })
    });
    msg.innerHTML = `<div class="callout ok">Đã gửi đơn phúc khảo #${res.request_id} thành công! Chuyển sang tab <b>Đơn của tôi</b> để theo dõi kết quả.</div>`;
    toast(`Đã nộp đơn phúc khảo #${res.request_id}`, "ok");
    await loadStudentPortal();
  } catch (e) {
    const p = e.payload || {};
    const extra = p.deadline_date ? `<div class="muted" style="margin-top:4px;">Công bố: <code>${esc(p.published_at)}</code> · Hạn chót: <code>${esc(p.deadline_date)}</code> · Ngày nộp: <code>${esc(p.submitted_date)}</code></div>` : "";
    msg.innerHTML = `<div class="callout err"><b>Không thể nộp đơn:</b> ${esc(e.message)}${extra}</div>`;
  }
}

async function submitStudentComplaint(ev) {
  ev.preventDefault();
  const msg = document.getElementById("stuCompMsg");
  const unitRaw = document.getElementById("compUnit").value;
  msg.innerHTML = "";
  try {
    const res = await API("/api/student/complaints" + stuQuerySuffix(), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        category: document.getElementById("compCategory").value,
        accused_unit_id: unitRaw ? Number(unitRaw) : null,
        is_anonymous: document.getElementById("compAnon").checked,
        summary: document.getElementById("compSummary").value.trim()
      })
    });
    document.getElementById("compSummary").value = "";
    msg.innerHTML = `<div class="callout ok">Đã tiếp nhận phản ánh #${res.request_id}.</div>`;
    toast("Đã gửi phản ánh tới Phòng QLCL&TT.", "ok");
    await loadStudentPortal();
  } catch (e) {
    msg.innerHTML = `<div class="callout err">${esc(e.message)}</div>`;
  }
}

/* Staff SQL & Table Helpers */
function highlightSql(sqlText) {
  let s = String(sqlText || "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
  const tokens = [];
  const stash = (cls, txt) => {
    const id = "\x00T" + tokens.length + "\x00";
    tokens.push(`<span class="${cls}">${txt}</span>`);
    return id;
  };
  s = s.replace(/--[^\n]*/g, m => stash("sql-cmt", m));
  s = s.replace(/'(?:''|[^'])*'/g, m => stash("sql-str", m));
  s = s.replace(/\b(SELECT|FROM|WHERE|JOIN|LEFT|RIGHT|INNER|ON|GROUP|BY|ORDER|HAVING|LIMIT|AS|AND|OR|NOT|IS|NULL|IN|EXISTS|CASE|WHEN|THEN|ELSE|END|INSERT|INTO|VALUES|UPDATE|SET|DELETE|CREATE|TABLE|ALTER|ADD|COLUMN|IF|DISTINCT|UNION|ALL|DESC|ASC|BEGIN|COMMIT)\b/gi, m => `<span class="sql-kw">${m.toUpperCase()}</span>`);
  s = s.replace(/\b(COUNT|SUM|AVG|MIN|MAX|COALESCE|ROUND|DATE|STRING_AGG|GROUP_CONCAT|NOW|TO_CHAR)\b(?=\s*\()/gi, m => `<span class="sql-fn">${m.toUpperCase()}</span>`);
  s = s.replace(/\b(\d+(?:\.\d+)?)\b/g, '<span class="sql-num">$1</span>');
  return s.replace(/\x00T(\d+)\x00/g, (_, idx) => tokens[Number(idx)]);
}

function isNumericCol(col, rows) {
  if (/^(row_count|elapsed_ms|count|credits|year|semester|reminder_count|days_overdue|total|passed|score)$/i.test(col) || /(_id|_score|_grade|_pct)$/i.test(col)) {
    return true;
  }
  const sample = rows.find(r => r[col] !== null && r[col] !== undefined);
  return sample ? typeof sample[col] === "number" : false;
}

function renderTable(el, rows, extraFormatter) {
  if (!rows || !rows.length) {
    el.innerHTML = '<tbody><tr><td class="muted">Không có dữ liệu.</td></tr></tbody>';
    return;
  }
  const cols = Object.keys(rows[0]);
  const numFlags = cols.map(c => isNumericCol(c, rows));
  let html = "<thead><tr>" + cols.map((c, i) => `<th class="${numFlags[i] ? "num" : ""}">${esc(c)}</th>`).join("") + (extraFormatter ? "<th>Thao tác</th>" : "") + "</tr></thead><tbody>";
  for (const r of rows) {
    html += "<tr>" + cols.map((c, i) => {
      const val = r[c];
      if ((c === "status" || c === "trạng_thái") && val) {
        return `<td><span class="tag ${esc(String(val).toLowerCase())}">${esc(val)}</span></td>`;
      }
      return `<td class="${numFlags[i] ? "num" : ""}">${esc(val)}</td>`;
    }).join("");
    if (extraFormatter) html += "<td>" + extraFormatter(r) + "</td>";
    html += "</tr>";
  }
  html += "</tbody>";
  el.innerHTML = html;
}

function switchTab(idx, btn) {
  state.tab = idx;
  document.querySelectorAll("#appView .tab-btn").forEach(b => b.classList.remove("active"));
  const tBtn = btn || document.querySelector(`#appView .tab-btn[data-tab="${idx}"]`);
  if (tBtn) tBtn.classList.add("active");
  document.querySelectorAll("#appView .panel").forEach(p => p.classList.remove("active"));
  document.getElementById("tab" + idx).classList.add("active");
  if (idx === 0) loadOverview();
  if (idx === 1) {
    ensurePoliciesLoaded();
    loadAppeals();
    if ((document.getElementById("lookupCode").value || "").trim()) {
      doLookup();
    } else {
      document.getElementById("lookupResult").innerHTML = '<div class="muted" style="margin-top:10px;">Nhập mã sinh viên hoặc mã cán bộ để tra cứu thông tin liên thông từ Edusoft, HRM, AIS.</div>';
      document.getElementById("staffBreakdownBox").innerHTML = "";
    }
    loadAudit();
  }
  if (idx === 2) loadQueriesList();
  if (idx === 3) loadMigrationView();
}

async function loadHealth() {
  const h = await API("/api/health");
  document.getElementById("engineBadge").textContent = "Hệ thống trực tuyến";
  const mb = document.getElementById("migBadge");
  const dot = document.getElementById("engineDot");
  if (h.migrated) {
    mb.textContent = "5 phân hệ (đầy đủ)";
    mb.className = "pill-stat ok";
    dot.className = "dot";
  } else {
    mb.textContent = "4 phân hệ hoạt động";
    mb.className = "pill-stat warn";
    dot.className = "dot warn";
  }
}

function renderDistBars(containerId, rows, labelMap, useStatusColor) {
  const box = document.getElementById(containerId);
  if (!rows || !rows.length) { box.innerHTML = '<div class="muted">Không có dữ liệu.</div>'; return; }
  const total = rows.reduce((acc, r) => acc + Number(r.count || 0), 0) || 1;
  box.innerHTML = rows.map(r => {
    const key = r.status || r.type || "";
    const cnt = Number(r.count || 0);
    const pct = Math.round((cnt / total) * 100);
    const cls = useStatusColor ? ("s-" + key) : "";
    return `
      <div>
        <div class="dist-meta">
          <span><b>${esc(labelMap[key] || key)}</b> <code>${esc(key)}</code></span>
          <span class="dist-val">${cnt} (${pct}%)</span>
        </div>
        <div class="bar-track"><div class="bar-fill ${esc(cls)}" style="width:${pct}%"></div></div>
      </div>`;
  }).join("");
}

async function loadOverview() {
  await loadHealth();
  const [ov, erd] = await Promise.all([API("/api/overview"), API("/api/erd")]);
  await ensurePoliciesLoaded();
  const kpis = [
    ["Phân hệ dữ liệu", ov.table_count, ov.table_count >= 23 ? "Đầy đủ 5 mảng nghiệp vụ" : "4 mảng nghiệp vụ chính", false],
    ["Tổng hồ sơ tiếp nhận", ov.request_count, "Quản lý tập trung toàn trường", false],
    ["Đơn vị đang trễ hạn", ov.overdue_count, "Cần đôn đốc phản hồi", Number(ov.overdue_count) > 0],
    ["Minh chứng kiểm định", ov.evidence_count, "Dùng chung cho nhiều tiêu chí", false]
  ];
  document.getElementById("kpiGrid").innerHTML = kpis.map(k => `
    <div class="kpi-cell">
      <div class="kpi-lbl">${esc(k[0])}</div>
      <div class="kpi-num ${k[3] ? "alert-txt" : ""}">${esc(k[1])}</div>
      <div class="kpi-sub">${esc(k[2])}</div>
    </div>`).join("");

  renderDistBars("statusDist", ov.by_status, STATUS_LABELS, true);
  renderDistBars("typeDist", ov.by_type, TYPE_LABELS, false);

  state.erdRaw = erd.mermaid;
  state.erdParsed = parseMermaidErd(erd.mermaid);
  document.getElementById("erdBox").textContent = erd.mermaid;
  document.getElementById("erdStatsTag").textContent = `${state.erdParsed.tables.length} bảng · ${state.erdParsed.rels.length} liên kết`;
  renderErdVisual();
}

function parseMermaidErd(mmd) {
  const tables = [];
  const rels = [];
  let cur = null;
  for (const raw of String(mmd || "").split(/\r?\n/)) {
    const line = raw.trim();
    if (!line || line === "erDiagram") continue;
    const om = line.match(/^([A-Za-z0-9_]+)\s*\{$/);
    if (om) { cur = { name: om[1], cols: [] }; tables.push(cur); continue; }
    if (line === "}") { cur = null; continue; }
    if (cur) {
      const cm = line.match(/^(\S+)\s+(\S+)(?:\s+"([^"]*)")?$/);
      if (cm) cur.cols.push({ type: cm[1], name: cm[2], key: cm[3] || "" });
      continue;
    }
    const rm = line.match(/^([A-Za-z0-9_]+)\s+\|\|--o\{\s+([A-Za-z0-9_]+)\s*:\s*"([^"]+)"/);
    if (rm) rels.push({ parent: rm[1], child: rm[2], col: rm[3] });
  }
  return { tables, rels };
}

function setErdMode(mode) {
  document.getElementById("erdModeVisualBtn").classList.toggle("active", mode === "visual");
  document.getElementById("erdModeRawBtn").classList.toggle("active", mode === "raw");
  document.getElementById("erdVisualPane").classList.toggle("hidden", mode !== "visual");
  document.getElementById("erdRawPane").classList.toggle("hidden", mode !== "raw");
}

function selectErdTable(name) {
  state.selectedErdTable = state.selectedErdTable === name ? null : name;
  renderErdVisual();
}

function renderErdVisual() {
  const { tables, rels } = state.erdParsed;
  const q = (document.getElementById("erdFilter").value || "").trim().toLowerCase();
  const focusBar = document.getElementById("erdFocusBar");
  const layersBox = document.getElementById("erdLayers");
  const sel = state.selectedErdTable;
  const relSet = new Set();
  const refs = [];
  if (sel) {
    relSet.add(sel);
    for (const r of rels) {
      if (r.child === sel) { relSet.add(r.parent); refs.push(`${r.col} -> ${r.parent}`); }
      if (r.parent === sel) { relSet.add(r.child); refs.push(`${r.child}.${r.col}`); }
    }
    focusBar.className = "erd-focus-bar";
    focusBar.innerHTML = `<div><b>Đang chọn <code>${esc(sel)}</code></b>${refs.length ? ` · Liên kết: <code>${esc(refs.join(", "))}</code>` : ""}</div><button class="btn sm" onclick="selectErdTable('${esc(sel)}')">Bỏ chọn</button>`;
  } else {
    focusBar.className = "hidden";
  }

  const groups = [
    { title: "Tầng 1 — Bảng trung tâm (core_* & fact_request)", test: n => n.startsWith("core_") || n === "fact_request" },
    { title: "Tầng 2 — Tham chiếu QLĐT (ug_*)", test: n => n.startsWith("ug_") },
    { title: "Tầng 3 — Nghiệp vụ QC (qc_*)", test: n => n.startsWith("qc_") && n !== "qc_complaint" },
    { title: "Tầng 4 — Tiếp công dân & Khiếu nại", test: n => n === "qc_complaint" }
  ];
  layersBox.innerHTML = groups.map(g => {
    const matched = tables.filter(t => g.test(t.name) && (!q || t.name.toLowerCase().includes(q) || t.cols.some(c => c.name.toLowerCase().includes(q))));
    if (!matched.length) return "";
    return `<div><div class="erd-layer-hd"><span>${esc(g.title)}</span><span>${matched.length} bảng</span></div><div class="erd-grid">${matched.map(t => {
      const cls = sel ? (t.name === sel ? "selected" : (relSet.has(t.name) ? "related" : "dimmed")) : "";
      const colsHtml = t.cols.map(c => `<div class="erd-col"><span>${esc(c.name)}</span><span>${c.key.includes("PK") ? '<span class="ktag pk">PK</span>' : ""}${c.key.includes("FK") ? '<span class="ktag fk">FK</span>' : ""}</span></div>`).join("");
      return `<div class="erd-tbl ${cls}" onclick="selectErdTable('${esc(t.name)}')"><div class="erd-tbl-hd"><span>${esc(t.name)}</span><span class="muted">${t.cols.length} cột</span></div><div class="erd-cols">${colsHtml}</div></div>`;
    }).join("")}</div></div>`;
  }).join("") || '<div class="muted">Không tìm thấy bảng phù hợp.</div>';
}

function copyErd() {
  navigator.clipboard.writeText(state.erdRaw || document.getElementById("erdBox").textContent);
  toast("Đã sao chép mã Mermaid ERD.", "ok");
}

function downloadErd() {
  const blob = new Blob([state.erdRaw || document.getElementById("erdBox").textContent], { type: "text/plain;charset=utf-8" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = "ftu_qc_3nf_erd.mmd";
  a.click();
  URL.revokeObjectURL(a.href);
}

/* Staff Appeals & Lookup */
function onStaffDateChange() {
  if ((document.getElementById("lookupCode").value || "").trim()) {
    doLookup();
  }
}

function selectLookupScore(scoreId) {
  state.lookupSelectedScoreId = Number(scoreId);
  const sel = document.getElementById("scoreSelect");
  if (sel) sel.value = String(scoreId);
  renderLookupScoresAndBreakdown();
}

function renderLookupScoresAndBreakdown() {
  const scores = state.lookupScores || [];
  const asOf = (document.getElementById("submitDate").value || "2026-12-26");
  const tbody = document.getElementById("lookupScoresTbody");
  if (tbody) {
    tbody.innerHTML = scores.map(s => {
      const sid = Number(s.score_id);
      const isSel = sid === Number(state.lookupSelectedScoreId);
      let badge = '<span class="tag completed">Còn hạn</span>';
      if (s.already_appealed) badge = '<span class="tag forwarded">Đã nộp đơn</span>';
      else if (s.deadline_status === "before_publish") badge = '<span class="tag processing">Trước ngày công bố</span>';
      else if (s.is_expired) badge = '<span class="tag need_info">Đã quá hạn</span>';
      const btn = s.already_appealed
        ? '<span class="muted">Đã tiếp nhận</span>'
        : `<button class="btn sm ${s.eligible ? "ok" : ""}" onclick="event.stopPropagation(); submitAppeal(${sid})">Tiếp nhận đơn (Một cửa)</button>`;
      const skipCnt = (s.skipped_dates || []).length;
      const dlCell = `<code>${esc(s.deadline_date)}</code>` + (skipCnt ? `<div class="muted">Bỏ qua ${skipCnt} ngày nghỉ</div>` : "");
      return `<tr class="${isSel ? "row-selected" : ""}" style="cursor:pointer;" onclick="selectLookupScore(${sid})"><td class="num">${sid}</td><td><b>${esc(s.course_code)}</b> — ${esc(s.course_name)}</td><td><code>${esc(s.term)}</code></td><td class="num"><b>${esc(s.original_grade)}</b></td><td><code>${esc(s.published_at)}</code></td><td>${dlCell}</td><td>${badge}</td><td>${btn}</td></tr>`;
    }).join("");
  }
  const activeScore = scores.find(s => Number(s.score_id) === Number(state.lookupSelectedScoreId)) || scores[0] || null;
  document.getElementById("staffBreakdownBox").innerHTML = renderDeadlineBreakdownHtml(activeScore, asOf);
}

async function doLookup() {
  const code = document.getElementById("lookupCode").value.trim();
  const asOf = (document.getElementById("submitDate").value || "2026-12-26");
  const box = document.getElementById("lookupResult");
  const msg = document.getElementById("lookupMsg");
  msg.innerHTML = "";
  if (!code) {
    state.lookupScores = [];
    state.lookupSelectedScoreId = null;
    box.innerHTML = '<div class="muted" style="margin-top:10px;">Nhập mã sinh viên hoặc mã cán bộ để tra cứu thông tin liên thông từ Edusoft, HRM, AIS.</div>';
    document.getElementById("staffBreakdownBox").innerHTML = "";
    return;
  }
  try {
    const d = await API("/api/lookup?code=" + encodeURIComponent(code) + "&as_of=" + encodeURIComponent(asOf));
    if (d.deadline_policy) {
      document.getElementById("staffPolicyBox").innerHTML = renderPolicyCalloutHtml(d.deadline_policy, d.holidays || state.holidays);
    }
    const chips = d.identifiers.map(i => `<span class="chip">${esc(i.system_name)}: <b>${esc(i.external_code)}</b></span>`).join(" ");
    let html = `<div class="id-strip"><div><b>${esc(d.person.full_name)}</b> · <span class="muted">${esc(d.person.email)}</span></div><div class="row">${chips}</div></div>`;
    state.lookupScores = d.scores || [];
    if (state.lookupScores.length) {
      if (!state.lookupScores.some(s => Number(s.score_id) === Number(state.lookupSelectedScoreId))) {
        state.lookupSelectedScoreId = Number(state.lookupScores[0].score_id);
      }
      const opts = state.lookupScores.map(s => `<option value="${Number(s.score_id)}" ${Number(s.score_id) === Number(state.lookupSelectedScoreId) ? "selected" : ""}>#${Number(s.score_id)} · ${esc(s.course_code)} — Công bố ${esc(s.published_at)} (Hạn ${esc(s.deadline_date)})</option>`).join("");
      html += `<div class="row" style="margin:8px 0;"><label for="scoreSelect" class="muted" style="font-weight:600;">Xem phân tích hạn cho học phần:</label><select id="scoreSelect" onchange="selectLookupScore(this.value)">${opts}</select></div>`;
      html += `<div class="tbl-wrap"><table><thead><tr><th class="num">ID</th><th>Học phần</th><th>Kỳ</th><th class="num">Điểm gốc</th><th>Ngày công bố</th><th>Hạn chót</th><th>Trạng thái</th><th>Thao tác</th></tr></thead><tbody id="lookupScoresTbody"></tbody></table></div>`;
    } else {
      state.lookupSelectedScoreId = null;
    }
    box.innerHTML = html;
    renderLookupScoresAndBreakdown();
  } catch (e) {
    state.lookupScores = [];
    state.lookupSelectedScoreId = null;
    box.innerHTML = "";
    document.getElementById("staffBreakdownBox").innerHTML = "";
    msg.innerHTML = `<div class="callout err">${esc(e.message)}</div>`;
  }
}

async function submitAppeal(scoreId) {
  const msg = document.getElementById("lookupMsg");
  const subDate = (document.getElementById("submitDate").value || "2026-12-26");
  try {
    const res = await API("/api/appeals", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ score_id: scoreId, reason: "Đề nghị rà soát lại điểm bài thi kết thúc học phần", submitted_date: subDate })
    });
    msg.innerHTML = `<div class="callout ok">Đã tiếp nhận đơn phúc khảo #${res.request_id} (hạn chót: <code>${esc(res.deadline_date || "")}</code>).</div>`;
    toast(`Đã nộp đơn #${res.request_id}`, "ok");
    await doLookup();
    await loadAppeals();
  } catch (e) {
    const p = e.payload || {};
    const skipStr = (p.skipped_dates || []).length
      ? " · Đã bỏ qua: " + p.skipped_dates.map(d => `${fmtShortDate(d.date)} (${d.reason})`).join(", ")
      : "";
    const detailLine = p.deadline_date
      ? `<div class="muted" style="margin-top:4px;">Ngày công bố: <code>${esc(p.published_at)}</code> · Hạn chót: <code>${esc(p.deadline_date)}</code> · Ngày nộp: <code>${esc(p.submitted_date)}</code>${esc(skipStr)}</div>`
      : "";
    msg.innerHTML = `<div class="callout err"><b>Không thể tiếp nhận đơn:</b> ${esc(e.message)}${detailLine}</div>`;
  }
}

function setAppealFilter(f, btn) {
  state.appealFilter = f;
  document.querySelectorAll("#appealFilterSeg button").forEach(b => b.classList.remove("active"));
  if (btn) btn.classList.add("active");
  renderAppealsTable();
}

function renderAppealsTable() {
  let rows = state.appeals || [];
  if (state.appealFilter === "open") rows = rows.filter(r => r.status !== "completed");
  if (state.appealFilter === "completed") rows = rows.filter(r => r.status === "completed");
  renderTable(document.getElementById("appealsTbl"), rows, r => {
    const rid = Number(r.request_id);
    if (r.status === "completed") return '<span class="muted">Đã hoàn tất</span>';
    return `
      <div class="row" style="flex-wrap:nowrap;">
        <button class="btn sm" onclick="forwardReq(${rid})">Chuyển Khoa</button>
        <button class="btn sm" onclick="tryComplete(${rid})">Hoàn tất</button>
        <input type="number" step="0.25" min="0" max="10" value="8.0" id="sc_${rid}" style="width:66px;padding:3px 6px;">
        <button class="btn sm ok" onclick="approveReq(${rid})">Phê duyệt</button>
      </div>`;
  });
}

async function loadAppeals() {
  const d = await API("/api/appeals");
  state.appeals = d.rows || [];
  renderAppealsTable();
}

async function forwardReq(rid) {
  const msg = document.getElementById("appealMsg");
  try {
    const d = await API(`/api/requests/${rid}/forward`, { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
    msg.innerHTML = `<div class="callout ok">${esc(d.message)}</div>`;
    toast(d.message, "ok");
    await loadAppeals();
    await loadAudit();
  } catch (e) {
    msg.innerHTML = `<div class="callout err">${esc(e.message)}</div>`;
  }
}

async function tryComplete(rid) {
  const msg = document.getElementById("appealMsg");
  try {
    const d = await API(`/api/requests/${rid}/complete`, { method: "POST" });
    msg.innerHTML = `<div class="callout ok">${esc(d.message)}</div>`;
    await loadAppeals();
    await loadAudit();
  } catch (e) {
    msg.innerHTML = `<div class="callout err"><b>Không thể hoàn tất hồ sơ:</b> ${esc(e.message)}</div>`;
  }
}

async function approveReq(rid) {
  const msg = document.getElementById("appealMsg");
  const val = parseFloat(document.getElementById("sc_" + rid).value);
  try {
    const d = await API(`/api/requests/${rid}/approve`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ regraded_score: val, comment: "Khoa đã chấm lại & Phòng QLCL&TT phê duyệt" })
    });
    msg.innerHTML = `<div class="callout ok">${esc(d.message)}</div>`;
    toast(`Đã phê duyệt đơn #${rid}`, "ok");
    await loadAppeals();
    await loadAudit();
  } catch (e) {
    msg.innerHTML = `<div class="callout err">${esc(e.message)}</div>`;
  }
}

async function loadAudit() {
  const d = await API("/api/audit");
  const rows = d.rows || [];
  document.getElementById("auditCntTag").textContent = rows.length + " bản ghi";
  renderTable(document.getElementById("auditTbl"), rows);
}

/* Tab 2: Queries */
function renderQueryList() {
  const box = document.getElementById("queryList");
  const f = (document.getElementById("querySearch").value || "").trim().toLowerCase();
  const match = q => !f || q.code.toLowerCase().includes(f) || q.title.toLowerCase().includes(f);
  const ops = state.queries.filter(q => q.code.startsWith("OP-") && match(q));
  const qs = state.queries.filter(q => q.code.startsWith("Q-") && match(q));
  const mkBtn = q => `<button class="q-item ${q.code === state.activeQueryCode ? "active" : ""}" ${q.locked ? "disabled" : ""} onclick="runQuery('${esc(q.code)}')"><span class="q-code">${esc(q.code)}</span><span>${esc(q.title)}${q.locked ? ' <span class="tag need_info">Chưa kích hoạt</span>' : ""}</span></button>`;
  let html = "";
  if (ops.length) html += `<div class="q-group-lbl">Báo cáo nghiệp vụ (${ops.length})</div>` + ops.map(mkBtn).join("");
  if (qs.length) html += `<div class="q-group-lbl">Tra cứu nhanh (${qs.length})</div>` + qs.map(mkBtn).join("");
  box.innerHTML = html || '<div class="muted">Không có mục phù hợp.</div>';
}

async function loadQueriesList() {
  const d = await API("/api/queries");
  state.queries = d.queries || [];
  renderQueryList();
  if (!state.activeQueryCode && state.queries.length) {
    const first = state.queries.find(q => !q.locked);
    if (first) runQuery(first.code);
  }
}

async function runQuery(code) {
  state.activeQueryCode = code;
  renderQueryList();
  document.getElementById("qErr").innerHTML = "";
  document.getElementById("qRowFilter").value = "";
  try {
    const d = await API("/api/queries/" + encodeURIComponent(code));
    state.activeQueryData = d;
    document.getElementById("qTitle").textContent = `${d.code} — ${d.title}`;
    document.getElementById("qMeta").textContent = `${d.row_count} dòng kết quả · ${d.elapsed_ms} ms`;
    document.getElementById("qSql").innerHTML = highlightSql(d.sql);
    renderTable(document.getElementById("qTbl"), d.rows);
  } catch (e) {
    document.getElementById("qErr").innerHTML = `<div class="callout err">${esc(e.message)}</div>`;
    document.getElementById("qTbl").innerHTML = "";
  }
}

function filterQueryRows() {
  if (!state.activeQueryData) return;
  const term = (document.getElementById("qRowFilter").value || "").trim().toLowerCase();
  const rows = state.activeQueryData.rows || [];
  renderTable(document.getElementById("qTbl"), term ? rows.filter(r => Object.values(r).some(v => v !== null && String(v).toLowerCase().includes(term))) : rows);
}

function copyQuerySql() {
  if (!state.activeQueryData) return;
  navigator.clipboard.writeText(state.activeQueryData.sql);
  toast(`Đã sao chép SQL của ${state.activeQueryData.code}.`, "ok");
}

function exportQueryCsv() {
  const d = state.activeQueryData;
  if (!d || !d.rows || !d.rows.length) { toast("Chưa có dữ liệu để tải.", "err"); return; }
  const cols = Object.keys(d.rows[0]);
  const cell = v => `"${String(v ?? "").replace(/"/g, '""')}"`;
  const lines = [cols.map(cell).join(",")];
  for (const r of d.rows) lines.push(cols.map(c => cell(r[c])).join(","));
  const blob = new Blob(["\uFEFF" + lines.join("\r\n")], { type: "text/csv;charset=utf-8" });
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = `${d.code.toLowerCase()}.csv`;
  a.click();
  URL.revokeObjectURL(a.href);
}

/* Tab 3: System Admin */
async function loadMigrationView() {
  await loadHealth();
  const d = await API("/api/migration");
  document.getElementById("migSql").innerHTML = highlightSql(d.sql);
  const btn = document.getElementById("migBtn");
  btn.disabled = !!d.migrated;
  btn.textContent = d.migrated ? "Đã kích hoạt" : "Kích hoạt phân hệ";
}

async function applyMigration() {
  const msg = document.getElementById("migMsg");
  try {
    const d = await API("/api/migrate", { method: "POST" });
    msg.innerHTML = `<div class="callout ok">${esc(d.message)}</div>`;
    toast("Đã kích hoạt phân hệ Tiếp công dân & Khiếu nại.", "ok");
    await loadMigrationView();
    await loadOverview();
  } catch (e) {
    msg.innerHTML = `<div class="callout err">${esc(e.message)}</div>`;
  }
}

async function runTests() {
  const sum = document.getElementById("testSummary");
  const btn = document.getElementById("runTestsBtn");
  btn.disabled = true;
  sum.innerHTML = '<div class="callout warn">Đang kiểm tra toàn vẹn dữ liệu hệ thống...</div>';
  try {
    const d = await API("/api/tests", { method: "POST" });
    const pct = d.total ? Math.round((d.passed / d.total) * 100) : 0;
    sum.innerHTML = `<div class="callout ${d.passed === d.total ? "ok" : "err"}"><b>Đạt ${d.passed}/${d.total} tiêu chí kiểm tra (${d.elapsed_ms} ms)</b><div class="prog-bar"><div class="prog-ok" style="width:${pct}%"></div><div class="prog-err" style="width:${100 - pct}%"></div></div></div>`;
    renderTable(document.getElementById("testTbl"), d.cases.map(c => ({ nhóm: c.group, mục_kiểm_thử: c.name, trạng_thái: c.ok ? "PASS" : "FAIL", chi_tiết: c.detail })));
    toast(`Kiểm tra hệ thống: đạt ${d.passed}/${d.total} tiêu chí`, d.passed === d.total ? "ok" : "err");
  } catch (e) {
    sum.innerHTML = `<div class="callout err">${esc(e.message)}</div>`;
  } finally {
    btn.disabled = false;
  }
}

/* Reset Modal */
function openResetModal() { document.getElementById("resetBackdrop").classList.add("open"); }
function closeResetModal() { document.getElementById("resetBackdrop").classList.remove("open"); }
async function confirmResetDb() {
  closeResetModal();
  await API("/api/reset", { method: "POST" });
  state.activeQueryCode = null;
  state.activeQueryData = null;
  state.selectedErdTable = null;
  document.getElementById("lookupMsg").innerHTML = "";
  document.getElementById("appealMsg").innerHTML = "";
  document.getElementById("migMsg").innerHTML = "";
  await loadOverview();
  await loadAppeals();
  await loadAudit();
  await loadMigrationView();
  toast("Đã khôi phục dữ liệu hệ thống về trạng thái ban đầu.", "ok");
}

/* Boot: check /api/auth/me */
async function boot() {
  try {
    const me = await API("/api/auth/me");
    state.authRequired = !!me.auth_required;
    state.authenticated = !!me.authenticated;
    state.role = me.role || "staff";
    state.username = me.username || "";
    state.fullName = me.full_name || "";
    state.studentCode = me.student_code || "2311110001";
    if (state.authRequired && !state.authenticated) {
      showAuthScreen();
      return;
    }
    if (state.role === "student") {
      enterStudentView();
    } else {
      enterStaffView();
    }
  } catch (e) {
    showAuthScreen();
  }
}

boot();
</script>
</body>
</html>
"""


def get_conn(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 5000;")
    conn.execute("PRAGMA journal_mode = WAL;")
    return conn


def init_db(db_path: Path, reset: bool = False) -> None:
    if reset:
        for p in (db_path, Path(str(db_path) + "-wal"), Path(str(db_path) + "-shm")):
            if p.exists():
                p.unlink()
    if db_path.exists() and db_path.stat().st_size > 0:
        return
    conn = get_conn(db_path)
    try:
        conn.executescript(SQL_CORE)
        conn.executescript(SQL_EXTERNAL)
        conn.executescript(SQL_QC)
        conn.executescript(SQL_TRIGGERS_VIEWS)
        conn.executescript(SQL_SEED)
        conn.commit()
    finally:
        conn.close()


def is_migrated(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='qc_complaint'"
    ).fetchone()
    return row is not None


def apply_sqlite_migration(conn: sqlite3.Connection) -> None:
    cols = [r["name"] for r in conn.execute("PRAGMA table_info(qc_unit_coordination)").fetchall()]
    if "is_confidential" not in cols:
        conn.execute("ALTER TABLE qc_unit_coordination ADD COLUMN is_confidential INTEGER NULL;")
    conn.executescript(SQL_MIGRATION_001)
    conn.commit()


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


def compute_deadline_breakdown(start_date, policy: dict, holidays: list) -> dict:
    start_dt = dt.date.fromisoformat(str(start_date)) if not isinstance(start_date, dt.date) else start_date
    pol = _normalize_policy(policy)
    hol_map = {h["holiday_date"]: _normalize_holiday(h) for h in holidays}

    duration = pol["duration_days"]
    counting_mode = pol["counting_mode"]
    d = start_dt if pol["include_start_date"] else (start_dt + dt.timedelta(days=1))
    counted = 0
    step = 0
    skipped_dates = []
    compensatory_workdays = []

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


def load_policies_and_holidays(conn: sqlite3.Connection) -> tuple:
    pol_rows = conn.execute(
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
    ).fetchall()
    hol_rows = conn.execute(
        """SELECT holiday_date, holiday_name, calendar_type, is_working_day, note
           FROM core_holiday
           ORDER BY holiday_date"""
    ).fetchall()
    return (
        [_normalize_policy(dict(r)) for r in pol_rows],
        [_normalize_holiday(dict(r)) for r in hol_rows],
    )


def enrich_score_deadlines(scores_raw, grade_policy: dict, holidays: list, as_of_dt: dt.date) -> list:
    scores = []
    for r in scores_raw:
        d = dict(r)
        pub = dt.date.fromisoformat(d["published_at"])
        bd = compute_deadline_breakdown(pub, grade_policy, holidays)
        dl_dt = dt.date.fromisoformat(bd["deadline_date"])
        is_before = as_of_dt < pub
        is_expired = as_of_dt > dl_dt
        d["deadline"] = bd["deadline_date"]
        d["deadline_date"] = bd["deadline_date"]
        d["skipped_dates"] = bd["skipped_dates"]
        d["compensatory_workdays"] = bd["compensatory_workdays"]
        d["counted_working_days"] = bd["counted_working_days"]
        d["total_calendar_span"] = bd["total_calendar_span"]
        d["is_expired"] = is_expired
        d["is_before_publish"] = is_before
        d["eligible"] = (not is_before) and (not is_expired)
        d["deadline_status"] = "before_publish" if is_before else ("expired" if is_expired else "eligible")
        d["already_appealed"] = bool(d["already_appealed"])
        scores.append(d)
    return scores


def add_working_days(start: dt.date, days: int) -> dt.date:
    cur = start
    added = 0
    while added < days:
        cur += dt.timedelta(days=1)
        if cur.weekday() < 5:
            added += 1
    return cur


def generate_mermaid_erd(conn: sqlite3.Connection) -> str:
    tables = [
        r["name"]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
    ]
    lines = ["erDiagram"]
    rels = []
    for tbl in tables:
        lines.append(f"    {tbl} {{")
        fks = conn.execute(f"PRAGMA foreign_key_list({tbl})").fetchall()
        fk_cols = {fk["from"] for fk in fks}
        for col in conn.execute(f"PRAGMA table_info({tbl})").fetchall():
            ctype = (col["type"] or "TEXT").upper()
            cname = col["name"]
            tags = []
            if col["pk"]:
                tags.append("PK")
            if cname in fk_cols:
                tags.append("FK")
            tag_str = f' "{",".join(tags)}"' if tags else ""
            lines.append(f"        {ctype} {cname}{tag_str}")
        lines.append("    }")
        for fk in fks:
            rels.append(f'    {fk["table"]} ||--o{{ {tbl} : "{fk["from"]}"')
    lines.extend(sorted(set(rels)))
    return "\n".join(lines)


def _safe_sqlite_error(exc: Exception) -> str:
    """Return fixed static error messages without leaking raw exception/stack text."""
    raw = str(exc) if exc else ""
    if "Ngay nop don" in raw:
        return "BUSINESS_RULE: Ngay nop don khong duoc truoc ngay cong bo diem."
    if "5 ngay lam viec" in raw:
        return (
            "BUSINESS_RULE: Qua thoi han 5 ngay lam viec ke tu ngay cong bo diem "
            "(khong tinh Thu 7, Chu nhat, ngay nghi le va lich nghi cua Truong)."
        )
    if "core_approval" in raw:
        return "BUSINESS_RULE: Ho so phai duoc phe duyet trong core_approval moi duoc hoan tat."
    if "UNIQUE constraint" in raw:
        return "Vi phạm ràng buộc duy nhất (UNIQUE): dữ liệu đã tồn tại."
    if "FOREIGN KEY constraint" in raw:
        return "Vi phạm khóa ngoại (FOREIGN KEY): dữ liệu tham chiếu không tồn tại."
    if "CHECK constraint" in raw:
        return "Vi phạm ràng buộc kiểm tra (CHECK): giá trị không hợp lệ."
    return "Thao tác vi phạm ràng buộc toàn vẹn dữ liệu."


def run_test_suite() -> dict:
    t0 = time.perf_counter()
    cases = []

    def rec(group: str, name: str, ok: bool, detail: str):
        cases.append({"group": group, "name": name, "ok": ok, "detail": detail})

    with tempfile.TemporaryDirectory() as td:
        tmp_db = Path(td) / "test_sandbox.db"
        init_db(tmp_db, reset=True)
        conn = get_conn(tmp_db)
        try:
            # 1. 4 Negative Tests
            neg = [
                (
                    "Negative Tests",
                    "CHECK điểm thi trong khoảng 0..10 (thử 11.5)",
                    lambda: conn.execute(
                        "INSERT INTO ug_exam_score(student_id, section_id, exam_kind, original_grade, published_at) VALUES (1, 3, 'final_exam', 11.5, '2026-12-23')"
                    ),
                ),
                (
                    "Negative Tests",
                    "UNIQUE mã Edusoft (trùng 2311110001)",
                    lambda: conn.execute(
                        "INSERT INTO core_identifier(person_id, system_name, external_code) VALUES (2, 'Edusoft', '2311110001')"
                    ),
                ),
                (
                    "Negative Tests",
                    "Trigger quá hạn 5 ngày làm việc (2026-12-01 -> 2026-12-26)",
                    lambda: (
                        conn.execute(
                            "INSERT INTO fact_request(request_id, person_id, unit_id, assignee_id, term, type, status) VALUES (901, 1, 1, 8, '20261', 'grade_appeal', 'received')"
                        ),
                        conn.execute(
                            "INSERT INTO qc_grade_appeal(request_id, score_id, reason, submitted_date) VALUES (901, 2, 'Quá hạn test', '2026-12-26')"
                        ),
                    ),
                ),
                (
                    "Negative Tests",
                    "Trigger chặn đóng đơn chưa có phê duyệt (request_id=3)",
                    lambda: conn.execute(
                        "UPDATE fact_request SET status = 'completed' WHERE request_id = 3"
                    ),
                ),
            ]
            for grp, label, fn in neg:
                try:
                    fn()
                    conn.rollback()
                    rec(grp, label, False, "Không chặn được thao tác vi phạm!")
                except sqlite3.IntegrityError as e:
                    conn.rollback()
                    rec(grp, label, True, _safe_sqlite_error(e))

            # 1b. Deadline Policy Engine Tests (T-01..T-06)
            policies_sb, holidays_sb = load_policies_and_holidays(conn)
            gp_sb = next(p for p in policies_sb if p["policy_code"] == "grade_appeal")

            # T-01a: Weekend window (2026-12-23 -> 2026-12-30 valid)
            d1 = conn.execute("SELECT deadline_date FROM vw_exam_score_deadlines WHERE score_id = 1").fetchone()["deadline_date"]
            bd1 = compute_deadline_breakdown("2026-12-23", gp_sb, holidays_sb)
            sk1 = [x["date"] for x in bd1["skipped_dates"]]
            try:
                conn.execute("SAVEPOINT sp_t01a")
                conn.execute("INSERT INTO fact_request(request_id, person_id, unit_id, assignee_id, term, type, status) VALUES (911, 1, 1, 8, '20261', 'grade_appeal', 'received')")
                conn.execute("INSERT INTO qc_grade_appeal(request_id, score_id, reason, submitted_date) VALUES (911, 1, 'T-01a', '2026-12-30')")
                ok_t01a = d1 == "2026-12-30" and bd1["deadline_date"] == "2026-12-30" and sk1 == ["2026-12-26", "2026-12-27"]
                rec("Deadline Policy (T-01..T-06)", "T-01a: Cuối tuần (2026-12-23 -> hạn 2026-12-30, nộp 2026-12-30 hợp lệ)", ok_t01a, f"deadline={d1}, skipped={sk1}")
            except sqlite3.IntegrityError as e:
                rec("Deadline Policy (T-01..T-06)", "T-01a: Cuối tuần (2026-12-23 -> hạn 2026-12-30, nộp 2026-12-30 hợp lệ)", False, _safe_sqlite_error(e))
            finally:
                conn.execute("ROLLBACK TO SAVEPOINT sp_t01a")
                conn.execute("RELEASE SAVEPOINT sp_t01a")

            # T-01b: Weekend window expired (2026-12-31 blocked)
            try:
                conn.execute("SAVEPOINT sp_t01b")
                conn.execute("INSERT INTO fact_request(request_id, person_id, unit_id, assignee_id, term, type, status) VALUES (912, 1, 1, 8, '20261', 'grade_appeal', 'received')")
                conn.execute("INSERT INTO qc_grade_appeal(request_id, score_id, reason, submitted_date) VALUES (912, 1, 'T-01b', '2026-12-31')")
                rec("Deadline Policy (T-01..T-06)", "T-01b: Cuối tuần (2026-12-23 -> nộp 2026-12-31 bị chặn)", False, "Không chặn đơn quá hạn 2026-12-31")
            except sqlite3.IntegrityError as e:
                rec("Deadline Policy (T-01..T-06)", "T-01b: Cuối tuần (2026-12-23 -> nộp 2026-12-31 bị chặn)", True, _safe_sqlite_error(e))
            finally:
                conn.execute("ROLLBACK TO SAVEPOINT sp_t01b")
                conn.execute("RELEASE SAVEPOINT sp_t01b")

            # T-02a: Holiday crossing (2026-12-29 -> 2027-01-06 valid, skips 2027-01-01, 02, 03)
            d8 = conn.execute("SELECT deadline_date FROM vw_exam_score_deadlines WHERE score_id = 8").fetchone()["deadline_date"]
            bd8 = compute_deadline_breakdown("2026-12-29", gp_sb, holidays_sb)
            sk8 = [x["date"] for x in bd8["skipped_dates"]]
            try:
                conn.execute("SAVEPOINT sp_t02a")
                conn.execute("INSERT INTO fact_request(request_id, person_id, unit_id, assignee_id, term, type, status) VALUES (913, 1, 1, 8, '20261', 'grade_appeal', 'received')")
                conn.execute("INSERT INTO qc_grade_appeal(request_id, score_id, reason, submitted_date) VALUES (913, 8, 'T-02a', '2027-01-06')")
                ok_t02a = d8 == "2027-01-06" and bd8["deadline_date"] == "2027-01-06" and sk8 == ["2027-01-01", "2027-01-02", "2027-01-03"]
                rec("Deadline Policy (T-01..T-06)", "T-02a: Xuyên Tết Dương lịch (2026-12-29 -> hạn 2027-01-06, nộp 2027-01-06 hợp lệ)", ok_t02a, f"deadline={d8}, skipped={sk8}")
            except sqlite3.IntegrityError as e:
                rec("Deadline Policy (T-01..T-06)", "T-02a: Xuyên Tết Dương lịch (2026-12-29 -> hạn 2027-01-06, nộp 2027-01-06 hợp lệ)", False, _safe_sqlite_error(e))
            finally:
                conn.execute("ROLLBACK TO SAVEPOINT sp_t02a")
                conn.execute("RELEASE SAVEPOINT sp_t02a")

            # T-02b: Holiday crossing expired (2027-01-07 blocked)
            try:
                conn.execute("SAVEPOINT sp_t02b")
                conn.execute("INSERT INTO fact_request(request_id, person_id, unit_id, assignee_id, term, type, status) VALUES (914, 1, 1, 8, '20261', 'grade_appeal', 'received')")
                conn.execute("INSERT INTO qc_grade_appeal(request_id, score_id, reason, submitted_date) VALUES (914, 8, 'T-02b', '2027-01-07')")
                rec("Deadline Policy (T-01..T-06)", "T-02b: Xuyên Tết Dương lịch (2026-12-29 -> nộp 2027-01-07 bị chặn)", False, "Không chặn đơn quá hạn 2027-01-07")
            except sqlite3.IntegrityError as e:
                rec("Deadline Policy (T-01..T-06)", "T-02b: Xuyên Tết Dương lịch (2026-12-29 -> nộp 2027-01-07 bị chặn)", True, _safe_sqlite_error(e))
            finally:
                conn.execute("ROLLBACK TO SAVEPOINT sp_t02b")
                conn.execute("RELEASE SAVEPOINT sp_t02b")

            # T-03: Compensatory workday override (2027-01-02 Sat -> deadline shifts to 2027-01-05, 2027-01-06 blocked)
            try:
                conn.execute("SAVEPOINT sp_t03")
                conn.execute("INSERT INTO core_holiday(holiday_date, holiday_name, calendar_type, is_working_day, note) VALUES ('2027-01-02', 'Làm bù lịch nghỉ Tết Dương lịch', 'compensatory_workday', 1, 'Test T-03')")
                d8_comp = conn.execute("SELECT deadline_date FROM vw_exam_score_deadlines WHERE score_id = 8").fetchone()["deadline_date"]
                blocked_06 = False
                try:
                    conn.execute("SAVEPOINT sp_t03_ins")
                    conn.execute("INSERT INTO fact_request(request_id, person_id, unit_id, assignee_id, term, type, status) VALUES (915, 1, 1, 8, '20261', 'grade_appeal', 'received')")
                    conn.execute("INSERT INTO qc_grade_appeal(request_id, score_id, reason, submitted_date) VALUES (915, 8, 'T-03', '2027-01-06')")
                except sqlite3.IntegrityError:
                    blocked_06 = True
                finally:
                    conn.execute("ROLLBACK TO SAVEPOINT sp_t03_ins")
                    conn.execute("RELEASE SAVEPOINT sp_t03_ins")
                ok_t03 = d8_comp == "2027-01-05" and blocked_06
                rec("Deadline Policy (T-01..T-06)", "T-03: Ghi đè ngày làm bù Thứ 7 2027-01-02 (hạn rút về 2027-01-05, 2027-01-06 bị chặn)", ok_t03, f"deadline={d8_comp}, blocked_2027-01-06={blocked_06}")
            finally:
                conn.execute("ROLLBACK TO SAVEPOINT sp_t03")
                conn.execute("RELEASE SAVEPOINT sp_t03")

            # T-04: Calendar-day policy mode
            try:
                conn.execute("SAVEPOINT sp_t04")
                conn.execute("UPDATE core_deadline_policy SET counting_mode = 'calendar_days' WHERE policy_code = 'grade_appeal'")
                d1_cal = conn.execute("SELECT deadline_date FROM vw_exam_score_deadlines WHERE score_id = 1").fetchone()["deadline_date"]
                d8_cal = conn.execute("SELECT deadline_date FROM vw_exam_score_deadlines WHERE score_id = 8").fetchone()["deadline_date"]
                cal_pol = dict(gp_sb, counting_mode="calendar_days")
                bd_cal = compute_deadline_breakdown("2026-12-23", cal_pol, holidays_sb)
                ok_t04 = d1_cal == "2026-12-28" and d8_cal == "2027-01-03" and bd_cal["deadline_date"] == "2026-12-28"
                rec("Deadline Policy (T-01..T-06)", "T-04: Chế độ ngày dương lịch (calendar_days: 2026-12-23 -> 2026-12-28)", ok_t04, f"score1={d1_cal}, score8={d8_cal}")
            finally:
                conn.execute("ROLLBACK TO SAVEPOINT sp_t04")
                conn.execute("RELEASE SAVEPOINT sp_t04")

            # T-05: Early submission rejected
            try:
                conn.execute("SAVEPOINT sp_t05")
                conn.execute("INSERT INTO fact_request(request_id, person_id, unit_id, assignee_id, term, type, status) VALUES (916, 1, 1, 8, '20261', 'grade_appeal', 'received')")
                conn.execute("INSERT INTO qc_grade_appeal(request_id, score_id, reason, submitted_date) VALUES (916, 1, 'T-05 early', '2026-12-20')")
                rec("Deadline Policy (T-01..T-06)", "T-05: Nộp đơn trước ngày công bố (2026-12-20 < 2026-12-23)", False, "Không chặn đơn nộp sớm")
            except sqlite3.IntegrityError as e:
                safe_reason = _safe_sqlite_error(e)
                rec("Deadline Policy (T-01..T-06)", "T-05: Nộp đơn trước ngày công bố (2026-12-20 < 2026-12-23)", "BUSINESS_RULE" in safe_reason, safe_reason)
            finally:
                conn.execute("ROLLBACK TO SAVEPOINT sp_t05")
                conn.execute("RELEASE SAVEPOINT sp_t05")

            # T-06: core_holiday CHECK integrity
            try:
                conn.execute("SAVEPOINT sp_t06")
                conn.execute("INSERT INTO core_holiday(holiday_date, holiday_name, calendar_type, is_working_day) VALUES ('2027-04-30', 'Invalid Holiday', 'public_holiday', 1)")
                rec("Deadline Policy (T-01..T-06)", "T-06: CHECK core_holiday (public_holiday + is_working_day=1)", False, "Không chặn dữ liệu sai!")
            except sqlite3.IntegrityError as e:
                rec("Deadline Policy (T-01..T-06)", "T-06: CHECK core_holiday (public_holiday + is_working_day=1)", True, _safe_sqlite_error(e))
            finally:
                conn.execute("ROLLBACK TO SAVEPOINT sp_t06")
                conn.execute("RELEASE SAVEPOINT sp_t06")

            # 2. 13 Core Queries Pre-Migration
            for code, title, req_mig, sql in QUERIES:
                if req_mig:
                    continue
                rows = conn.execute(sql).fetchall()
                rec("Pre-Migration (13)", f"{code} — {title}", len(rows) > 0, f"{len(rows)} dòng")

            # 3. Safe Migration (Mảng 5)
            try:
                apply_sqlite_migration(conn)
                has_tbl = is_migrated(conn)
                cols = [r["name"] for r in conn.execute("PRAGMA table_info(qc_unit_coordination)").fetchall()]
                ok = has_tbl and ("is_confidential" in cols)
                rec("Migration Mảng 5", "Áp dụng migration_001_complaints.sql", ok, "Đã thêm qc_complaint + is_confidential (NULL)")
            except Exception:
                rec("Migration Mảng 5", "Áp dụng migration_001_complaints.sql", False, "Không thể áp dụng migration Mảng 5.")

            # 4. 14 Queries Post-Migration (13 Regression + Q-06)
            for code, title, _, sql in QUERIES:
                rows = conn.execute(sql).fetchall()
                rec("Post-Migration (14)", f"{code} — {title}", len(rows) > 0, f"{len(rows)} dòng")
        finally:
            conn.close()

    passed = sum(1 for c in cases if c["ok"])
    return {
        "passed": passed,
        "total": len(cases),
        "elapsed_ms": round((time.perf_counter() - t0) * 1000, 2),
        "cases": cases,
    }


def export_sqlite_ddl(out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    mig_dir = out_dir / "migrations"
    mig_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "01_core.sql").write_text("PRAGMA foreign_keys = ON;\n" + SQL_CORE.strip() + "\n", encoding="utf-8")
    (out_dir / "02_external.sql").write_text(SQL_EXTERNAL.strip() + "\n", encoding="utf-8")
    (out_dir / "03_qc_schema.sql").write_text(SQL_QC.strip() + "\n", encoding="utf-8")
    (out_dir / "04_triggers_views.sql").write_text(SQL_TRIGGERS_VIEWS.strip() + "\n", encoding="utf-8")
    (out_dir / "05_seed.sql").write_text(SQL_SEED.strip() + "\n", encoding="utf-8")

    q_lines = []
    for code, title, req_mig, sql in QUERIES:
        tag = "POST" if req_mig else "PRE"
        q_lines.append(f"-- === QUERY: {code} | {title} | {tag} ===\n{sql.strip()}\n")
    (out_dir / "06_queries.sql").write_text("\n".join(q_lines), encoding="utf-8")

    mig_full = (
        "-- Safe extension Mảng 5 (SQLite)\n"
        "-- Lưu ý: SQLite kiểm tra tồn tại cột is_confidential trước khi ALTER TABLE\n"
        "ALTER TABLE qc_unit_coordination ADD COLUMN is_confidential INTEGER NULL;\n\n"
        + SQL_MIGRATION_001.strip()
        + "\n"
    )
    (mig_dir / "migration_001_complaints.sql").write_text(mig_full, encoding="utf-8")


def rows_to_dicts(rows) -> list:
    return [dict(r) for r in rows]


def make_handler(db_path: Path):
    class PayloadTooLargeError(Exception):
        pass

    class BadRequestError(Exception):
        pass

    class UnsupportedMediaTypeError(Exception):
        pass

    class ForbiddenOriginError(Exception):
        pass

    def _clean_text(val, name: str, max_len: int = 500) -> str:
        if not isinstance(val, str) or "\x00" in val:
            raise BadRequestError(f"{name} không hợp lệ.")
        s = val.strip()
        if not s or len(s) > max_len:
            raise BadRequestError(f"{name} phải dài từ 1 đến {max_len} ký tự.")
        return s

    def _parse_pos_int(val, name: str) -> int:
        if isinstance(val, bool):
            raise BadRequestError(f"{name} phải là số nguyên dương.")
        try:
            num = int(val)
        except (TypeError, ValueError) as exc:
            raise BadRequestError(f"{name} phải là số nguyên dương.") from exc
        if num < 1 or num > 2_147_483_647:
            raise BadRequestError(f"{name} nằm ngoài phạm vi hợp lệ.")
        return num

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def version_string(self):
            return "FTU-QC"

        def _req_id(self) -> str:
            return uuid.uuid4().hex

        def _send_security_headers(self, req_id: str, is_api: bool):
            self.send_header("X-Request-ID", req_id)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Permissions-Policy", "geolocation=(), microphone=(), camera=(), payment=(), usb=()")
            self.send_header("Cross-Origin-Opener-Policy", "same-origin")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
                "img-src 'self' data:; object-src 'none'; base-uri 'self'; frame-ancestors 'none'; form-action 'self'",
            )
            if is_api:
                self.send_header("Cache-Control", "no-store, max-age=0")
                self.send_header("Pragma", "no-cache")

        def _send_json(self, code: int, payload: dict, req_id: str = ""):
            rid = req_id or self._req_id()
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self._send_security_headers(rid, is_api=True)
            self.end_headers()
            self.wfile.write(raw)

        def _send_html(self, html: str, req_id: str = ""):
            rid = req_id or self._req_id()
            raw = html.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self._send_security_headers(rid, is_api=False)
            self.end_headers()
            self.wfile.write(raw)

        def _origin_allowed(self) -> bool:
            origin = (self.headers.get("Origin") or "").strip()
            referer = (self.headers.get("Referer") or "").strip()
            source = origin or referer
            if not source:
                return True
            if source.lower() == "null":
                return False
            parsed = urllib.parse.urlparse(source)
            if parsed.scheme not in {"http", "https"} or not parsed.hostname:
                return False
            raw_host = (self.headers.get("Host") or "").strip()
            if raw_host.startswith("["):
                eff_host = raw_host.split("]", 1)[0].lstrip("[").lower()
            else:
                eff_host = raw_host.split(":", 1)[0].lower()
            return parsed.hostname.lower() == eff_host

        def _read_json(self) -> dict:
            raw_len = self.headers.get("Content-Length", "0") or "0"
            try:
                length = int(raw_len)
            except ValueError as exc:
                raise BadRequestError("Content-Length không hợp lệ.") from exc
            if length < 0:
                raise BadRequestError("Content-Length không hợp lệ.")
            if length > MAX_BODY_BYTES:
                raise PayloadTooLargeError("Payload quá lớn (tối đa 64 KB).")
            if length == 0:
                return {}
            ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
            if ctype != "application/json":
                raise UnsupportedMediaTypeError("Unsupported Media Type: expected application/json.")
            body = self.rfile.read(length).decode("utf-8", errors="strict")
            if not body.strip():
                return {}
            try:
                parsed = json.loads(body)
            except json.JSONDecodeError as exc:
                raise BadRequestError("JSON không hợp lệ.") from exc
            if not isinstance(parsed, dict):
                raise BadRequestError("Payload phải là JSON object.")
            return parsed

        def _method_not_allowed(self):
            req_id = self._req_id()
            self._send_json(405, {"error": "Method not allowed", "request_id": req_id}, req_id)

        def do_DELETE(self):
            self._method_not_allowed()

        def do_PUT(self):
            self._method_not_allowed()

        def do_PATCH(self):
            self._method_not_allowed()

        def do_GET(self):
            req_id = self._req_id()
            try:
                self._handle_get(req_id)
            except Exception:
                self._send_json(500, {"error": "Internal server error", "request_id": req_id}, req_id)

        def _handle_get(self, req_id: str):
            parsed = urllib.parse.urlparse(self.path)
            path = self.path.split("?", 1)[0]
            qs = urllib.parse.parse_qs(parsed.query)

            if PROBE_PATH_RE.search(path):
                return self._send_json(404, {"error": "Not found", "request_id": req_id}, req_id)

            if path == "/":
                return self._send_html(INDEX_HTML, req_id)

            with DB_LOCK:
                conn = get_conn(db_path)
                try:
                    if path == "/api/health":
                        return self._send_json(
                            200,
                            {
                                "status": "ok",
                                "engine": "sqlite",
                                "engine_label": "Cổng dữ liệu cục bộ · FTU",
                                "migrated": is_migrated(conn),
                            },
                            req_id,
                        )

                    if path == "/api/auth/me":
                        return self._send_json(
                            200,
                            {
                                "authenticated": True,
                                "username": "local",
                                "role": "staff",
                                "person_id": None,
                                "full_name": "Cán bộ / Giảng viên",
                                "student_code": None,
                                "auth_required": False,
                            },
                            req_id,
                        )

                    if path == "/api/policies":
                        policies, holidays = load_policies_and_holidays(conn)
                        return self._send_json(200, {"policies": policies, "holidays": holidays}, req_id)

                    if path == "/api/student/me":
                        code = (qs.get("code", ["2311110001"])[0] or "2311110001").strip()
                        if not LOOKUP_CODE_RE.match(code):
                            return self._send_json(400, {"error": "Mã sinh viên không hợp lệ."}, req_id)
                        as_of_raw = (qs.get("as_of", [""])[0] or "").strip()
                        try:
                            as_of_dt = dt.date.fromisoformat(as_of_raw) if as_of_raw else dt.date.fromisoformat(REFERENCE_DATE)
                        except ValueError:
                            return self._send_json(400, {"error": "Tham số as_of phải đúng định dạng YYYY-MM-DD."}, req_id)
                        person = conn.execute(
                            """SELECT p.* FROM core_person p
                               JOIN core_identifier i ON i.person_id = p.person_id
                               WHERE p.person_role = 'student' AND i.external_code = ? LIMIT 1""",
                            (code,),
                        ).fetchone()
                        if not person:
                            return self._send_json(404, {"error": f"Không tìm thấy sinh viên mã '{code}'."}, req_id)
                        pid = person["person_id"]
                        mig = is_migrated(conn)
                        idents = rows_to_dicts(
                            conn.execute("SELECT system_name, external_code FROM core_identifier WHERE person_id = ? ORDER BY system_name", (pid,)).fetchall()
                        )
                        policies, holidays = load_policies_and_holidays(conn)
                        grade_policy = next((p for p in policies if p["policy_code"] == "grade_appeal"), policies[0])
                        scores_raw = conn.execute(
                            """SELECT s.score_id, c.course_code, c.course_name, cs.term, s.exam_kind,
                                      s.original_grade, s.published_at,
                                      EXISTS(SELECT 1 FROM qc_grade_appeal a WHERE a.score_id = s.score_id) AS already_appealed
                               FROM ug_exam_score s
                               JOIN ug_class_section cs ON cs.section_id = s.section_id
                               JOIN ug_course c ON c.course_id = cs.course_id
                               WHERE s.student_id = ?
                               ORDER BY s.published_at DESC""",
                            (pid,),
                        ).fetchall()
                        scores = enrich_score_deadlines(scores_raw, grade_policy, holidays, as_of_dt)
                        appeals = rows_to_dicts(
                            conn.execute(
                                """SELECT r.request_id, a.appeal_id, c.course_code, c.course_name,
                                          s.original_grade, a.regraded_score, a.reason, a.submitted_date, r.status,
                                          (SELECT ap.comment FROM core_approval ap WHERE ap.request_id = r.request_id ORDER BY ap.approval_id DESC LIMIT 1) AS review_note
                                   FROM qc_grade_appeal a
                                   JOIN fact_request r ON r.request_id = a.request_id
                                   JOIN ug_exam_score s ON s.score_id = a.score_id
                                   JOIN ug_class_section cs ON cs.section_id = s.section_id
                                   JOIN ug_course c ON c.course_id = cs.course_id
                                   WHERE r.person_id = ?
                                   ORDER BY r.request_id DESC""",
                                (pid,),
                            ).fetchall()
                        )
                        diplomas = rows_to_dicts(
                            conn.execute(
                                """SELECT d.diploma_id, d.serial_no, d.grad_year, d.degree_type,
                                          pr.program_code, pr.program_name
                                   FROM ug_diploma d
                                   JOIN ug_program pr ON pr.program_id = d.program_id
                                   WHERE d.student_id = ?
                                   ORDER BY d.grad_year DESC""",
                                (pid,),
                            ).fetchall()
                        )
                        complaints = []
                        if mig:
                            complaints = rows_to_dicts(
                                conn.execute(
                                    """SELECT r.request_id, cp.complaint_id, cp.category, cp.is_anonymous,
                                              u.unit_name AS accused_unit, cp.summary, cp.resolution_due, r.status
                                       FROM qc_complaint cp
                                       JOIN fact_request r ON r.request_id = cp.request_id
                                       LEFT JOIN core_unit u ON u.unit_id = cp.accused_unit_id
                                       WHERE r.person_id = ?
                                       ORDER BY r.request_id DESC""",
                                    (pid,),
                                ).fetchall()
                            )
                        units = rows_to_dicts(conn.execute("SELECT unit_id, unit_code, unit_name FROM core_unit ORDER BY unit_id").fetchall())
                        return self._send_json(
                            200,
                            {
                                "as_of": as_of_dt.isoformat(),
                                "deadline_policy": grade_policy,
                                "holidays": holidays,
                                "person": dict(person),
                                "student_code": code,
                                "identifiers": idents,
                                "scores": scores,
                                "appeals": appeals,
                                "diplomas": diplomas,
                                "complaints": complaints,
                                "units": units,
                                "migrated": mig,
                            },
                            req_id,
                        )

                    if path == "/api/overview":
                        tbl_cnt = conn.execute(
                            "SELECT COUNT(*) AS c FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                        ).fetchone()["c"]
                        req_cnt = conn.execute("SELECT COUNT(*) AS c FROM fact_request").fetchone()["c"]
                        ov_cnt = conn.execute("SELECT COUNT(*) AS c FROM vw_overdue_coordination").fetchone()["c"]
                        ev_cnt = conn.execute("SELECT COUNT(*) AS c FROM qc_evidence").fetchone()["c"]
                        by_status = rows_to_dicts(
                            conn.execute("SELECT status, COUNT(*) AS count FROM fact_request GROUP BY status ORDER BY count DESC").fetchall()
                        )
                        by_type = rows_to_dicts(
                            conn.execute("SELECT type, COUNT(*) AS count FROM fact_request GROUP BY type ORDER BY count DESC").fetchall()
                        )
                        return self._send_json(
                            200,
                            {
                                "table_count": tbl_cnt,
                                "request_count": req_cnt,
                                "overdue_count": ov_cnt,
                                "evidence_count": ev_cnt,
                                "by_status": by_status,
                                "by_type": by_type,
                            },
                            req_id,
                        )

                    if path == "/api/erd":
                        return self._send_json(200, {"mermaid": generate_mermaid_erd(conn)}, req_id)

                    if path == "/api/lookup":
                        code = (qs.get("code", [""])[0]).strip()
                        if not LOOKUP_CODE_RE.match(code):
                            return self._send_json(
                                400,
                                {"error": "Mã tra cứu chỉ được chứa chữ, số và ký tự . _ - (tối đa 64 ký tự)."},
                                req_id,
                            )
                        as_of_raw = (qs.get("as_of", [""])[0] or "").strip()
                        try:
                            as_of_dt = dt.date.fromisoformat(as_of_raw) if as_of_raw else dt.date.fromisoformat(REFERENCE_DATE)
                        except ValueError:
                            return self._send_json(400, {"error": "Tham số as_of phải đúng định dạng YYYY-MM-DD."}, req_id)
                        person = conn.execute(
                            """SELECT p.* FROM core_person p
                               JOIN core_identifier i ON i.person_id = p.person_id
                               WHERE i.external_code = ? LIMIT 1""",
                            (code,),
                        ).fetchone()
                        if not person:
                            return self._send_json(404, {"error": f"Không tìm thấy mã '{code}' trong core_identifier."}, req_id)
                        idents = rows_to_dicts(
                            conn.execute(
                                "SELECT system_name, external_code FROM core_identifier WHERE person_id = ? ORDER BY system_name",
                                (person["person_id"],),
                            ).fetchall()
                        )
                        policies, holidays = load_policies_and_holidays(conn)
                        grade_policy = next((p for p in policies if p["policy_code"] == "grade_appeal"), policies[0])
                        scores_raw = conn.execute(
                            """SELECT s.score_id, c.course_code, c.course_name, cs.term, s.exam_kind,
                                      s.original_grade, s.published_at,
                                      EXISTS(SELECT 1 FROM qc_grade_appeal a WHERE a.score_id = s.score_id) AS already_appealed
                               FROM ug_exam_score s
                               JOIN ug_class_section cs ON cs.section_id = s.section_id
                               JOIN ug_course c ON c.course_id = cs.course_id
                               WHERE s.student_id = ?
                               ORDER BY s.published_at DESC""",
                            (person["person_id"],),
                        ).fetchall()
                        scores = enrich_score_deadlines(scores_raw, grade_policy, holidays, as_of_dt)
                        return self._send_json(
                            200,
                            {
                                "as_of": as_of_dt.isoformat(),
                                "deadline_policy": grade_policy,
                                "holidays": holidays,
                                "person": dict(person),
                                "identifiers": idents,
                                "scores": scores,
                            },
                            req_id,
                        )

                    if path == "/api/appeals":
                        rows = rows_to_dicts(
                            conn.execute(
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
                            ).fetchall()
                        )
                        return self._send_json(200, {"rows": rows}, req_id)

                    if path == "/api/audit":
                        try:
                            limit = int((qs.get("limit", ["100"])[0] or "100").strip())
                            offset = int((qs.get("offset", ["0"])[0] or "0").strip())
                        except ValueError:
                            return self._send_json(400, {"error": "Tham số phân trang không hợp lệ."}, req_id)
                        if not (1 <= limit <= 500) or not (0 <= offset <= 100000):
                            return self._send_json(400, {"error": "Tham số limit (1..500) hoặc offset (0..100000) vượt giới hạn."}, req_id)
                        total = int(conn.execute("SELECT COUNT(*) FROM qc_audit_log").fetchone()[0])
                        rows = rows_to_dicts(
                            conn.execute(
                                """SELECT l.log_id, l.table_name, l.record_id, l.action,
                                          l.old_value, l.new_value, p.full_name AS changed_by_name, l.changed_at
                                   FROM qc_audit_log l
                                   LEFT JOIN core_person p ON p.person_id = l.changed_by
                                   ORDER BY l.log_id DESC
                                   LIMIT ? OFFSET ?""",
                                (limit, offset),
                            ).fetchall()
                        )
                        return self._send_json(200, {"rows": rows, "total": total, "limit": limit, "offset": offset}, req_id)

                    if path == "/api/queries":
                        mig = is_migrated(conn)
                        items = [
                            {"code": c, "title": t, "requires_migration": req_m, "locked": (req_m and not mig)}
                            for c, t, req_m, _ in QUERIES
                        ]
                        return self._send_json(200, {"queries": items, "migrated": mig}, req_id)

                    if path.startswith("/api/queries/"):
                        code = urllib.parse.unquote(path.split("/api/queries/", 1)[1])
                        if not QUERY_CODE_RE.match(code):
                            return self._send_json(400, {"error": "Mã truy vấn không hợp lệ."}, req_id)
                        match = next((q for q in QUERIES if q[0] == code), None)
                        if not match:
                            return self._send_json(404, {"error": f"Không có truy vấn {code}"}, req_id)
                        _, title, req_mig, sql = match
                        if req_mig and not is_migrated(conn):
                            return self._send_json(400, {"error": f"Truy vấn {code} yêu cầu chạy Migration Mảng 5 trước."}, req_id)
                        t1 = time.perf_counter()
                        rows = rows_to_dicts(conn.execute(sql).fetchall())
                        ms = round((time.perf_counter() - t1) * 1000, 2)
                        return self._send_json(
                            200,
                            {"code": code, "title": title, "sql": sql, "row_count": len(rows), "elapsed_ms": ms, "rows": rows},
                            req_id,
                        )

                    if path == "/api/migration":
                        return self._send_json(200, {"migrated": is_migrated(conn), "sql": SQL_MIGRATION_001.strip()}, req_id)

                    return self._send_json(404, {"error": "Endpoint không tồn tại"}, req_id)
                finally:
                    conn.close()

        def do_POST(self):
            req_id = self._req_id()
            try:
                self._handle_post(req_id)
            except ForbiddenOriginError:
                self._send_json(403, {"error": "Forbidden: cross-origin request rejected.", "request_id": req_id}, req_id)
            except PayloadTooLargeError:
                self._send_json(413, {"error": "Payload quá lớn (tối đa 64 KB).", "request_id": req_id}, req_id)
            except UnsupportedMediaTypeError:
                self._send_json(415, {"error": "Unsupported Media Type: expected application/json.", "request_id": req_id}, req_id)
            except BadRequestError:
                self._send_json(400, {"error": "Yêu cầu không hợp lệ.", "request_id": req_id}, req_id)
            except Exception:
                self._send_json(500, {"error": "Internal server error", "request_id": req_id}, req_id)

        def _handle_post(self, req_id: str):
            path = self.path.split("?", 1)[0]
            if PROBE_PATH_RE.search(path):
                return self._send_json(404, {"error": "Not found", "request_id": req_id}, req_id)
            if not self._origin_allowed():
                raise ForbiddenOriginError("Forbidden: cross-origin request rejected.")
            data = self._read_json()

            if path == "/api/tests":
                return self._send_json(200, run_test_suite(), req_id)

            if path == "/api/auth/logout":
                return self._send_json(200, {"authenticated": False}, req_id)

            with DB_LOCK:
                if path == "/api/reset":
                    init_db(db_path, reset=True)
                    return self._send_json(200, {"message": "Đã reset CSDL SQLite demo về trạng thái sạch ban đầu."}, req_id)

                conn = get_conn(db_path)
                try:
                    if path == "/api/student/appeals":
                        qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                        code = (qs.get("code", ["2311110001"])[0] or "2311110001").strip()
                        if not LOOKUP_CODE_RE.match(code):
                            raise BadRequestError("Mã sinh viên không hợp lệ.")
                        person = conn.execute(
                            """SELECT p.person_id FROM core_person p
                               JOIN core_identifier i ON i.person_id = p.person_id
                               WHERE p.person_role = 'student' AND i.external_code = ? LIMIT 1""",
                            (code,),
                        ).fetchone()
                        if not person:
                            return self._send_json(404, {"error": f"Không tìm thấy sinh viên mã '{code}'."}, req_id)
                        extra_keys = set(data.keys()) - {"score_id", "reason", "submitted_date"}
                        if extra_keys:
                            raise BadRequestError(f"Trường không hợp lệ: {', '.join(sorted(extra_keys))}")
                        score_id = _parse_pos_int(data.get("score_id"), "score_id")
                        reason = _clean_text(data.get("reason", "Đề nghị phúc khảo điểm thi"), "reason", 500)
                        sub_date = str(data.get("submitted_date", REFERENCE_DATE)).strip()
                        try:
                            dt.date.fromisoformat(sub_date)
                        except ValueError as exc:
                            raise BadRequestError("submitted_date phải đúng định dạng YYYY-MM-DD.") from exc
                        sc = conn.execute(
                            """SELECT s.student_id, cs.term, s.published_at FROM ug_exam_score s
                               JOIN ug_class_section cs ON cs.section_id = s.section_id
                               WHERE s.score_id = ?""",
                            (score_id,),
                        ).fetchone()
                        if not sc:
                            return self._send_json(404, {"error": f"Không tìm thấy score_id={score_id}"}, req_id)
                        if sc["student_id"] != person["person_id"]:
                            return self._send_json(403, {"error": "Bạn chỉ có thể nộp phúc khảo cho điểm thi của chính mình."}, req_id)
                        policies, holidays = load_policies_and_holidays(conn)
                        grade_policy = next((p for p in policies if p["policy_code"] == "grade_appeal"), policies[0])
                        bd = compute_deadline_breakdown(sc["published_at"], grade_policy, holidays)
                        sql_preview = (
                            f"INSERT INTO fact_request(...) VALUES ({sc['student_id']}, 1, 8, '{sc['term']}', 'grade_appeal', 'received');\n"
                            f"INSERT INTO qc_grade_appeal(request_id, score_id, reason, submitted_date) VALUES (last_insert_rowid(), {score_id}, ..., '{sub_date}');"
                        )
                        try:
                            cur = conn.execute(
                                "INSERT INTO fact_request(person_id, unit_id, assignee_id, term, type, status) VALUES (?, 1, 8, ?, 'grade_appeal', 'received')",
                                (sc["student_id"], sc["term"]),
                            )
                            rid = cur.lastrowid
                            cur2 = conn.execute(
                                "INSERT INTO qc_grade_appeal(request_id, score_id, reason, submitted_date) VALUES (?, ?, ?, ?)",
                                (rid, score_id, reason, sub_date),
                            )
                            conn.commit()
                            return self._send_json(200, {"request_id": rid, "appeal_id": cur2.lastrowid, "deadline_date": bd["deadline_date"]}, req_id)
                        except sqlite3.IntegrityError as e:
                            conn.rollback()
                            msg = _safe_sqlite_error(e)
                            return self._send_json(
                                400,
                                {
                                    "error": msg,
                                    "detail": msg,
                                    "policy_summary": grade_policy["policy_summary"],
                                    "published_at": sc["published_at"],
                                    "deadline_date": bd["deadline_date"],
                                    "submitted_date": sub_date,
                                    "skipped_dates": bd["skipped_dates"],
                                    "sql": sql_preview,
                                },
                                req_id,
                            )

                    if path == "/api/student/complaints":
                        if not is_migrated(conn):
                            return self._send_json(400, {"error": "Chức năng phản ánh (Mảng 5) chưa được kích hoạt bởi Phòng QLCL&TT."}, req_id)
                        qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
                        code = (qs.get("code", ["2311110001"])[0] or "2311110001").strip()
                        person = conn.execute(
                            """SELECT p.person_id FROM core_person p
                               JOIN core_identifier i ON i.person_id = p.person_id
                               WHERE p.person_role = 'student' AND i.external_code = ? LIMIT 1""",
                            (code,),
                        ).fetchone()
                        if not person:
                            return self._send_json(404, {"error": f"Không tìm thấy sinh viên mã '{code}'."}, req_id)
                        extra_keys = set(data.keys()) - {"category", "accused_unit_id", "is_anonymous", "summary"}
                        if extra_keys:
                            raise BadRequestError(f"Trường không hợp lệ: {', '.join(sorted(extra_keys))}")
                        cat = str(data.get("category", "academic")).strip()
                        if cat not in {"academic", "tuition", "conduct", "administrative"}:
                            raise BadRequestError("category không hợp lệ.")
                        unit_val = data.get("accused_unit_id")
                        accused_uid = _parse_pos_int(unit_val, "accused_unit_id") if unit_val is not None else None
                        anon = 1 if bool(data.get("is_anonymous", False)) else 0
                        summary = _clean_text(str(data.get("summary", "")), "summary", 500)
                        if len(summary) < 5:
                            raise BadRequestError("summary phải dài ít nhất 5 ký tự.")
                        try:
                            cur = conn.execute(
                                "INSERT INTO fact_request(person_id, unit_id, assignee_id, term, type, status, retention_years) VALUES (?, 1, 8, '20261', 'complaint', 'received', 10)",
                                (person["person_id"],),
                            )
                            rid = cur.lastrowid
                            cur2 = conn.execute(
                                "INSERT INTO qc_complaint(request_id, category, is_anonymous, accused_unit_id, summary, resolution_due) VALUES (?, ?, ?, ?, ?, '2027-01-10')",
                                (rid, cat, anon, accused_uid, summary),
                            )
                            conn.commit()
                            return self._send_json(200, {"request_id": rid, "complaint_id": cur2.lastrowid}, req_id)
                        except sqlite3.IntegrityError as e:
                            conn.rollback()
                            return self._send_json(400, {"error": _safe_sqlite_error(e)}, req_id)

                    if path == "/api/appeals":
                        extra_keys = set(data.keys()) - {"score_id", "reason", "submitted_date"}
                        if extra_keys:
                            raise BadRequestError(f"Trường không hợp lệ: {', '.join(sorted(extra_keys))}")
                        score_id = _parse_pos_int(data.get("score_id"), "score_id")
                        reason = _clean_text(data.get("reason", "Đề nghị phúc khảo điểm thi"), "reason", 500)
                        sub_date = str(data.get("submitted_date", REFERENCE_DATE)).strip()
                        try:
                            dt.date.fromisoformat(sub_date)
                        except ValueError as exc:
                            raise BadRequestError("submitted_date phải đúng định dạng YYYY-MM-DD.") from exc
                        sc = conn.execute(
                            """SELECT s.student_id, cs.term, s.published_at FROM ug_exam_score s
                               JOIN ug_class_section cs ON cs.section_id = s.section_id
                               WHERE s.score_id = ?""",
                            (score_id,),
                        ).fetchone()
                        if not sc:
                            return self._send_json(404, {"error": f"Không tìm thấy score_id={score_id}"}, req_id)
                        policies, holidays = load_policies_and_holidays(conn)
                        grade_policy = next((p for p in policies if p["policy_code"] == "grade_appeal"), policies[0])
                        bd = compute_deadline_breakdown(sc["published_at"], grade_policy, holidays)
                        sql_preview = (
                            f"INSERT INTO fact_request(...) VALUES ({sc['student_id']}, 1, 8, '{sc['term']}', 'grade_appeal', 'received');\n"
                            f"INSERT INTO qc_grade_appeal(request_id, score_id, reason, submitted_date) VALUES (last_insert_rowid(), {score_id}, ..., '{sub_date}');"
                        )
                        try:
                            cur = conn.execute(
                                "INSERT INTO fact_request(person_id, unit_id, assignee_id, term, type, status) VALUES (?, 1, 8, ?, 'grade_appeal', 'received')",
                                (sc["student_id"], sc["term"]),
                            )
                            rid = cur.lastrowid
                            cur2 = conn.execute(
                                "INSERT INTO qc_grade_appeal(request_id, score_id, reason, submitted_date) VALUES (?, ?, ?, ?)",
                                (rid, score_id, reason, sub_date),
                            )
                            conn.commit()
                            return self._send_json(200, {"request_id": rid, "appeal_id": cur2.lastrowid, "deadline_date": bd["deadline_date"]}, req_id)
                        except sqlite3.IntegrityError as e:
                            conn.rollback()
                            msg = _safe_sqlite_error(e)
                            return self._send_json(
                                400,
                                {
                                    "error": msg,
                                    "detail": msg,
                                    "policy_summary": grade_policy["policy_summary"],
                                    "published_at": sc["published_at"],
                                    "deadline_date": bd["deadline_date"],
                                    "submitted_date": sub_date,
                                    "skipped_dates": bd["skipped_dates"],
                                    "sql": sql_preview,
                                },
                                req_id,
                            )

                    if path.startswith("/api/requests/") and path.endswith("/forward"):
                        parts = path.split("/")
                        if len(parts) != 5:
                            return self._send_json(404, {"error": "Endpoint không tồn tại"}, req_id)
                        rid = _parse_pos_int(parts[3], "request_id")
                        if not conn.execute("SELECT 1 FROM fact_request WHERE request_id = ?", (rid,)).fetchone():
                            return self._send_json(404, {"error": f"Không tìm thấy hồ sơ request_id={rid}"}, req_id)
                        ap = conn.execute(
                            """SELECT c.faculty_id, cs.lecturer_id FROM qc_grade_appeal a
                               JOIN ug_exam_score s ON s.score_id = a.score_id
                               JOIN ug_class_section cs ON cs.section_id = s.section_id
                               JOIN ug_course c ON c.course_id = cs.course_id
                               WHERE a.request_id = ?""",
                            (rid,),
                        ).fetchone()
                        target_unit = ap["faculty_id"] if ap else 5
                        conn.execute("UPDATE fact_request SET status = 'forwarded' WHERE request_id = ?", (rid,))
                        conn.execute(
                            """INSERT INTO qc_unit_coordination(request_id, target_unit_id, task_summary, due_date, reminder_count, handoff_channel)
                               VALUES (?, ?, 'Hội đồng Khoa chấm lại bài thi phúc khảo', '2026-12-30', 0, 'Zamora')""",
                            (rid, target_unit),
                        )
                        conn.commit()
                        return self._send_json(200, {"message": f"Đã chuyển hồ sơ #{rid} sang Khoa (unit_id={target_unit}) qua Zamora."}, req_id)

                    if path.startswith("/api/requests/") and path.endswith("/complete"):
                        parts = path.split("/")
                        if len(parts) != 5:
                            return self._send_json(404, {"error": "Endpoint không tồn tại"}, req_id)
                        rid = _parse_pos_int(parts[3], "request_id")
                        if not conn.execute("SELECT 1 FROM fact_request WHERE request_id = ?", (rid,)).fetchone():
                            return self._send_json(404, {"error": f"Không tìm thấy hồ sơ request_id={rid}"}, req_id)
                        sql_preview = f"UPDATE fact_request SET status = 'completed', closed_at = datetime('now') WHERE request_id = {rid};"
                        try:
                            conn.execute("UPDATE fact_request SET status = 'completed', closed_at = datetime('now') WHERE request_id = ?", (rid,))
                            conn.commit()
                            return self._send_json(200, {"message": f"Đã hoàn tất hồ sơ #{rid}."}, req_id)
                        except sqlite3.IntegrityError as e:
                            conn.rollback()
                            return self._send_json(400, {"error": _safe_sqlite_error(e), "sql": sql_preview}, req_id)

                    if path.startswith("/api/requests/") and path.endswith("/approve"):
                        parts = path.split("/")
                        if len(parts) != 5:
                            return self._send_json(404, {"error": "Endpoint không tồn tại"}, req_id)
                        rid = _parse_pos_int(parts[3], "request_id")
                        extra_keys = set(data.keys()) - {"regraded_score", "comment"}
                        if extra_keys:
                            raise BadRequestError(f"Trường không hợp lệ: {', '.join(sorted(extra_keys))}")
                        if not conn.execute("SELECT 1 FROM fact_request WHERE request_id = ?", (rid,)).fetchone():
                            return self._send_json(404, {"error": f"Không tìm thấy hồ sơ request_id={rid}"}, req_id)
                        regraded = data.get("regraded_score")
                        if regraded is not None:
                            if isinstance(regraded, bool):
                                raise BadRequestError("regraded_score phải là số thực từ 0 đến 10.")
                            try:
                                regraded = float(regraded)
                            except (TypeError, ValueError) as exc:
                                raise BadRequestError("regraded_score phải là số thực từ 0 đến 10.") from exc
                            if not (0.0 <= regraded <= 10.0):
                                raise BadRequestError("regraded_score phải nằm trong khoảng 0..10.")
                        comment = _clean_text(data.get("comment", "Đã phê duyệt điểm phúc khảo"), "comment", 500)
                        try:
                            if regraded is not None:
                                conn.execute(
                                    "UPDATE qc_grade_appeal SET regraded_score = ?, reviewer_id = 5 WHERE request_id = ?",
                                    (regraded, rid),
                                )
                            conn.execute(
                                "INSERT INTO core_approval(request_id, unit_id, approver_id, decision, comment) VALUES (?, 1, 9, 'approved', ?)",
                                (rid, comment),
                            )
                            conn.execute(
                                "UPDATE fact_request SET status = 'completed', closed_at = datetime('now') WHERE request_id = ?",
                                (rid,),
                            )
                            conn.commit()
                            return self._send_json(200, {"message": f"Đã phê duyệt, cập nhật điểm ({regraded}) và hoàn tất hồ sơ #{rid}."}, req_id)
                        except sqlite3.IntegrityError as e:
                            conn.rollback()
                            return self._send_json(400, {"error": _safe_sqlite_error(e)}, req_id)

                    if path == "/api/migrate":
                        apply_sqlite_migration(conn)
                        return self._send_json(200, {"message": "Đã áp dụng thành công migration_001_complaints.sql (Mảng 5)."}, req_id)

                    return self._send_json(404, {"error": "Endpoint không tồn tại"}, req_id)
                finally:
                    conn.close()

    return Handler


class ReusableThreadingTCPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main():
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    parser = argparse.ArgumentParser(description="FTU Phòng Quản lý chất lượng và Tuân thủ (TINE313) — Local 1-File SQLite App")
    parser.add_argument("--host", default="127.0.0.1", help="Host lắng nghe (mặc định 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8313, help="Cổng web (mặc định 8313)")
    parser.add_argument("--db", default=str(DEFAULT_DB), help="Đường dẫn file SQLite .db")
    parser.add_argument("--no-browser", action="store_true", help="Không tự mở trình duyệt")
    parser.add_argument("--test", action="store_true", help="Chạy 32 ca kiểm thử tự động và thoát")
    parser.add_argument("--erd", action="store_true", help="Xuất mã Mermaid ERD từ SQLite thật và thoát")
    parser.add_argument("--reset", action="store_true", help="Reset file SQLite demo về trạng thái ban đầu")
    parser.add_argument("--export-ddl", help="Xuất các file SQLite .sql tách rời ra thư mục chỉ định")
    args = parser.parse_args()

    db_path = Path(args.db)

    if args.export_ddl:
        export_sqlite_ddl(Path(args.export_ddl))
        print(f"Đã xuất toàn bộ SQLite DDL + Queries + Migration ra: {args.export_ddl}")
        return

    if args.test:
        res = run_test_suite()
        for c in res["cases"]:
            mark = "PASS" if c["ok"] else "FAIL"
            print(f"[{mark}] ({c['group']}) {c['name']} -> {c['detail']}")
        print(f"\nTỔNG KẾT: {res['passed']}/{res['total']} PASS ({res['elapsed_ms']} ms)")
        sys.exit(0 if res["passed"] == res["total"] else 1)

    init_db(db_path, reset=args.reset)

    if args.erd:
        conn = get_conn(db_path)
        try:
            print(generate_mermaid_erd(conn))
        finally:
            conn.close()
        return

    if args.reset:
        print(f"Đã reset sạch CSDL tại {db_path}")
        return

    url = f"http://{args.host}:{args.port}"
    print(f"FTU · Phòng Quản lý chất lượng và Tuân thủ (TINE313)")
    print(f"SQLite DB : {db_path}")
    print(f"Web Demo  : {url}")
    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()

    server = ReusableThreadingTCPServer((args.host, args.port), make_handler(db_path))
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nĐã dừng server.")
        server.server_close()


if __name__ == "__main__":
    main()

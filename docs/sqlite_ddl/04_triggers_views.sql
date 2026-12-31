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

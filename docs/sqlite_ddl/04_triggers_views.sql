CREATE TRIGGER trg_appeal_5_working_days
BEFORE INSERT ON qc_grade_appeal
FOR EACH ROW
BEGIN
    SELECT CASE
        WHEN julianday(NEW.submitted_date) < julianday((SELECT published_at FROM ug_exam_score WHERE score_id = NEW.score_id))
        THEN RAISE(ABORT, 'BUSINESS_RULE: Ngay nop don khong duoc truoc ngay cong bo diem')
        WHEN (
            julianday(NEW.submitted_date) - julianday((SELECT published_at FROM ug_exam_score WHERE score_id = NEW.score_id))
        ) > (
            CASE strftime('%w', (SELECT published_at FROM ug_exam_score WHERE score_id = NEW.score_id))
                WHEN '0' THEN 5
                WHEN '6' THEN 6
                ELSE 7
            END
        )
        THEN RAISE(ABORT, 'BUSINESS_RULE: Qua thoi han 5 ngay lam viec ke tu ngay cong bo diem')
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

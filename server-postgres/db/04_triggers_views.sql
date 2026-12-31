-- Layer 4: Hàm tính thời hạn (có cuối tuần, nghỉ lễ, làm bù) + 4 Trigger PL/pgSQL + 3 View theo dõi

CREATE OR REPLACE FUNCTION fn_compute_deadline(p_start DATE, p_policy_code TEXT)
RETURNS DATE
LANGUAGE plpgsql
STABLE
AS $$
DECLARE
    v_policy   core_deadline_policy%ROWTYPE;
    v_date     DATE;
    v_counted  INTEGER := 0;
    v_step     INTEGER := 0;
    v_cal_type TEXT;
    v_is_work  BOOLEAN;
    v_counts   BOOLEAN;
BEGIN
    SELECT * INTO v_policy
    FROM core_deadline_policy
    WHERE policy_code = p_policy_code;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Không tìm thấy chính sách thời hạn policy_code=%', p_policy_code
            USING ERRCODE = 'foreign_key_violation';
    END IF;

    IF v_policy.include_start_date THEN
        v_date := p_start;
    ELSE
        v_date := p_start + 1;
    END IF;

    LOOP
        v_step := v_step + 1;
        IF v_step > 120 THEN
            RAISE EXCEPTION 'Vượt giới hạn tính toán ngày làm việc cho policy_code=%', p_policy_code;
        END IF;

        IF v_policy.counting_mode = 'calendar_days' THEN
            v_counts := TRUE;
        ELSE
            SELECT calendar_type, is_working_day
            INTO v_cal_type, v_is_work
            FROM core_holiday
            WHERE holiday_date = v_date;

            IF FOUND THEN
                IF v_cal_type = 'compensatory_workday' AND v_is_work THEN
                    v_counts := TRUE;
                ELSIF v_cal_type = 'public_holiday' AND v_policy.exclude_public_holidays THEN
                    v_counts := FALSE;
                ELSIF v_cal_type = 'university_break' AND v_policy.exclude_university_breaks THEN
                    v_counts := FALSE;
                ELSE
                    v_counts := NOT (v_policy.exclude_weekends AND EXTRACT(ISODOW FROM v_date) IN (6, 7));
                END IF;
            ELSE
                v_counts := NOT (v_policy.exclude_weekends AND EXTRACT(ISODOW FROM v_date) IN (6, 7));
            END IF;
        END IF;

        IF v_counts THEN
            v_counted := v_counted + 1;
            IF v_counted >= v_policy.duration_days THEN
                RETURN v_date;
            END IF;
        END IF;

        v_date := v_date + 1;
    END LOOP;
END;
$$;

CREATE OR REPLACE VIEW vw_exam_score_deadlines AS
SELECT
    s.score_id,
    s.student_id,
    s.section_id,
    s.published_at,
    p.policy_code,
    p.duration_days,
    p.counting_mode,
    p.policy_summary,
    p.legal_basis,
    fn_compute_deadline(s.published_at, p.policy_code) AS deadline_date
FROM ug_exam_score s
JOIN core_deadline_policy p ON p.policy_code = 'grade_appeal';

CREATE OR REPLACE FUNCTION fn_trg_appeal_5_working_days()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
DECLARE
    v_pub            DATE;
    v_due            DATE;
    v_policy_summary TEXT;
BEGIN
    SELECT published_at INTO v_pub
    FROM ug_exam_score
    WHERE score_id = NEW.score_id;

    IF v_pub IS NULL THEN
        RAISE EXCEPTION 'Không tìm thấy điểm thi gốc score_id=%', NEW.score_id
            USING ERRCODE = 'foreign_key_violation';
    END IF;

    IF NEW.submitted_date < v_pub THEN
        RAISE EXCEPTION 'BUSINESS_RULE: Ngay nop don (%) khong duoc truoc ngay cong bo diem (%)', NEW.submitted_date, v_pub
            USING ERRCODE = 'check_violation';
    END IF;

    SELECT policy_summary INTO v_policy_summary
    FROM core_deadline_policy
    WHERE policy_code = 'grade_appeal';

    v_due := fn_compute_deadline(v_pub, 'grade_appeal');
    IF NEW.submitted_date > v_due THEN
        RAISE EXCEPTION 'BUSINESS_RULE: Qua thoi han 5 ngay lam viec (cong bo: %, han chot: %, ngay nop: %). Quy dinh: %',
            v_pub, v_due, NEW.submitted_date, COALESCE(v_policy_summary, '5 ngày làm việc không tính cuối tuần và ngày nghỉ lễ')
            USING ERRCODE = 'check_violation';
    END IF;

    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_appeal_5_working_days
BEFORE INSERT ON qc_grade_appeal
FOR EACH ROW
EXECUTE FUNCTION fn_trg_appeal_5_working_days();

CREATE OR REPLACE FUNCTION fn_trg_block_complete_without_approval()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
BEGIN
    IF NEW.status = 'completed' AND NOT EXISTS (
        SELECT 1 FROM core_approval
        WHERE request_id = NEW.request_id AND decision = 'approved'
    ) THEN
        RAISE EXCEPTION 'BUSINESS_RULE: Ho so phai duoc phe duyet trong core_approval moi duoc hoan tat'
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_block_complete_without_approval
BEFORE UPDATE OF status ON fact_request
FOR EACH ROW
WHEN (NEW.status = 'completed')
EXECUTE FUNCTION fn_trg_block_complete_without_approval();

CREATE OR REPLACE FUNCTION fn_trg_audit_request_status()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
BEGIN
    INSERT INTO qc_audit_log(table_name, record_id, action, old_value, new_value, changed_by)
    VALUES ('fact_request', NEW.request_id, 'STATUS_CHANGE', OLD.status, NEW.status, NEW.assignee_id);
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_audit_request_status
AFTER UPDATE OF status ON fact_request
FOR EACH ROW
WHEN (OLD.status IS DISTINCT FROM NEW.status)
EXECUTE FUNCTION fn_trg_audit_request_status();

CREATE OR REPLACE FUNCTION fn_trg_audit_appeal_regrade()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
BEGIN
    INSERT INTO qc_audit_log(table_name, record_id, action, old_value, new_value, changed_by)
    VALUES (
        'qc_grade_appeal',
        NEW.appeal_id,
        'REGRADE_UPDATE',
        COALESCE(OLD.regraded_score::TEXT, 'NULL'),
        COALESCE(NEW.regraded_score::TEXT, 'NULL'),
        NEW.reviewer_id
    );
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_audit_appeal_regrade
AFTER UPDATE OF regraded_score ON qc_grade_appeal
FOR EACH ROW
WHEN (OLD.regraded_score IS DISTINCT FROM NEW.regraded_score)
EXECUTE FUNCTION fn_trg_audit_appeal_regrade();

CREATE OR REPLACE VIEW vw_request_tracker AS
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

CREATE OR REPLACE VIEW vw_overdue_coordination AS
SELECT
    c.coord_id,
    c.request_id,
    r.type AS request_type,
    r.status AS request_status,
    u.unit_code AS target_unit_code,
    u.unit_name AS target_unit_name,
    c.task_summary,
    c.due_date,
    (DATE '2026-12-26' - c.due_date) AS days_overdue,
    c.reminder_count,
    c.handoff_channel
FROM qc_unit_coordination c
JOIN fact_request r ON r.request_id = c.request_id
JOIN core_unit u ON u.unit_id = c.target_unit_id
WHERE c.responded_at IS NULL
  AND c.due_date < DATE '2026-12-26';

-- === QUERY: OP-01 | Tiếp nhận & kiểm tra điều kiện 5 ngày làm việc đơn phúc khảo điểm | PRE ===
SELECT a.appeal_id, r.request_id, i.external_code AS mssv, p.full_name,
       c.course_code, s.original_grade, s.published_at, a.submitted_date,
       (a.submitted_date - s.published_at) AS calendar_days,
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
ORDER BY a.appeal_id;

-- === QUERY: OP-02 | Phúc khảo đã hoàn tất, phê duyệt & bàn giao điểm mới sang QLĐT | PRE ===
SELECT r.request_id, p.full_name AS student_name, c.course_code,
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
ORDER BY r.request_id;

-- === QUERY: OP-03 | Kho minh chứng kiểm định dùng chung N–N cho nhiều tiêu chí và CTĐT | PRE ===
SELECT e.evidence_code, e.title, u.unit_code AS owner_unit,
       COUNT(ec.criterion_id) AS criterion_count,
       COUNT(DISTINCT pr.program_code) AS program_count,
       STRING_AGG(pr.program_code || ':' || cr.criterion_code, ' | ' ORDER BY pr.program_code, cr.criterion_code) AS mapped_criteria
FROM qc_evidence e
JOIN core_unit u ON u.unit_id = e.owner_unit_id
LEFT JOIN qc_evidence_criterion ec ON ec.evidence_id = e.evidence_id
LEFT JOIN qc_accreditation_criterion cr ON cr.criterion_id = ec.criterion_id
LEFT JOIN ug_program pr ON pr.program_id = cr.program_id
GROUP BY e.evidence_id, e.evidence_code, e.title, u.unit_code
ORDER BY criterion_count DESC, e.evidence_code;

-- === QUERY: OP-04 | Thống kê tỷ lệ phủ minh chứng theo từng CTĐT & bộ tiêu chuẩn | PRE ===
SELECT pr.program_code, pr.program_name, cr.standard_name,
       COUNT(DISTINCT cr.criterion_id) AS total_criteria,
       COUNT(DISTINCT ec.criterion_id) AS covered_criteria,
       ROUND(100.0 * COUNT(DISTINCT ec.criterion_id) / COUNT(DISTINCT cr.criterion_id), 1) AS coverage_pct
FROM ug_program pr
JOIN qc_accreditation_criterion cr ON cr.program_id = pr.program_id
LEFT JOIN qc_evidence_criterion ec ON ec.criterion_id = cr.criterion_id
GROUP BY pr.program_id, pr.program_code, pr.program_name, cr.standard_name
ORDER BY coverage_pct ASC, pr.program_code;

-- === QUERY: OP-05 | Xác minh văn bằng, chứng chỉ đối chiếu sổ gốc QLĐT | PRE ===
SELECT v.verify_id, r.request_id, v.requester_org, v.submitted_serial,
       v.verify_result, d.serial_no AS official_serial,
       p.full_name AS graduate_name, pr.program_code, r.status
FROM qc_diploma_verification v
JOIN fact_request r ON r.request_id = v.request_id
LEFT JOIN ug_diploma d ON d.diploma_id = v.diploma_id
LEFT JOIN core_person p ON p.person_id = d.student_id
LEFT JOIN ug_program pr ON pr.program_id = d.program_id
ORDER BY v.verify_id;

-- === QUERY: OP-06 | Tiếp nhận, phân công & theo dõi rà soát pháp lý quy chế, hợp đồng, MOU | PRE ===
SELECT lr.review_id, r.request_id, u.unit_code AS source_unit,
       lr.doc_type, lr.doc_title, lr.compliance_status,
       st.full_name AS assignee_name, r.status
FROM qc_legal_review lr
JOIN fact_request r ON r.request_id = lr.request_id
JOIN core_unit u ON u.unit_id = lr.source_unit_id
LEFT JOIN core_person st ON st.person_id = r.assignee_id
ORDER BY lr.review_id;

-- === QUERY: OP-07 | Kết luận kiểm tra/kiểm soát nội bộ kèm mã văn bản Zamora | PRE ===
SELECT ia.audit_id, r.request_id, u.unit_code AS target_unit, u.unit_name,
       ia.audit_scope, ia.finding_level, ia.zamora_doc_no, ia.conclusion_text, r.status
FROM qc_internal_audit ia
JOIN fact_request r ON r.request_id = ia.request_id
JOIN core_unit u ON u.unit_id = ia.target_unit_id
ORDER BY ia.audit_id;

-- === QUERY: OP-08 | Tổng hợp điều phối liên đơn vị toàn trường & số lần nhắc nhở quá hạn | PRE ===
SELECT u.unit_code, u.unit_name,
       COUNT(*) AS total_tasks,
       SUM(CASE WHEN c.responded_at IS NULL AND c.due_date < DATE '2026-12-26' THEN 1 ELSE 0 END) AS overdue_tasks,
       SUM(c.reminder_count) AS total_reminders
FROM qc_unit_coordination c
JOIN core_unit u ON u.unit_id = c.target_unit_id
GROUP BY u.unit_id, u.unit_code, u.unit_name
ORDER BY overdue_tasks DESC, total_reminders DESC, u.unit_code;

-- === QUERY: Q-01 | Đơn phúc khảo của em đang ở trạng thái nào, đã có điểm mới chưa? | PRE ===
SELECT r.request_id, i.external_code AS mssv, p.full_name,
       c.course_code, s.original_grade, a.regraded_score,
       r.status, a.submitted_date
FROM qc_grade_appeal a
JOIN fact_request r ON r.request_id = a.request_id
JOIN ug_exam_score s ON s.score_id = a.score_id
JOIN ug_class_section cs ON cs.section_id = s.section_id
JOIN ug_course c ON c.course_id = cs.course_id
JOIN core_person p ON p.person_id = r.person_id
LEFT JOIN core_identifier i ON i.person_id = p.person_id AND i.system_name = 'Edusoft'
ORDER BY r.request_id;

-- === QUERY: Q-02 | Hồ sơ xác minh văn bằng/chứng chỉ này có khớp sổ gốc không? | PRE ===
SELECT v.request_id, v.requester_org, v.submitted_serial,
       v.verify_result,
       CASE WHEN d.diploma_id IS NOT NULL THEN 'Khớp sổ gốc' ELSE 'Không tìm thấy trên sổ gốc' END AS match_status,
       d.grad_year, d.degree_type, r.status
FROM qc_diploma_verification v
JOIN fact_request r ON r.request_id = v.request_id
LEFT JOIN ug_diploma d ON d.diploma_id = v.diploma_id
ORDER BY v.request_id;

-- === QUERY: Q-03 | Chương trình đào tạo nào còn thiếu minh chứng ở những tiêu chí nào? | PRE ===
SELECT pr.program_code, pr.program_name, cr.standard_name,
       cr.criterion_code, cr.description
FROM qc_accreditation_criterion cr
JOIN ug_program pr ON pr.program_id = cr.program_id
LEFT JOIN qc_evidence_criterion ec ON ec.criterion_id = cr.criterion_id
WHERE ec.evidence_id IS NULL
ORDER BY pr.program_code, cr.criterion_code;

-- === QUERY: Q-04 | Đề nghị rà soát quy chế/hợp đồng đang do ai phụ trách và hạn bổ sung là khi nào? | PRE ===
SELECT r.request_id, lr.doc_type, lr.doc_title, lr.compliance_status,
       st.full_name AS assignee_name, uc.due_date AS supplement_due_date, r.status
FROM qc_legal_review lr
JOIN fact_request r ON r.request_id = lr.request_id
LEFT JOIN core_person st ON st.person_id = r.assignee_id
LEFT JOIN qc_unit_coordination uc ON uc.request_id = r.request_id
ORDER BY r.request_id;

-- === QUERY: Q-05 | Những đơn vị nào đang trễ hạn phản hồi dữ liệu cần Phòng nhắc nhở ngay? | PRE ===
SELECT coord_id, request_id, request_type, target_unit_code,
       target_unit_name, task_summary, due_date, days_overdue,
       reminder_count, handoff_channel
FROM vw_overdue_coordination
ORDER BY days_overdue DESC, reminder_count DESC, coord_id;

-- === QUERY: Q-06 | Danh sách phản ánh/khiếu nại (Mảng 5), phân loại ẩn danh & hạn giải quyết | POST ===
SELECT cp.complaint_id, r.request_id, cp.category,
       CASE WHEN cp.is_anonymous THEN 'Ẩn danh' ELSE p.full_name END AS complainant,
       u.unit_code AS accused_unit, cp.summary, cp.resolution_due, r.status
FROM qc_complaint cp
JOIN fact_request r ON r.request_id = cp.request_id
JOIN core_person p ON p.person_id = r.person_id
LEFT JOIN core_unit u ON u.unit_id = cp.accused_unit_id
ORDER BY cp.complaint_id;

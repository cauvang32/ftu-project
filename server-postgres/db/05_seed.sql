-- Layer 5: Dữ liệu mẫu thực tế Phòng Quản lý chất lượng và Tuân thủ (FTU)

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
  ('2026-09-02', 'Quốc khánh 2/9',           'public_holiday', FALSE, 'Nghỉ lễ theo Bộ luật Lao động'),
  ('2027-01-01', 'Tết Dương lịch 2027',      'public_holiday', FALSE, 'Nghỉ lễ Quốc gia đầu năm dương lịch'),
  ('2027-02-06', 'Nghỉ Tết Nguyên đán 2027', 'public_holiday', FALSE, 'Lịch nghỉ Tết Âm lịch Đinh Mùi'),
  ('2027-02-07', 'Nghỉ Tết Nguyên đán 2027', 'public_holiday', FALSE, 'Lịch nghỉ Tết Âm lịch Đinh Mùi'),
  ('2027-02-08', 'Nghỉ Tết Nguyên đán 2027', 'public_holiday', FALSE, 'Lịch nghỉ Tết Âm lịch Đinh Mùi'),
  ('2027-02-09', 'Nghỉ Tết Nguyên đán 2027', 'public_holiday', FALSE, 'Lịch nghỉ Tết Âm lịch Đinh Mùi'),
  ('2027-02-10', 'Nghỉ Tết Nguyên đán 2027', 'public_holiday', FALSE, 'Lịch nghỉ Tết Âm lịch Đinh Mùi'),
  ('2027-02-11', 'Nghỉ Tết Nguyên đán 2027', 'public_holiday', FALSE, 'Lịch nghỉ Tết Âm lịch Đinh Mùi'),
  ('2027-02-12', 'Nghỉ Tết Nguyên đán 2027', 'public_holiday', FALSE, 'Lịch nghỉ Tết Âm lịch Đinh Mùi');

INSERT INTO core_deadline_policy(policy_code, unit_id, duration_days, counting_mode, exclude_weekends, exclude_public_holidays, exclude_university_breaks, include_start_date, policy_summary, legal_basis) VALUES
  ('grade_appeal',   1, 5,  'working_days',  TRUE,  TRUE,  TRUE,  FALSE, '5 ngày làm việc kể từ ngày công bố điểm (không tính Thứ 7, Chủ nhật, ngày nghỉ lễ Quốc gia và lịch nghỉ của Trường)', 'QĐ 1641/QĐ-ĐHNT'),
  ('diploma_verify', 1, 3,  'working_days',  TRUE,  TRUE,  TRUE,  FALSE, '3 ngày làm việc kể từ ngày tiếp nhận đủ hồ sơ xác minh văn bằng, chứng chỉ (không tính cuối tuần và ngày nghỉ lễ)',   'Quy trình Một cửa FTU'),
  ('legal_review',   1, 7,  'working_days',  TRUE,  TRUE,  TRUE,  FALSE, '7 ngày làm việc cho rà soát tính hợp hiến, hợp pháp quy chế, hợp đồng và MOU (không tính cuối tuần và ngày nghỉ lễ)',  'Quy chế Pháp chế FTU'),
  ('complaint',      1, 15, 'calendar_days', FALSE, FALSE, FALSE, FALSE, '15 ngày dương lịch kể từ ngày tiếp nhận đơn phản ánh, khiếu nại (tính liên tục cả Thứ 7, Chủ nhật và ngày lễ)',       'Luật Khiếu nại');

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
  (1, 2,  1, 8,  '20261', 'grade_appeal',     'completed',  5,  '2026-12-22 09:00:00+07', '2026-12-24 15:30:00+07'),
  (2, 2,  1, 8,  '20261', 'grade_appeal',     'forwarded',  5,  '2026-12-23 10:15:00+07', NULL),
  (3, 3,  1, 10, '20261', 'grade_appeal',     'received',   5,  '2026-12-24 14:20:00+07', NULL),
  (4, 11, 1, 8,  '20261', 'diploma_verify',   'completed',  10, '2026-12-18 08:45:00+07', '2026-12-20 16:00:00+07'),
  (5, 12, 1, 10, '20261', 'diploma_verify',   'need_info',  10, '2026-12-23 11:00:00+07', NULL),
  (6, 5,  1, 9,  '20261', 'legal_review',     'processing', 10, '2026-12-19 09:30:00+07', NULL),
  (7, 8,  1, 9,  '20261', 'legal_review',     'completed',  10, '2026-12-10 10:00:00+07', '2026-12-16 17:00:00+07'),
  (8, 9,  1, 9,  '20261', 'internal_audit',   'completed',  10, '2026-12-05 08:30:00+07', '2026-12-18 16:40:00+07'),
  (9, 9,  1, 8,  '20261', 'evidence_request', 'forwarded',  10, '2026-12-15 09:00:00+07', NULL);

INSERT INTO core_approval(approval_id, request_id, unit_id, approver_id, decision, comment, decided_at) VALUES
  (1, 1, 6, 5, 'approved', 'Hội đồng Khoa xác nhận cộng sót 0.75 điểm bài thi', '2026-12-24 11:00:00+07'),
  (2, 1, 1, 9, 'approved', 'Phòng QLCL&TT phê duyệt và phát hành Zamora sang QLĐT', '2026-12-24 15:25:00+07'),
  (3, 4, 1, 9, 'approved', 'Khớp sổ gốc bằng Cử nhân FTU-2025-CN-00142', '2026-12-20 15:50:00+07'),
  (4, 7, 1, 9, 'approved', 'Quy chế khảo thí sửa đổi phù hợp quy định hiện hành', '2026-12-16 16:50:00+07'),
  (5, 8, 1, 9, 'approved', 'Đã ban hành kết luận kiểm soát nội bộ KL-KTNB-2026/18', '2026-12-18 16:30:00+07');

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
  (1, 1, 8,  '2026-12-10 09:00:00+07'),
  (1, 4, 8,  '2026-12-10 09:05:00+07'),
  (1, 7, 8,  '2026-12-10 09:10:00+07'),
  (2, 2, 9,  '2026-12-11 10:00:00+07'),
  (2, 5, 9,  '2026-12-11 10:05:00+07'),
  (3, 2, 10, '2026-12-12 14:00:00+07'),
  (4, 1, 8,  '2026-12-12 15:00:00+07');

INSERT INTO qc_legal_review(review_id, request_id, source_unit_id, doc_type, doc_title, compliance_status) VALUES
  (1, 6, 6, 'mou',        'Dự thảo MOU hợp tác trao đổi sinh viên FTU - Kobe Univ', 'revision_required'),
  (2, 7, 2, 'regulation', 'Quy chế đánh giá kết quả học phần trình độ đại học',     'compliant');

INSERT INTO qc_internal_audit(audit_id, request_id, target_unit_id, audit_scope, finding_level, conclusion_text, zamora_doc_no) VALUES
  (1, 8, 5, 'Kiểm tra tuân thủ quy trình lưu trữ bài thi và biên bản chấm KTHP', 'minor', 'Hoàn tất khắc phục 2 điểm thiếu chữ ký nháy tại bìa túi bài thi', 'KL-KTNB-2026/18');

INSERT INTO qc_unit_coordination(coord_id, request_id, target_unit_id, task_summary, due_date, responded_at, reminder_count, handoff_channel) VALUES
  (1, 1, 2, 'Bàn giao điểm sau phúc khảo lên Edusoft',                        '2026-12-25', '2026-12-24 15:30:00+07', 0, 'Zamora+Hardcopy'),
  (2, 2, 5, 'Lập hội đồng chấm lại bài thi phúc khảo TCHE302',                '2026-12-20', NULL,                     2, 'Zamora'),
  (3, 6, 3, 'Bổ sung ý kiến pháp lý điều khoản hỗ trợ sinh viên quốc tế MOU',  '2026-12-22', NULL,                     1, 'Zamora'),
  (4, 9, 6, 'Cung cấp minh chứng hợp tác doanh nghiệp tiêu chí FIBAA TC 4.2', '2026-12-21', NULL,                     3, 'System'),
  (5, 7, 2, 'Hoàn tất rà soát quy chế đánh giá học phần',                     '2026-12-17', '2026-12-16 17:00:00+07', 0, 'Zamora');

INSERT INTO qc_audit_log(log_id, table_name, record_id, action, old_value, new_value, changed_by, changed_at) VALUES
  (1, 'qc_grade_appeal', 1, 'REGRADE_UPDATE', 'NULL', '6.75', 5, '2026-12-24 11:05:00+07');

-- Đồng bộ sequence IDENTITY sau khi nạp seed có ID tường minh
SELECT setval(pg_get_serial_sequence('core_unit', 'unit_id'), COALESCE((SELECT MAX(unit_id) FROM core_unit), 1));
SELECT setval(pg_get_serial_sequence('core_person', 'person_id'), COALESCE((SELECT MAX(person_id) FROM core_person), 1));
SELECT setval(pg_get_serial_sequence('core_identifier', 'identifier_id'), COALESCE((SELECT MAX(identifier_id) FROM core_identifier), 1));
SELECT setval(pg_get_serial_sequence('ug_program', 'program_id'), COALESCE((SELECT MAX(program_id) FROM ug_program), 1));
SELECT setval(pg_get_serial_sequence('ug_course', 'course_id'), COALESCE((SELECT MAX(course_id) FROM ug_course), 1));
SELECT setval(pg_get_serial_sequence('ug_class_section', 'section_id'), COALESCE((SELECT MAX(section_id) FROM ug_class_section), 1));
SELECT setval(pg_get_serial_sequence('ug_exam_score', 'score_id'), COALESCE((SELECT MAX(score_id) FROM ug_exam_score), 1));
SELECT setval(pg_get_serial_sequence('ug_diploma', 'diploma_id'), COALESCE((SELECT MAX(diploma_id) FROM ug_diploma), 1));
SELECT setval(pg_get_serial_sequence('fact_request', 'request_id'), COALESCE((SELECT MAX(request_id) FROM fact_request), 1));
SELECT setval(pg_get_serial_sequence('core_approval', 'approval_id'), COALESCE((SELECT MAX(approval_id) FROM core_approval), 1));
SELECT setval(pg_get_serial_sequence('qc_grade_appeal', 'appeal_id'), COALESCE((SELECT MAX(appeal_id) FROM qc_grade_appeal), 1));
SELECT setval(pg_get_serial_sequence('qc_diploma_verification', 'verify_id'), COALESCE((SELECT MAX(verify_id) FROM qc_diploma_verification), 1));
SELECT setval(pg_get_serial_sequence('qc_accreditation_criterion', 'criterion_id'), COALESCE((SELECT MAX(criterion_id) FROM qc_accreditation_criterion), 1));
SELECT setval(pg_get_serial_sequence('qc_evidence', 'evidence_id'), COALESCE((SELECT MAX(evidence_id) FROM qc_evidence), 1));
SELECT setval(pg_get_serial_sequence('qc_legal_review', 'review_id'), COALESCE((SELECT MAX(review_id) FROM qc_legal_review), 1));
SELECT setval(pg_get_serial_sequence('qc_internal_audit', 'audit_id'), COALESCE((SELECT MAX(audit_id) FROM qc_internal_audit), 1));
SELECT setval(pg_get_serial_sequence('qc_unit_coordination', 'coord_id'), COALESCE((SELECT MAX(coord_id) FROM qc_unit_coordination), 1));
SELECT setval(pg_get_serial_sequence('qc_audit_log', 'log_id'), COALESCE((SELECT MAX(log_id) FROM qc_audit_log), 1));

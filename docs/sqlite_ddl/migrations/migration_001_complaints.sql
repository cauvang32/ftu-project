-- Safe extension Mảng 5 (SQLite)
-- Lưu ý: SQLite kiểm tra tồn tại cột is_confidential trước khi ALTER TABLE
ALTER TABLE qc_unit_coordination ADD COLUMN is_confidential INTEGER NULL;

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

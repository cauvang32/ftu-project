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

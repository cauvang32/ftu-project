PRAGMA foreign_keys = ON;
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

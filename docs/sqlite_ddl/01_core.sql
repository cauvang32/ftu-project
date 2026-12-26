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

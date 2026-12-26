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

#!/usr/bin/env python3
"""
FTU · Phòng Quản lý chất lượng và Tuân thủ (TINE313)
Bộ sinh dữ liệu kiểm thử tự động & Benchmark (Dual-Engine: SQLite Local & PostgreSQL Server).

Tính năng:
  1. Sinh dữ liệu quy mô lớn chuẩn nghiệp vụ FTU (3 mức: small / medium / large) bảo đảm toàn vẹn khóa ngoại,
     quy tắc 5 ngày làm việc, quy trình phê duyệt trước khi đóng và quan hệ N-N minh chứng kiểm định.
  2. Chạy bộ kiểm thử biên & ràng buộc (7 Negative Tests + 13 Query gốc + Migration Mảng 5 + 14 Query hồi quy).
  3. Đo tốc độ truy vấn & kiểm tra sử dụng INDEX (EXPLAIN QUERY PLAN trên SQLite / EXPLAIN ANALYZE trên PostgreSQL).
  4. Hỗ trợ nạp trực tiếp vào SQLite, nạp trực tiếp vào PostgreSQL (psycopg v3), hoặc xuất tệp .sql độc lập.
"""

import argparse
import datetime as dt
import importlib.util
import random
import sqlite3
import sys
import time
from pathlib import Path

REFERENCE_DATE = dt.date(2026, 12, 26)

SCALES = {
    "small":  {"students": 60,  "lecturers": 12, "staff": 8,  "external": 5,  "scores": 180,  "appeals": 50,  "verifies": 25, "legal": 25, "audits": 18, "ev_reqs": 15, "complaints": 15},
    "medium": {"students": 200, "lecturers": 25, "staff": 15, "external": 10, "scores": 600,  "appeals": 180, "verifies": 90, "legal": 90, "audits": 60, "ev_reqs": 40, "complaints": 50},
    "large":  {"students": 600, "lecturers": 50, "staff": 25, "external": 20, "scores": 2000, "appeals": 550, "verifies": 250,"legal": 250,"audits": 150,"ev_reqs": 100,"complaints": 120},
}

LAST_NAMES = ["Nguyễn", "Trần", "Lê", "Phạm", "Hoàng", "Huỳnh", "Phan", "Vũ", "Võ", "Đặng", "Bùi", "Đỗ", "Hồ", "Ngô", "Dương", "Lý"]
MID_NAMES = ["Minh", "Đức", "Thảo", "Quang", "Hoàng", "Ngọc", "Thị", "Gia", "Thanh", "Thu", "Khánh", "Hải", "Phương", "Tuấn", "Lan", "Anh"]
FIRST_NAMES = ["Anh", "Huy", "Vy", "Khánh", "Nam", "Ánh", "Hương", "Long", "Hà", "Cường", "Việt", "Linh", "Trang", "Dũng", "Tùng", "My", "Nhi", "Đạt", "Hiếu", "Châu"]
ORGS = [
    "Ngân hàng Vietcombank - Hội sở", "Ngân hàng BIDV - Chi nhánh Hà Nội", "Ngân hàng Techcombank",
    "Công ty Kiểm toán KPMG Việt Nam", "Công ty PwC Việt Nam", "Công ty Deloitte Việt Nam",
    "Tập đoàn FPT", "Tập đoàn Viettel", "Sở Nội vụ TP. Hà Nội", "Đại sứ quán Nhật Bản - Bộ phận Học bổng",
]

UNITS = [
    (1,  "QC",      "Phòng Quản lý chất lượng và Tuân thủ"),
    (2,  "UG",      "Phòng Quản lý Đào tạo"),
    (3,  "SA",      "Phòng Công tác Chính trị & Sinh viên"),
    (4,  "IT",      "Trung tâm Công nghệ Thông tin"),
    (5,  "FAC_FBF", "Khoa Tài chính Ngân hàng"),
    (6,  "FAC_IB",  "Viện Kinh tế và Kinh doanh quốc tế"),
    (7,  "FIN",     "Phòng Kế hoạch - Tài chính"),
    (8,  "IA",      "Phòng Hợp tác Quốc tế"),
    (9,  "RM",      "Phòng Quản lý Khoa học"),
    (10, "FAC_ACC", "Khoa Kế toán Kiểm toán"),
    (11, "FAC_LAW", "Trường Luật và Khoa học chính trị"),
    (12, "FSSC",    "Trung tâm Hỗ trợ Sinh viên (FSSC)"),
]

TERMS = [
    ("20241", 2024, 1), ("20242", 2024, 2),
    ("20251", 2025, 1), ("20252", 2025, 2),
    ("20261", 2026, 1), ("20262", 2026, 2),
]

HOLIDAYS = [
    ("2026-09-02", "Quốc khánh 2/9",           "public_holiday", 0, "Nghỉ lễ theo Bộ luật Lao động"),
    ("2027-01-01", "Tết Dương lịch 2027",      "public_holiday", 0, "Nghỉ lễ Quốc gia đầu năm dương lịch"),
    ("2027-02-06", "Nghỉ Tết Nguyên đán 2027", "public_holiday", 0, "Lịch nghỉ Tết Âm lịch Đinh Mùi"),
    ("2027-02-07", "Nghỉ Tết Nguyên đán 2027", "public_holiday", 0, "Lịch nghỉ Tết Âm lịch Đinh Mùi"),
    ("2027-02-08", "Nghỉ Tết Nguyên đán 2027", "public_holiday", 0, "Lịch nghỉ Tết Âm lịch Đinh Mùi"),
    ("2027-02-09", "Nghỉ Tết Nguyên đán 2027", "public_holiday", 0, "Lịch nghỉ Tết Âm lịch Đinh Mùi"),
    ("2027-02-10", "Nghỉ Tết Nguyên đán 2027", "public_holiday", 0, "Lịch nghỉ Tết Âm lịch Đinh Mùi"),
    ("2027-02-11", "Nghỉ Tết Nguyên đán 2027", "public_holiday", 0, "Lịch nghỉ Tết Âm lịch Đinh Mùi"),
    ("2027-02-12", "Nghỉ Tết Nguyên đán 2027", "public_holiday", 0, "Lịch nghỉ Tết Âm lịch Đinh Mùi"),
]

DEADLINE_POLICIES = [
    ("grade_appeal",   1, 5,  "working_days",  1, 1, 1, 0, "5 ngày làm việc kể từ ngày công bố điểm (không tính Thứ 7, Chủ nhật, ngày nghỉ lễ Quốc gia và lịch nghỉ của Trường)", "QĐ 1641/QĐ-ĐHNT"),
    ("diploma_verify", 1, 3,  "working_days",  1, 1, 1, 0, "3 ngày làm việc kể từ ngày tiếp nhận đủ hồ sơ xác minh văn bằng, chứng chỉ (không tính cuối tuần và ngày nghỉ lễ)",   "Quy trình Một cửa FTU"),
    ("legal_review",   1, 7,  "working_days",  1, 1, 1, 0, "7 ngày làm việc cho rà soát tính hợp hiến, hợp pháp quy chế, hợp đồng và MOU (không tính cuối tuần và ngày nghỉ lễ)",  "Quy chế Pháp chế FTU"),
    ("complaint",      1, 15, "calendar_days", 0, 0, 0, 0, "15 ngày dương lịch kể từ ngày tiếp nhận đơn phản ánh, khiếu nại (tính liên tục cả Thứ 7, Chủ nhật và ngày lễ)",       "Luật Khiếu nại"),
]

PROGRAMS = [
    (1, "IB-CLC",   "Kinh doanh quốc tế CLC (FIBAA)", 6),
    (2, "FIN-STD",  "Tài chính - Ngân hàng chuẩn (MOET)", 5),
    (3, "IE-FIBAA", "Kinh tế quốc tế (FIBAA)", 6),
    (4, "ACC-ACCA", "Kế toán Kiểm toán định hướng ACCA", 10),
    (5, "LAW-IBL",  "Luật Thương mại quốc tế", 11),
    (6, "LOG-CLC",  "Logistics và Quản lý chuỗi cung ứng", 6),
]

COURSES = [
    (1,  "TINE313", "Quản trị cơ sở dữ liệu", 3, 6),
    (2,  "TCHE302", "Tài chính doanh nghiệp", 3, 5),
    (3,  "KTEE401", "Kinh tế lượng ứng dụng", 3, 6),
    (4,  "KLTN499", "Khóa luận tốt nghiệp", 9, 5),
    (5,  "KTOE301", "Kế toán tài chính 1", 3, 10),
    (6,  "PLUE204", "Luật Thương mại quốc tế", 3, 11),
    (7,  "KDQE305", "Thanh toán quốc tế", 3, 6),
    (8,  "TCHE410", "Phân tích đầu tư chứng khoán", 3, 5),
    (9,  "TINE208", "Khoa học dữ liệu trong kinh doanh", 3, 6),
    (10, "KTOE402", "Kiểm toán căn bản", 3, 10),
    (11, "LOGE312", "Quản trị chuỗi cung ứng toàn cầu", 3, 6),
    (12, "PLUE315", "Pháp luật về hợp đồng kinh doanh", 3, 11),
]


def add_working_days(start: dt.date, days: int, holidays: list | None = None) -> dt.date:
    hol_rows = holidays if holidays is not None else HOLIDAYS
    non_work = {h[0] for h in hol_rows if h[2] in ("public_holiday", "university_break") and not h[3]}
    comp_work = {h[0] for h in hol_rows if h[2] == "compensatory_workday" and h[3]}
    cur = start
    added = 0
    while added < days:
        cur += dt.timedelta(days=1)
        iso = cur.isoformat()
        if iso in comp_work:
            added += 1
        elif iso in non_work:
            continue
        elif cur.weekday() < 5:
            added += 1
    return cur


def sql_quote(val) -> str:
    if val is None:
        return "NULL"
    if isinstance(val, bool):
        return "TRUE" if val else "FALSE"
    if isinstance(val, (int, float)):
        return str(val)
    s = str(val).replace("'", "''")
    return f"'{s}'"


def generate_dataset(scale: str = "medium", seed: int = 313, include_complaints: bool = False) -> dict:
    rng = random.Random(seed)
    cfg = SCALES[scale]

    data = {
        "core_unit": list(UNITS),
        "core_term": list(TERMS),
        "core_holiday": list(HOLIDAYS),
        "core_deadline_policy": list(DEADLINE_POLICIES),
        "core_person": [],
        "core_identifier": [],
        "ug_program": list(PROGRAMS),
        "ug_course": list(COURSES),
        "ug_class_section": [],
        "ug_exam_score": [],
        "ug_diploma": [],
        "fact_request": [],
        "core_approval": [],
        "qc_grade_appeal": [],
        "qc_diploma_verification": [],
        "qc_accreditation_criterion": [],
        "qc_evidence": [],
        "qc_evidence_criterion": [],
        "qc_legal_review": [],
        "qc_internal_audit": [],
        "qc_unit_coordination": [],
        "qc_complaint": [],
    }

    pid = 1
    iid = 1
    student_ids, lecturer_ids, staff_ids, external_ids = [], [], [], []

    def make_name():
        return f"{rng.choice(LAST_NAMES)} {rng.choice(MID_NAMES)} {rng.choice(FIRST_NAMES)}"

    for i in range(cfg["students"]):
        mssv = f"231111{i+1:04d}"
        name = "Nguyễn Minh Anh" if i == 0 else ("Trần Đức Huy" if i == 1 else make_name())
        bdate = dt.date(rng.randint(2002, 2006), rng.randint(1, 12), rng.randint(1, 28)).isoformat()
        data["core_person"].append((pid, name, bdate, f"{mssv}@ftu.edu.vn", "student"))
        data["core_identifier"].append((iid, pid, "Edusoft", mssv)); iid += 1
        data["core_identifier"].append((iid, pid, "FTUGate", f"SV-{mssv}")); iid += 1
        student_ids.append(pid)
        pid += 1

    for i in range(cfg["lecturers"]):
        title = rng.choice(["TS.", "PGS.TS", "ThS."])
        name = f"{title} {make_name()}"
        bdate = dt.date(rng.randint(1972, 1992), rng.randint(1, 12), rng.randint(1, 28)).isoformat()
        data["core_person"].append((pid, name, bdate, f"gv{i+1:03d}@ftu.edu.vn", "lecturer"))
        data["core_identifier"].append((iid, pid, "HRM", f"GV-FTU-{i+1:03d}")); iid += 1
        data["core_identifier"].append((iid, pid, "Edusoft", f"LEC_{8000+i}")); iid += 1
        data["core_identifier"].append((iid, pid, "AIS", f"AIS_GV_{i+1:03d}")); iid += 1
        lecturer_ids.append(pid)
        pid += 1

    for i in range(cfg["staff"]):
        name = "Nguyễn Ngọc Ánh" if i == 0 else ("TS. Đặng Quốc Việt" if i == 1 else make_name())
        bdate = dt.date(rng.randint(1976, 1996), rng.randint(1, 12), rng.randint(1, 28)).isoformat()
        data["core_person"].append((pid, name, bdate, f"cb{i+1:03d}.qc@ftu.edu.vn", "staff"))
        data["core_identifier"].append((iid, pid, "HRM", f"CB-QC-{i+1:03d}")); iid += 1
        data["core_identifier"].append((iid, pid, "Zamora", f"staff_qc_{i+1:03d}")); iid += 1
        staff_ids.append(pid)
        pid += 1

    for i in range(cfg["external"]):
        org = ORGS[i % len(ORGS)]
        data["core_person"].append((pid, f"Đại diện {org}", "1990-01-01", f"verify{i+1}@partner.example.vn", "external"))
        external_ids.append(pid)
        pid += 1

    qc_officers = staff_ids[:max(2, len(staff_ids) // 2)]
    qc_leaders = staff_ids[1:max(2, min(4, len(staff_ids)))]

    sec_id = 1
    active_terms = ["20251", "20252", "20261"]
    for tcode in active_terms:
        for cid, ccode, _, _, _ in COURSES:
            for grp in (1, 2):
                lec = rng.choice(lecturer_ids)
                data["ug_class_section"].append((sec_id, f"{ccode}.{tcode}.{grp:02d}", cid, tcode, lec))
                sec_id += 1
    sec_by_id = {s[0]: s for s in data["ug_class_section"]}
    course_faculty = {c[0]: c[4] for c in COURSES}

    score_id = 1
    used_score_keys = set()

    def add_score(st_id, s_id, kind, grade, pub_date):
        nonlocal score_id
        key = (st_id, s_id, kind)
        if key in used_score_keys:
            return None
        used_score_keys.add(key)
        data["ug_exam_score"].append((score_id, st_id, s_id, kind, grade, pub_date.isoformat()))
        cur = score_id
        score_id += 1
        return cur

    # Giữ cố định 3 đầu điểm cho SV #1 (Edusoft 2311110001): còn hạn (2026-12-23), quá hạn (2026-12-01), xuyên Tết (2026-12-29)
    sec_20261 = [s[0] for s in data["ug_class_section"] if s[3] == "20261"]
    add_score(student_ids[0], sec_20261[0], "final_exam", 7.25, dt.date(2026, 12, 23))
    add_score(student_ids[0], sec_20261[2], "final_exam", 6.50, dt.date(2026, 12, 1))
    add_score(student_ids[0], sec_20261[4], "final_exam", 7.75, dt.date(2026, 12, 29))

    while len(data["ug_exam_score"]) < cfg["scores"]:
        st = rng.choice(student_ids)
        sid = rng.choice(data["ug_class_section"])[0]
        cid = sec_by_id[sid][2]
        kind = "thesis" if cid == 4 else "final_exam"
        grade = round(rng.uniform(3.0, 9.5) * 4) / 4.0
        days_back = rng.randint(1, 60)
        pub_dt = REFERENCE_DATE - dt.timedelta(days=days_back)
        add_score(st, sid, kind, grade, pub_dt)

    dip_id = 1
    for st in rng.sample(student_ids, min(len(student_ids), max(25, len(student_ids) // 2))):
        prog = rng.choice(PROGRAMS)[0]
        yr = rng.choice([2024, 2025, 2026])
        dtype = rng.choices(["bachelor", "vstep_cert", "master"], weights=[60, 30, 10])[0]
        serial = f"FTU-{yr}-{dtype[:3].upper()}-{dip_id:05d}"
        data["ug_diploma"].append((dip_id, serial, st, prog, yr, dtype))
        dip_id += 1

    crit_id = 1
    standards_map = {1: "FIBAA", 2: "MOET_2016", 3: "FIBAA", 4: "AUN-QA", 5: "MOET_2016", 6: "FIBAA"}
    for pid_p, pcode, _, _ in PROGRAMS:
        std = standards_map[pid_p]
        for grp in range(1, 6):
            for sub in (1, 2):
                data["qc_accreditation_criterion"].append(
                    (crit_id, std, pid_p, f"TC {grp}.{sub}", f"Tiêu chí {grp}.{sub} chuẩn {std} cho CTĐT {pcode}")
                )
                crit_id += 1

    ev_id = 1
    for i in range(45):
        owner = rng.choice([1, 2, 3, 4, 5, 6, 8, 9, 10])
        idate = (REFERENCE_DATE - dt.timedelta(days=rng.randint(15, 700))).isoformat()
        code = f"H{(i % 9) + 1}.{(i // 9) + 1:02d}.{i+1:02d}"
        data["qc_evidence"].append(
            (ev_id, code, f"Minh chứng chuẩn hóa #{i+1} về quản trị chất lượng & đào tạo FTU", owner, idate, f"https://drive.ftu.edu.vn/qc/{code}.pdf")
        )
        ev_id += 1

    all_crit_ids = [c[0] for c in data["qc_accreditation_criterion"]]
    covered_crit_ids = all_crit_ids[: int(len(all_crit_ids) * 0.85)]
    ev_crit_pairs = set()
    for eid in range(1, 6):
        for cid_c in rng.sample(covered_crit_ids, min(6, len(covered_crit_ids))):
            ev_crit_pairs.add((eid, cid_c))
    for cid_c in covered_crit_ids:
        for eid in rng.sample(range(1, ev_id), rng.randint(1, 3)):
            ev_crit_pairs.add((eid, cid_c))
    for eid, cid_c in sorted(ev_crit_pairs):
        data["qc_evidence_criterion"].append((eid, cid_c, rng.choice(qc_officers), "2026-12-10 09:00:00"))

    req_id = 1
    app_id = 1
    appeal_id = 1
    ver_id = 1
    rev_id = 1
    aud_id = 1
    coord_id = 1
    comp_id = 1

    def add_request(person_id, assignee_id, term, rtype, status, retention, opened_dt, closed_dt=None):
        nonlocal req_id
        data["fact_request"].append((req_id, person_id, 1, assignee_id, term, rtype, status, retention, opened_dt, closed_dt))
        cur = req_id
        req_id += 1
        return cur

    def add_approval(r_id, unit_id, approver_id, decision, comment, decided_dt):
        nonlocal app_id
        data["core_approval"].append((app_id, r_id, unit_id, approver_id, decision, comment, decided_dt))
        app_id += 1

    def add_coord(r_id, target_unit, summary, due_dt, resp_dt, reminders, channel):
        nonlocal coord_id
        data["qc_unit_coordination"].append((coord_id, r_id, target_unit, summary, due_dt, resp_dt, reminders, channel))
        coord_id += 1

    candidate_scores = [s for s in data["ug_exam_score"] if s[0] not in (1, 2, 3)]
    rng.shuffle(candidate_scores)
    appeal_scores = candidate_scores[: cfg["appeals"]]
    statuses_cycle = ["completed", "forwarded", "received", "processing", "need_info"]

    for idx, sc in enumerate(appeal_scores):
        sc_id, st_id, sec_i, _, orig_g, pub_iso = sc
        pub_d = dt.date.fromisoformat(pub_iso)
        max_valid = add_working_days(pub_d, 5)
        offset = rng.randint(0, 4)
        sub_d = min(add_working_days(pub_d, offset), max_valid)
        st_status = statuses_cycle[idx % len(statuses_cycle)]
        if idx == 2:
            st_status = "received"
        opened = f"{sub_d.isoformat()} {rng.randint(8, 16):02d}:{rng.randint(0, 59):02d}:00"
        closed = f"{(sub_d + dt.timedelta(days=rng.randint(1, 3))).isoformat()} 15:30:00" if st_status == "completed" else None
        term = sec_by_id[sec_i][3]
        fac_unit = course_faculty[sec_by_id[sec_i][2]]

        rid = add_request(st_id, rng.choice(qc_officers), term, "grade_appeal", st_status, 5, opened, closed)
        regraded = None
        reviewer = None
        if st_status == "completed":
            delta = rng.choice([0.0, 0.25, 0.5, 0.75, -0.25])
            regraded = max(0.0, min(10.0, round((orig_g + delta) * 4) / 4.0))
            reviewer = rng.choice(lecturer_ids)
            add_approval(rid, fac_unit, reviewer, "approved", "Khoa đã chấm lại bài thi theo hội đồng", closed)
            add_approval(rid, 1, rng.choice(qc_leaders), "approved", "Phòng QLCL&TT duyệt và gửi Zamora sang QLĐT", closed)
            add_coord(rid, 2, "Cập nhật điểm sau phúc khảo lên Edusoft", (sub_d + dt.timedelta(days=3)).isoformat(), closed, 0, "Zamora")
        elif st_status == "forwarded":
            reviewer = rng.choice(lecturer_ids)
            due = (REFERENCE_DATE - dt.timedelta(days=rng.randint(1, 8))) if rng.random() < 0.4 else (REFERENCE_DATE + dt.timedelta(days=rng.randint(2, 7)))
            add_coord(rid, fac_unit, "Lập hội đồng chấm lại bài thi phúc khảo", due.isoformat(), None, rng.randint(0, 3), "Zamora")

        data["qc_grade_appeal"].append((appeal_id, rid, sc_id, "Đề nghị xem xét lại điểm bài thi/cộng điểm thành phần", regraded, reviewer, sub_d.isoformat()))
        appeal_id += 1

    for idx in range(cfg["verifies"]):
        ext_p = rng.choice(external_ids)
        org = ORGS[idx % len(ORGS)]
        st_status = rng.choices(["completed", "need_info", "processing", "received"], weights=[55, 15, 15, 15])[0]
        opened_d = REFERENCE_DATE - dt.timedelta(days=rng.randint(1, 45))
        opened = f"{opened_d.isoformat()} 09:30:00"
        closed = f"{(opened_d + dt.timedelta(days=2)).isoformat()} 16:00:00" if st_status == "completed" else None
        rid = add_request(ext_p, rng.choice(qc_officers), "20261", "diploma_verify", st_status, 10, opened, closed)
        if st_status == "completed":
            dip = rng.choice(data["ug_diploma"])
            add_approval(rid, 1, rng.choice(qc_leaders), "approved", "Khớp sổ gốc QLĐT, đã ký công văn trả lời", closed)
            data["qc_diploma_verification"].append((ver_id, rid, org, dip[1], dip[0], "valid"))
        elif st_status == "need_info":
            data["qc_diploma_verification"].append((ver_id, rid, org, f"FTU-FAKE-{90000+idx}", None, "not_found"))
        else:
            dip = rng.choice(data["ug_diploma"])
            data["qc_diploma_verification"].append((ver_id, rid, org, dip[1], dip[0], "pending"))
        ver_id += 1

    doc_types = ["regulation", "contract", "decision", "mou"]
    for idx in range(cfg["legal"]):
        src_u = rng.choice([2, 3, 5, 6, 7, 8, 9, 10, 11])
        st_status = rng.choices(["completed", "processing", "need_info", "forwarded"], weights=[45, 25, 15, 15])[0]
        opened_d = REFERENCE_DATE - dt.timedelta(days=rng.randint(2, 60))
        opened = f"{opened_d.isoformat()} 10:00:00"
        closed = f"{(opened_d + dt.timedelta(days=5)).isoformat()} 17:00:00" if st_status == "completed" else None
        rid = add_request(rng.choice(lecturer_ids + staff_ids), rng.choice(qc_officers), "20261", "legal_review", st_status, 10, opened, closed)
        comp = "compliant" if st_status == "completed" else ("revision_required" if st_status in ("need_info", "processing") else "pending")
        if st_status == "completed":
            add_approval(rid, 1, rng.choice(qc_leaders), "approved", "Hồ sơ đảm bảo tuân thủ quy định pháp luật & quy chế FTU", closed)
        else:
            due = (REFERENCE_DATE - dt.timedelta(days=rng.randint(1, 6))) if rng.random() < 0.35 else (REFERENCE_DATE + dt.timedelta(days=rng.randint(2, 10)))
            add_coord(rid, src_u, "Bổ sung căn cứ pháp lý và điều khoản sửa đổi dự thảo", due.isoformat(), None, rng.randint(0, 2), "Zamora")
        data["qc_legal_review"].append((rev_id, rid, src_u, doc_types[idx % 4], f"Dự thảo văn bản pháp chế #{idx+1} học kỳ 20261", comp))
        rev_id += 1

    for idx in range(cfg["audits"]):
        tgt_u = rng.choice([2, 3, 4, 5, 6, 7, 10, 12])
        st_status = rng.choices(["completed", "forwarded", "processing"], weights=[40, 40, 20])[0]
        opened_d = REFERENCE_DATE - dt.timedelta(days=rng.randint(5, 70))
        opened = f"{opened_d.isoformat()} 08:15:00"
        closed = f"{(opened_d + dt.timedelta(days=10)).isoformat()} 16:45:00" if st_status == "completed" else None
        rid = add_request(rng.choice(qc_leaders), rng.choice(qc_officers), "20261", "internal_audit", st_status, 10, opened, closed)
        lvl = rng.choices(["none", "minor", "major", "critical"], weights=[25, 50, 20, 5])[0]
        if st_status == "completed":
            add_approval(rid, 1, rng.choice(qc_leaders), "approved", "Đã ban hành kết luận kiểm tra nội bộ", closed)
        else:
            due = (REFERENCE_DATE - dt.timedelta(days=rng.randint(1, 10))) if rng.random() < 0.5 else (REFERENCE_DATE + dt.timedelta(days=rng.randint(1, 10)))
            add_coord(rid, tgt_u, "Gửi báo cáo giải trình khắc phục sau kiểm tra nội bộ", due.isoformat(), None, rng.randint(1, 4), "Zamora")
        data["qc_internal_audit"].append(
            (aud_id, rid, tgt_u, f"Kiểm tra tuân thủ quy trình nghiệp vụ đợt #{idx+1}", lvl, f"Kết luận kiểm soát nội bộ mức {lvl}", f"KL-KTNB-2026/{idx+10:03d}")
        )
        aud_id += 1

    for idx in range(cfg["ev_reqs"]):
        tgt_u = rng.choice([2, 3, 4, 5, 6, 8, 9, 10])
        st_status = rng.choices(["processing", "forwarded", "completed"], weights=[40, 40, 20])[0]
        opened_d = REFERENCE_DATE - dt.timedelta(days=rng.randint(3, 30))
        opened = f"{opened_d.isoformat()} 09:00:00"
        closed = f"{(opened_d + dt.timedelta(days=4)).isoformat()} 15:00:00" if st_status == "completed" else None
        rid = add_request(rng.choice(qc_leaders), rng.choice(qc_officers), "20261", "evidence_request", st_status, 10, opened, closed)
        if st_status == "completed":
            add_approval(rid, 1, rng.choice(qc_leaders), "approved", "Đã nghiệm thu minh chứng kiểm định", closed)
            add_coord(rid, tgt_u, "Nộp minh chứng kiểm định chất lượng định kỳ", (opened_d + dt.timedelta(days=5)).isoformat(), closed, 0, "System")
        else:
            due = (REFERENCE_DATE - dt.timedelta(days=rng.randint(1, 7))) if rng.random() < 0.55 else (REFERENCE_DATE + dt.timedelta(days=rng.randint(1, 8)))
            add_coord(rid, tgt_u, "Cung cấp minh chứng kiểm định phục vụ tự đánh giá FIBAA/MOET", due.isoformat(), None, rng.randint(0, 3), "System")

    if include_complaints:
        cats = ["academic", "tuition", "conduct", "administrative"]
        for idx in range(cfg["complaints"]):
            st_status = rng.choices(["received", "processing", "completed"], weights=[30, 50, 20])[0]
            opened_d = REFERENCE_DATE - dt.timedelta(days=rng.randint(1, 20))
            opened = f"{opened_d.isoformat()} 11:00:00"
            closed = f"{(opened_d + dt.timedelta(days=5)).isoformat()} 16:00:00" if st_status == "completed" else None
            rid = add_request(rng.choice(student_ids), rng.choice(qc_officers), "20261", "complaint", st_status, 10, opened, closed)
            if st_status == "completed":
                add_approval(rid, 1, rng.choice(qc_leaders), "approved", "Đã giải quyết và phản hồi công dân/người học", closed)
            anon = 1 if idx % 3 == 0 else 0
            res_due = (opened_d + dt.timedelta(days=15)).isoformat()
            data["qc_complaint"].append((comp_id, rid, cats[idx % 4], anon, rng.choice([2, 3, 5, 6, 7]), f"Phản ánh/khiếu nại nghiệp vụ #{idx+1}", res_due))
            comp_id += 1

    return data


def format_bulk_sql(data: dict, dialect: str = "postgres") -> str:
    lines = [
        f"-- Generated FTU Phòng Quản lý chất lượng và Tuân thủ Bulk Test Data ({dialect.upper()})",
        "-- Safe to execute right after schema creation (01..04).",
        "BEGIN;" if dialect == "postgres" else "PRAGMA foreign_keys = ON;\nBEGIN TRANSACTION;",
    ]
    order = [
        ("core_unit", "(unit_id, unit_code, unit_name)"),
        ("core_term", "(term, year, semester)"),
        ("core_holiday", "(holiday_date, holiday_name, calendar_type, is_working_day, note)"),
        ("core_deadline_policy", "(policy_code, unit_id, duration_days, counting_mode, exclude_weekends, exclude_public_holidays, exclude_university_breaks, include_start_date, policy_summary, legal_basis)"),
        ("core_person", "(person_id, full_name, birth_date, email, person_role)"),
        ("core_identifier", "(identifier_id, person_id, system_name, external_code)"),
        ("ug_program", "(program_id, program_code, program_name, faculty_id)"),
        ("ug_course", "(course_id, course_code, course_name, credits, faculty_id)"),
        ("ug_class_section", "(section_id, section_code, course_id, term, lecturer_id)"),
        ("ug_exam_score", "(score_id, student_id, section_id, exam_kind, original_grade, published_at)"),
        ("ug_diploma", "(diploma_id, serial_no, student_id, program_id, grad_year, degree_type)"),
        ("fact_request", "(request_id, person_id, unit_id, assignee_id, term, type, status, retention_years, opened_at, closed_at)"),
        ("core_approval", "(approval_id, request_id, unit_id, approver_id, decision, comment, decided_at)"),
        ("qc_grade_appeal", "(appeal_id, request_id, score_id, reason, regraded_score, reviewer_id, submitted_date)"),
        ("qc_diploma_verification", "(verify_id, request_id, requester_org, submitted_serial, diploma_id, verify_result)"),
        ("qc_accreditation_criterion", "(criterion_id, standard_name, program_id, criterion_code, description)"),
        ("qc_evidence", "(evidence_id, evidence_code, title, owner_unit_id, issue_date, file_uri)"),
        ("qc_evidence_criterion", "(evidence_id, criterion_id, mapped_by, mapped_at)"),
        ("qc_legal_review", "(review_id, request_id, source_unit_id, doc_type, doc_title, compliance_status)"),
        ("qc_internal_audit", "(audit_id, request_id, target_unit_id, audit_scope, finding_level, conclusion_text, zamora_doc_no)"),
        ("qc_unit_coordination", "(coord_id, request_id, target_unit_id, task_summary, due_date, responded_at, reminder_count, handoff_channel)"),
    ]
    if data["qc_complaint"]:
        order.append(("qc_complaint", "(complaint_id, request_id, category, is_anonymous, accused_unit_id, summary, resolution_due)"))

    for tbl, cols in order:
        rows = data[tbl]
        if not rows:
            continue
        batch_size = 200
        for i in range(0, len(rows), batch_size):
            chunk = rows[i : i + batch_size]
            vals_sql = []
            for r in chunk:
                row_items = list(r)
                if dialect == "postgres":
                    if tbl == "qc_complaint":
                        row_items[3] = bool(row_items[3])
                    elif tbl == "core_holiday":
                        row_items[3] = bool(row_items[3])
                    elif tbl == "core_deadline_policy":
                        for b_idx in (4, 5, 6, 7):
                            row_items[b_idx] = bool(row_items[b_idx])
                vals_sql.append("(" + ", ".join(sql_quote(x) for x in row_items) + ")")
            lines.append(f"INSERT INTO {tbl}{cols} VALUES\n  " + ",\n  ".join(vals_sql) + ";")

    if dialect == "postgres":
        for tbl, col in [
            ("core_unit", "unit_id"), ("core_person", "person_id"),
            ("core_identifier", "identifier_id"), ("ug_program", "program_id"),
            ("ug_course", "course_id"), ("ug_class_section", "section_id"),
            ("ug_exam_score", "score_id"), ("ug_diploma", "diploma_id"),
            ("fact_request", "request_id"), ("core_approval", "approval_id"),
            ("qc_grade_appeal", "appeal_id"), ("qc_diploma_verification", "verify_id"),
            ("qc_accreditation_criterion", "criterion_id"), ("qc_evidence", "evidence_id"),
            ("qc_legal_review", "review_id"), ("qc_internal_audit", "audit_id"),
            ("qc_unit_coordination", "coord_id"), ("qc_audit_log", "log_id"),
        ]:
            lines.append(f"SELECT setval(pg_get_serial_sequence('{tbl}', '{col}'), COALESCE((SELECT MAX({col}) FROM {tbl}), 1));")
        if data["qc_complaint"]:
            lines.append("SELECT setval(pg_get_serial_sequence('qc_complaint', 'complaint_id'), COALESCE((SELECT MAX(complaint_id) FROM qc_complaint), 1));")

    lines.append("COMMIT;")
    return "\n\n".join(lines) + "\n"


def load_sqlite_module():
    """Tải trực tiếp DDL & Queries từ local-sqlite/ftu_qc_mac_x86.py để đồng bộ 100%."""
    here = Path(__file__).resolve()
    candidates = [
        here.parent.parent / "local-sqlite" / "ftu_qc_mac_x86.py",
        here.with_name("ftu_qc_mac_x86.py"),
    ]
    target = next((p for p in candidates if p.exists()), None)
    if not target:
        raise FileNotFoundError("Không tìm thấy ftu_qc_mac_x86.py để nạp DDL SQLite.")
    spec = importlib.util.spec_from_file_location("ftu_mac_mod", target)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def run_sqlite_pipeline(db_path: Path, scale: str, seed: int, verify: bool, benchmark: bool, with_complaints: bool):
    mod = load_sqlite_module()
    if db_path.exists():
        db_path.unlink()

    t0 = time.perf_counter()
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")

    conn.executescript(mod.SQL_CORE)
    conn.executescript(mod.SQL_EXTERNAL)
    conn.executescript(mod.SQL_QC)
    conn.executescript(mod.SQL_TRIGGERS_VIEWS)

    # Khi verify=True, nạp base schema (không có complaint) để test Pre-Migration trước
    load_complaints_now = with_complaints and not verify
    if load_complaints_now:
        mod.apply_sqlite_migration(conn)
        conn.execute("DELETE FROM qc_complaint;")
        conn.execute("DELETE FROM fact_request WHERE type = 'complaint';")
        conn.commit()

    data = generate_dataset(scale=scale, seed=seed, include_complaints=load_complaints_now)
    bulk_sql = format_bulk_sql(data, dialect="sqlite")
    conn.executescript(bulk_sql)

    # Kích hoạt thử trigger audit log trên 1 đơn đang mở bằng ID thật từ DB (không hardcode)
    open_app = conn.execute("SELECT request_id FROM fact_request WHERE type='grade_appeal' AND status='forwarded' LIMIT 1").fetchone()
    lec_row = conn.execute("SELECT person_id FROM core_person WHERE person_role='lecturer' LIMIT 1").fetchone()
    staff_row = conn.execute("SELECT person_id FROM core_person WHERE person_role='staff' LIMIT 1").fetchone()
    if open_app and lec_row and staff_row:
        rid = open_app["request_id"]
        conn.execute("UPDATE qc_grade_appeal SET regraded_score = 8.0, reviewer_id = ? WHERE request_id = ?", (lec_row["person_id"], rid))
        conn.execute("INSERT INTO core_approval(request_id, unit_id, approver_id, decision, comment) VALUES (?, 1, ?, 'approved', 'Auto-verify audit trigger')", (rid, staff_row["person_id"]))
        conn.execute("UPDATE fact_request SET status = 'completed', closed_at = datetime('now') WHERE request_id = ?", (rid,))
        conn.commit()
    load_ms = round((time.perf_counter() - t0) * 1000, 1)

    total_rows = sum(len(v) for v in data.values())
    print(f"\n=== [SQLite] Đã tạo {db_path.name} (scale={scale}, seed={seed}) ===")
    print(f"Tổng số dòng đã nạp : {total_rows:,} dòng trong {load_ms} ms")
    for k, v in data.items():
        if v:
            print(f"  - {k:<28}: {len(v):>5} dòng")

    if verify:
        print("\n=== [SQLite] KIỂM THỬ BIÊN, TRIGGER & HỒI QUY TRUY VẤN ===")
        passed, total = 0, 0

        def check(label, ok, detail):
            nonlocal passed, total
            total += 1
            if ok:
                passed += 1
            print(f"  [{'PASS' if ok else 'FAIL'}] {label} -> {detail}")

        neg_cases = [
            ("CHECK điểm < 0", lambda: conn.execute("INSERT INTO ug_exam_score(student_id, section_id, exam_kind, original_grade, published_at) VALUES (1, 1, 'thesis', -0.5, '2026-12-25')")),
            ("CHECK điểm > 10", lambda: conn.execute("INSERT INTO ug_exam_score(student_id, section_id, exam_kind, original_grade, published_at) VALUES (1, 1, 'thesis', 10.5, '2026-12-25')")),
            ("UNIQUE mã Edusoft", lambda: conn.execute("INSERT INTO core_identifier(person_id, system_name, external_code) VALUES (2, 'Edusoft', '2311110001')")),
            ("FK person_id rác", lambda: conn.execute("INSERT INTO fact_request(person_id, unit_id, term, type, status) VALUES (999999, 1, '20261', 'grade_appeal', 'received')")),
            ("Trigger nộp trước ngày công bố", lambda: (
                conn.execute("INSERT INTO fact_request(request_id, person_id, unit_id, term, type, status) VALUES (99001, 1, 1, '20261', 'grade_appeal', 'received')"),
                conn.execute("INSERT INTO qc_grade_appeal(request_id, score_id, reason, submitted_date) VALUES (99001, 1, 'Early', '2026-12-20')"),
            )),
            ("Trigger quá hạn 5 ngày làm việc", lambda: (
                conn.execute("INSERT INTO fact_request(request_id, person_id, unit_id, term, type, status) VALUES (99002, 1, 1, '20261', 'grade_appeal', 'received')"),
                conn.execute("INSERT INTO qc_grade_appeal(request_id, score_id, reason, submitted_date) VALUES (99002, 2, 'Expired', '2026-12-26')"),
            )),
            ("Trigger chặn đóng đơn chưa duyệt", lambda: conn.execute(
                "UPDATE fact_request SET status='completed' WHERE request_id = (SELECT request_id FROM fact_request WHERE status='received' LIMIT 1)"
            )),
        ]
        for label, fn in neg_cases:
            try:
                fn()
                conn.rollback()
                check(label, False, "Không chặn được dữ liệu sai!")
            except sqlite3.IntegrityError as e:
                conn.rollback()
                check(label, True, str(e))

        # 6 Holiday & Deadline Policy verification cases (T-01..T-04, T-06)
        d1 = conn.execute("SELECT deadline_date FROM vw_exam_score_deadlines WHERE score_id = 1").fetchone()["deadline_date"]
        check("T-01: Weekend window (2026-12-23 -> 2026-12-30)", d1 == "2026-12-30", f"deadline={d1}")

        d3 = conn.execute("SELECT deadline_date FROM vw_exam_score_deadlines WHERE score_id = 3").fetchone()["deadline_date"]
        check("T-02a: Holiday crossing (2026-12-29 -> 2027-01-06)", d3 == "2027-01-06", f"deadline={d3}")

        try:
            conn.execute("SAVEPOINT sp_t02b")
            conn.execute("INSERT INTO fact_request(request_id, person_id, unit_id, term, type, status) VALUES (99003, 1, 1, '20261', 'grade_appeal', 'received')")
            conn.execute("INSERT INTO qc_grade_appeal(request_id, score_id, reason, submitted_date) VALUES (99003, 3, 'Holiday expired', '2027-01-07')")
            check("T-02b: Holiday crossing expired (2027-01-07 blocked)", False, "Không chặn 2027-01-07")
        except sqlite3.IntegrityError as e:
            check("T-02b: Holiday crossing expired (2027-01-07 blocked)", True, str(e))
        finally:
            conn.execute("ROLLBACK TO SAVEPOINT sp_t02b")
            conn.execute("RELEASE SAVEPOINT sp_t02b")

        try:
            conn.execute("SAVEPOINT sp_t03")
            conn.execute("INSERT INTO core_holiday(holiday_date, holiday_name, calendar_type, is_working_day, note) VALUES ('2027-01-02', 'Làm bù Thứ 7', 'compensatory_workday', 1, 'Test')")
            d3_comp = conn.execute("SELECT deadline_date FROM vw_exam_score_deadlines WHERE score_id = 3").fetchone()["deadline_date"]
            check("T-03: Compensatory workday override (2027-01-02 -> 2027-01-05)", d3_comp == "2027-01-05", f"deadline={d3_comp}")
        finally:
            conn.execute("ROLLBACK TO SAVEPOINT sp_t03")
            conn.execute("RELEASE SAVEPOINT sp_t03")

        try:
            conn.execute("SAVEPOINT sp_t04")
            conn.execute("UPDATE core_deadline_policy SET counting_mode = 'calendar_days' WHERE policy_code = 'grade_appeal'")
            d1_cal = conn.execute("SELECT deadline_date FROM vw_exam_score_deadlines WHERE score_id = 1").fetchone()["deadline_date"]
            check("T-04: Calendar-day policy mode (2026-12-23 -> 2026-12-28)", d1_cal == "2026-12-28", f"deadline={d1_cal}")
        finally:
            conn.execute("ROLLBACK TO SAVEPOINT sp_t04")
            conn.execute("RELEASE SAVEPOINT sp_t04")

        try:
            conn.execute("SAVEPOINT sp_t06")
            conn.execute("INSERT INTO core_holiday(holiday_date, holiday_name, calendar_type, is_working_day) VALUES ('2027-04-30', 'Invalid', 'public_holiday', 1)")
            check("T-06: core_holiday CHECK integrity", False, "Không chặn public_holiday + is_working_day=1")
        except sqlite3.IntegrityError as e:
            check("T-06: core_holiday CHECK integrity", True, str(e))
        finally:
            conn.execute("ROLLBACK TO SAVEPOINT sp_t06")
            conn.execute("RELEASE SAVEPOINT sp_t06")

        for code, _, req_mig, sql in mod.QUERIES:
            if req_mig:
                continue
            t1 = time.perf_counter()
            rows = conn.execute(sql).fetchall()
            dt_ms = round((time.perf_counter() - t1) * 1000, 2)
            check(f"[Pre-Mig] {code}", len(rows) > 0, f"{len(rows)} dòng ({dt_ms} ms)")

        mod.apply_sqlite_migration(conn)
        for code, _, _, sql in mod.QUERIES:
            t1 = time.perf_counter()
            rows = conn.execute(sql).fetchall()
            dt_ms = round((time.perf_counter() - t1) * 1000, 2)
            check(f"[Post-Mig] {code}", len(rows) > 0, f"{len(rows)} dòng ({dt_ms} ms)")

        print(f"==> TỔNG KẾT VERIFY: {passed}/{total} PASS")
        if passed != total:
            sys.exit(1)

    if benchmark:
        print("\n=== [SQLite] BENCHMARK & EXPLAIN QUERY PLAN (KIỂM TRA INDEX) ===")
        bench_queries = [
            ("Tra cứu đơn theo person_id + term (ix_fact_req_person_term)",
             "SELECT * FROM fact_request WHERE person_id = 1 AND term = '20261'"),
            ("Lọc đơn theo status + type (ix_fact_req_status_type)",
             "SELECT COUNT(*) FROM fact_request WHERE status = 'forwarded' AND type = 'grade_appeal'"),
            ("Cảnh báo đơn vị trễ hạn (ix_coord_due)",
             "SELECT * FROM qc_unit_coordination WHERE responded_at IS NULL AND due_date < '2026-12-26'"),
            ("Đếm minh chứng theo criterion_id (ix_ev_crit_criterion)",
             "SELECT criterion_id, COUNT(*) FROM qc_evidence_criterion WHERE criterion_id = 3 GROUP BY criterion_id"),
        ]
        for label, sql in bench_queries:
            plan = [r["detail"] for r in conn.execute("EXPLAIN QUERY PLAN " + sql).fetchall()]
            t1 = time.perf_counter()
            for _ in range(50):
                conn.execute(sql).fetchall()
            avg_ms = round((time.perf_counter() - t1) * 1000 / 50, 3)
            print(f"  • {label}: avg {avg_ms} ms/run")
            for p in plan:
                print(f"      PLAN: {p}")

    conn.close()


def run_postgres_pipeline(dsn: str, scale: str, seed: int, verify: bool, benchmark: bool, with_complaints: bool):
    try:
        import psycopg
    except ImportError:
        print("Lỗi: Chưa cài psycopg. Chạy: pip install 'psycopg[binary]>=3.2.0'", file=sys.stderr)
        sys.exit(1)

    data = generate_dataset(scale=scale, seed=seed, include_complaints=with_complaints)
    bulk_sql = format_bulk_sql(data, dialect="postgres")

    with psycopg.connect(dsn) as conn:
        t0 = time.perf_counter()
        conn.execute("""
            TRUNCATE TABLE
                qc_audit_log, qc_unit_coordination, qc_internal_audit, qc_legal_review,
                qc_evidence_criterion, qc_evidence, qc_accreditation_criterion,
                qc_diploma_verification, qc_grade_appeal, core_approval, fact_request,
                ug_diploma, ug_exam_score, ug_class_section, ug_course, ug_program,
                core_identifier, core_person, core_deadline_policy, core_holiday, core_term, core_unit
            RESTART IDENTITY CASCADE;
        """)
        conn.execute(bulk_sql)
        conn.commit()
        load_ms = round((time.perf_counter() - t0) * 1000, 1)
        total_rows = sum(len(v) for v in data.values())
        print(f"\n=== [PostgreSQL] Đã nạp {total_rows:,} dòng (scale={scale}, seed={seed}) trong {load_ms} ms ===")

        if verify:
            with conn.cursor() as cur:
                neg = [
                    ("CHECK điểm > 10", "INSERT INTO ug_exam_score(student_id, section_id, exam_kind, original_grade, published_at) VALUES (1, 1, 'thesis', 10.5, '2026-12-25')"),
                    ("UNIQUE Edusoft", "INSERT INTO core_identifier(person_id, system_name, external_code) VALUES (2, 'Edusoft', '2311110001')"),
                    ("Trigger quá hạn 5 ngày LV", "INSERT INTO fact_request(request_id, person_id, unit_id, term, type, status) VALUES (99002, 1, 1, '20261', 'grade_appeal', 'received'); INSERT INTO qc_grade_appeal(request_id, score_id, reason, submitted_date) VALUES (99002, 2, 'Expired', DATE '2026-12-26');"),
                    ("Trigger chặn đóng chưa duyệt", "UPDATE fact_request SET status='completed' WHERE request_id = (SELECT request_id FROM fact_request WHERE status='received' LIMIT 1)"),
                ]
                for label, sql in neg:
                    cur.execute("SAVEPOINT sp")
                    try:
                        cur.execute(sql)
                        cur.execute("ROLLBACK TO SAVEPOINT sp")
                        print(f"  [FAIL] {label}")
                        sys.exit(1)
                    except psycopg.Error as e:
                        cur.execute("ROLLBACK TO SAVEPOINT sp")
                        print(f"  [PASS] {label} -> {str(e).splitlines()[0]}")
                conn.commit()

        if benchmark:
            conn.execute("ANALYZE;")
            print("\n=== [PostgreSQL] EXPLAIN (ANALYZE, BUFFERS) ===")
            for label, sql in [
                ("Lọc fact_request(status, type)", "SELECT COUNT(*) FROM fact_request WHERE status = 'forwarded' AND type = 'grade_appeal'"),
                ("Cảnh báo đơn vị trễ hạn", "SELECT * FROM vw_overdue_coordination ORDER BY days_overdue DESC"),
                ("Minh chứng dùng chung N-N", "SELECT e.evidence_code, COUNT(ec.criterion_id) FROM qc_evidence e JOIN qc_evidence_criterion ec ON ec.evidence_id = e.evidence_id GROUP BY e.evidence_code"),
            ]:
                print(f"  • {label}:")
                for row in conn.execute("EXPLAIN (ANALYZE, BUFFERS) " + sql).fetchall():
                    print("     ", row[0])


def main():
    parser = argparse.ArgumentParser(description="FTU Phòng Quản lý chất lượng và Tuân thủ (TINE313) — Sinh dữ liệu test quy mô lớn & Benchmark")
    parser.add_argument("--target", choices=["sqlite", "postgres"], help="Đích nạp dữ liệu trực tiếp")
    parser.add_argument("--db", default="ftu_qc_bulk_test.db", help="Đường dẫn file SQLite đích")
    parser.add_argument("--dsn", default="postgresql://ftu_qc:ftu_qc_secret_change_me@127.0.0.1:5432/ftu_qc", help="Chuỗi kết nối PostgreSQL")
    parser.add_argument("--scale", choices=["small", "medium", "large"], default="medium", help="Quy mô dữ liệu test (mặc định: medium)")
    parser.add_argument("--seed", type=int, default=313, help="Seed ngẫu nhiên cố định để tái lập")
    parser.add_argument("--export-sql", help="Xuất ra file .sql thay vì nạp trực tiếp")
    parser.add_argument("--dialect", choices=["postgres", "sqlite"], default="postgres", help="Cú pháp SQL khi dùng --export-sql")
    parser.add_argument("--with-complaints", action="store_true", help="Sinh thêm dữ liệu Mảng 5 (qc_complaint)")
    parser.add_argument("--verify", action="store_true", help="Chạy kiểm thử biên + 13 query trước/sau migration")
    parser.add_argument("--benchmark", action="store_true", help="Chạy EXPLAIN PLAN & đo thời gian thực thi")
    args = parser.parse_args()

    if args.export_sql:
        data = generate_dataset(scale=args.scale, seed=args.seed, include_complaints=args.with_complaints)
        sql_text = format_bulk_sql(data, dialect=args.dialect)
        Path(args.export_sql).write_text(sql_text, encoding="utf-8")
        total_rows = sum(len(v) for v in data.values())
        print(f"Đã xuất {total_rows:,} dòng ({args.dialect}) ra {args.export_sql} ({len(sql_text):,} bytes)")
        return

    if args.target == "sqlite":
        run_sqlite_pipeline(Path(args.db), args.scale, args.seed, args.verify, args.benchmark, args.with_complaints)
    elif args.target == "postgres":
        run_postgres_pipeline(args.dsn, args.scale, args.seed, args.verify, args.benchmark, args.with_complaints)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()

# BÁO CÁO ĐỒ ÁN HỌC PHẦN TINE313 — QUẢN TRỊ CƠ SỞ DỮ LIỆU

**Đơn vị khảo sát & thiết kế:** Phòng Quản lý chất lượng và Tuân thủ (`QC`) — Trường Đại học Ngoại thương (FTU)  
**Kiến trúc triển khai:** Dual-Engine (Bản Server PostgreSQL + FastAPI + Docker & Bản Local SQLite 1-File)  
**Ngày hoàn thiện:** 26/12/2026 (Hạn nộp báo cáo: 31/12/2026)

---

## Chương 1. Giới thiệu đơn vị & Tổng hợp khảo sát thực tế

### 1.1. Tổng quan về Phòng Quản lý chất lượng và Tuân thủ (FTU)
Phòng Quản lý chất lượng và Tuân thủ là đơn vị chức năng tham mưu và tổ chức thực hiện 5 mảng công tác trọng yếu của Trường Đại học Ngoại thương:
1. **Đảm bảo chất lượng & kiểm định giáo dục** (tự đánh giá, kiểm định FIBAA, MOET, AUN-QA, quản lý kho minh chứng).
2. **Khảo thí** (tiếp nhận & xử lý đơn phúc khảo điểm thi kết thúc học phần và khóa luận tốt nghiệp, phối hợp chấm lại và bàn giao kết quả, xác minh văn bằng chứng chỉ).
3. **Pháp chế** (rà soát tính hợp pháp/tuân thủ của quy chế, hợp đồng, quyết định, MOU).
4. **Kiểm tra / kiểm soát nội bộ** (kiểm tra tuân thủ quy trình nghiệp vụ tại các đơn vị, ban hành kết luận).
5. **Tiếp công dân & giải quyết khiếu nại, tố cáo** *(được thiết kế thành pha mở rộng an toàn `migration_001_complaints.sql`)*.

### 1.2. Tổng hợp kết quả khảo sát thực tế
Thông qua biểu mẫu khảo sát gửi tới chuyên viên Phòng Quản lý chất lượng và Tuân thủ (chị Ánh — `26/12/2026`), nhóm thu được các thông số nghiệp vụ cốt lõi:

| Hạng mục khảo sát | Kết quả ghi nhận thực tế | Ánh xạ vào thiết kế CSDL |
| :--- | :--- | :--- |
| Phạm vi mảng trọng tâm | Xác nhận đủ 5 mảng; gợi ý đi sâu **4 mảng lõi (1, 2, 3, 4)** | 20 bảng lõi cho 4 mảng + `migration_001` cho Mảng 5 |
| Công cụ đang dùng (5/5) | Excel/Google Sheets, Forms, **Zamora, Edusoft**, hồ sơ giấy/scan, Email/Zalo | `core_identifier` nối mã `Edusoft`/`Zamora`/`HRM`/`AIS`/`FTUGate`; `handoff_channel` |
| Phạm vi phối hợp & trả kết quả | Phối hợp **Toàn trường**; bàn giao qua **Zamora và bản cứng** | `core_unit`, `qc_unit_coordination`, `handoff_channel` |
| Chuỗi trạng thái hồ sơ | `mới tiếp nhận` → `đang xử lý` → `cần bổ sung` → `chuyển đơn vị phối hợp` → `đã phê duyệt/hoàn tất` | `fact_request.status IN ('received','processing','need_info','forwarded','completed')` |
| Quy tắc phúc khảo điểm | **Trong vòng 5 ngày làm việc kể từ ngày công bố điểm** (gồm thi KTHP & KLTN) | `ug_exam_score.exam_kind IN ('final_exam','thesis')` + Trigger `trg_appeal_5_working_days` |
| Minh chứng kiểm định | **Có thể dùng chung** cho nhiều tiêu chí / CTĐT | Bảng trung gian N–N `qc_evidence_criterion` |
| 5 yêu cầu thường gặp nhất | Phúc khảo/tra cứu tiến độ; Xác minh văn bằng chứng chỉ; Hỏi danh mục minh chứng; Rà soát quy chế/hợp đồng; Gửi phản ánh/khiếu nại | 5 truy vấn `Q-01`..`Q-05` + `Q-06` sau migration |
| 3 nỗi đau rõ nhất | (1) Dữ liệu phân tán Excel/văn bản khó tổng hợp; (2) Nhập liệu thủ công nhiều lần / trùng lặp; (3) Tốn thời gian nhắc nhở đơn vị phối hợp đúng hạn | Chuẩn hóa 3NF + `core_identifier` + `vw_overdue_coordination` |
| Kỳ vọng & Lưu trữ | Chia sẻ dữ liệu dùng chung, liên thông hệ thống; Lưu trữ theo quy định Nhà trường | `core_*`, `ug_*`, `fact_request.retention_years` |

---

## Chương 2. Phân tích nghiệp vụ (4 yếu tố + Dữ liệu), Câu hỏi & Quy trình

### 2.1. Mô hình 4 yếu tố + Dữ liệu (4 Mục tiêu — 8 Nghiệp vụ `OP-01..08`)

| Mục tiêu | Mã | Nghiệp vụ | Trách nhiệm | Tài nguyên | Dữ liệu vào | Dữ liệu ra |
| :--- | :---: | :--- | :--- | :--- | :--- | :--- |
| **MT1:** Minh bạch, đúng hạn quy trình Khảo thí | `OP-01` | Tiếp nhận & kiểm tra điều kiện 5 ngày làm việc đơn phúc khảo (KTHP & KLTN) | Chuyên viên Phòng QLCL&TT | Quy chế thi, Edusoft | MSSV, `score_id`, `published_at`, `submitted_date` | Hồ sơ `fact_request` + `qc_grade_appeal` hợp lệ (hoặc bị Trigger chặn) |
| **MT1:** Minh bạch, đúng hạn quy trình Khảo thí | `OP-02` | Phối hợp Khoa chấm lại, phê duyệt & bàn giao điểm mới sang QLĐT | Hội đồng Khoa, Lãnh đạo Phòng QLCL&TT, QLĐT | Zamora, bản cứng, Edusoft | Điểm chấm lại `regraded_score`, `core_approval` | Điểm cập nhật, log kiểm toán `qc_audit_log`, nhiệm vụ bàn giao `Zamora` |
| **MT2:** Tập trung hóa kho minh chứng & xác minh văn bằng | `OP-03` | Quản lý kho minh chứng dùng chung N–N cho nhiều tiêu chí và CTĐT | Chuyên viên ĐBCL, các Khoa/Viện | Drive nội bộ, bộ tiêu chuẩn FIBAA/MOET | `qc_evidence`, `qc_accreditation_criterion` | Bảng ánh xạ `qc_evidence_criterion` tránh lưu trùng tệp |
| **MT2:** Tập trung hóa kho minh chứng & xác minh văn bằng | `OP-04` | Thống kê tỷ lệ phủ minh chứng theo từng CTĐT & bộ tiêu chuẩn | Chuyên viên ĐBCL | Báo cáo tự đánh giá | `ug_program`, `qc_accreditation_criterion`, `qc_evidence_criterion` | Tỷ lệ `%` phủ minh chứng & danh sách tiêu chí còn thiếu |
| **MT2:** Tập trung hóa kho minh chứng & xác minh văn bằng | `OP-05` | Tiếp nhận, đối chiếu sổ gốc QLĐT và trả kết quả xác minh văn bằng/VSTEP | Chuyên viên Khảo thí, QLĐT | Sổ gốc văn bằng `ug_diploma` | Số hiệu văn bằng `submitted_serial`, đơn vị đề nghị | Kết quả `valid` / `mismatch` / `not_found` & công văn phản hồi |
| **MT3:** Chuẩn hóa rà soát pháp chế & kiểm soát nội bộ | `OP-06` | Tiếp nhận, phân công và theo dõi tiến độ rà soát quy chế, hợp đồng, MOU | Chuyên viên Pháp chế, đơn vị trình | Quy chế FTU, văn bản pháp luật | Dự thảo văn bản, `source_unit_id`, `doc_type` | Trạng thái tuân thủ (`compliant`/`revision_required`) & hạn bổ sung |
| **MT3:** Chuẩn hóa rà soát pháp chế & kiểm soát nội bộ | `OP-07` | Ghi nhận kết luận kiểm tra/kiểm soát nội bộ kèm số văn bản Zamora | Tổ kiểm tra nội bộ, Lãnh đạo Phòng | Zamora, biên bản kiểm tra | `target_unit_id`, `audit_scope`, `finding_level` | Kết luận KTNB & mã văn bản `zamora_doc_no` |
| **MT4:** Điều phối liên đơn vị toàn trường | `OP-08` | Theo dõi giao việc liên đơn vị & thống kê số lần nhắc nhở quá hạn | Chuyên viên điều phối Phòng QLCL&TT | Zamora, Email, System | `qc_unit_coordination` (`due_date`, `responded_at`) | Bảng cảnh báo đơn vị trễ hạn `vw_overdue_coordination` |

### 2.2. Danh mục 5 câu hỏi thường gặp + Câu hỏi mở rộng
- **`Q-01`:** Đơn phúc khảo của em đang ở trạng thái nào, đã có điểm mới chưa?
- **`Q-02`:** Hồ sơ xác minh văn bằng/chứng chỉ này có khớp sổ gốc không?
- **`Q-03`:** Chương trình đào tạo nào còn thiếu minh chứng ở những tiêu chí nào?
- **`Q-04`:** Đề nghị rà soát quy chế/hợp đồng đang do ai phụ trách và hạn bổ sung là khi nào?
- **`Q-05`:** Những đơn vị nào đang trễ hạn phản hồi dữ liệu cần Phòng nhắc nhở ngay?
- **`Q-06` *(sau migration Mảng 5)*:** Danh sách phản ánh/khiếu nại hiện hành, phân loại ẩn danh và hạn giải quyết?

### 2.3. Sơ đồ Swimlane quy trình Phúc khảo điểm thi (liên thông 4 bên)

```mermaid
flowchart LR
    subgraph SV["Sinh viên"]
        A1["Nộp đơn phúc khảo<br/>(KTHP / KLTN)"]
        A2["Theo dõi trạng thái<br/>& nhận điểm mới"]
    end

    subgraph QC["Phòng Quản lý chất lượng và Tuân thủ"]
        B1["Tra Edusoft qua<br/>core_identifier"]
        B2{"Trigger kiểm tra<br/>≤ 5 ngày làm việc?"}
        B3["Tạo fact_request (received)<br/>+ qc_grade_appeal"]
        B4["Phê duyệt kết quả<br/>(core_approval) & đóng đơn"]
    end

    subgraph FAC["Khoa / Viện chuyên môn"]
        C1["Lập hội đồng chấm lại<br/>& cập nhật regraded_score"]
    end

    subgraph UG["Phòng Quản lý Đào tạo"]
        D1["Nhận bàn giao Zamora/bản cứng<br/>& cập nhật điểm Edusoft"]
    end

    A1 --> B1 --> B2
    B2 -- "Quá hạn" --> X["CSDL từ chối<br/>(BUSINESS_RULE)"]
    B2 -- "Hợp lệ" --> B3
    B3 -. "Chuyển đơn vị (Zamora)" .-> C1
    C1 -. "Trả biên bản chấm lại" .-> B4
    B4 -. "Bàn giao kết quả (Zamora+Hardcopy)" .-> D1
    D1 --> A2
```

---

## Chương 3. Thiết kế 3 mô hình dữ liệu & Ánh xạ quy tắc nghiệp vụ

### 3.1. Mô hình Khái niệm (Conceptual Model — chưa gắn khóa)

```mermaid
erDiagram
    DON_VI ||--o{ HO_SO_YEU_CAU : "tiếp nhận / phối hợp"
    CA_NHAN ||--o{ MA_HE_THONG : "sở hữu nhiều mã"
    CA_NHAN ||--o{ HO_SO_YEU_CAU : "gửi / phụ trách"
    HOC_KY ||--o{ HO_SO_YEU_CAU : "thuộc học kỳ"
    HO_SO_YEU_CAU ||--o{ PHE_DUYET : "qua các bước duyệt"
    DIEM_THI_GOC ||--o| DON_PHUC_KHAO : "được phúc khảo"
    HO_SO_YEU_CAU ||--|| DON_PHUC_KHAO : "chi tiết"
    HO_SO_YEU_CAU ||--|| XAC_MINH_VAN_BANG : "chi tiết"
    SO_GOC_VAN_BANG ||--o{ XAC_MINH_VAN_BANG : "đối chiếu"
    MINH_CHUNG }o--o{ TIEU_CHI_KIEM_DINH : "dùng chung N-N"
    HO_SO_YEU_CAU ||--|| RA_SOAT_PHAP_CHE : "chi tiết"
    HO_SO_YEU_CAU ||--|| KIEM_TRA_NOI_BO : "chi tiết"
    HO_SO_YEU_CAU ||--o{ DIEU_PHOI_DON_VI : "giao việc liên phòng"
```

### 3.2. Mô hình Logic chuẩn 3NF (trích xuất trực tiếp từ SQLite metadata `--erd`)

```mermaid
erDiagram
    core_approval {
        INTEGER approval_id "PK"
        INTEGER request_id "FK"
        INTEGER unit_id "FK"
        INTEGER approver_id "FK"
        TEXT decision
        TEXT comment
        TEXT decided_at
    }
    core_identifier {
        INTEGER identifier_id "PK"
        INTEGER person_id "FK"
        TEXT system_name
        TEXT external_code
    }
    core_person {
        INTEGER person_id "PK"
        TEXT full_name
        TEXT birth_date
        TEXT email
        TEXT person_role
    }
    core_term {
        TEXT term "PK"
        INTEGER year
        INTEGER semester
    }
    core_unit {
        INTEGER unit_id "PK"
        TEXT unit_code
        TEXT unit_name
    }
    fact_request {
        INTEGER request_id "PK"
        INTEGER person_id "FK"
        INTEGER unit_id "FK"
        INTEGER assignee_id "FK"
        TEXT term "FK"
        TEXT type
        TEXT status
        INTEGER retention_years
        TEXT opened_at
        TEXT closed_at
    }
    qc_accreditation_criterion {
        INTEGER criterion_id "PK"
        TEXT standard_name
        INTEGER program_id "FK"
        TEXT criterion_code
        TEXT description
    }
    qc_audit_log {
        INTEGER log_id "PK"
        TEXT table_name
        INTEGER record_id
        TEXT action
        TEXT old_value
        TEXT new_value
        INTEGER changed_by "FK"
        TEXT changed_at
    }
    qc_diploma_verification {
        INTEGER verify_id "PK"
        INTEGER request_id "FK"
        TEXT requester_org
        TEXT submitted_serial
        INTEGER diploma_id "FK"
        TEXT verify_result
    }
    qc_evidence {
        INTEGER evidence_id "PK"
        TEXT evidence_code
        TEXT title
        INTEGER owner_unit_id "FK"
        TEXT issue_date
        TEXT file_uri
    }
    qc_evidence_criterion {
        INTEGER evidence_id "PK,FK"
        INTEGER criterion_id "PK,FK"
        INTEGER mapped_by "FK"
        TEXT mapped_at
    }
    qc_grade_appeal {
        INTEGER appeal_id "PK"
        INTEGER request_id "FK"
        INTEGER score_id "FK"
        TEXT reason
        REAL regraded_score
        INTEGER reviewer_id "FK"
        TEXT submitted_date
    }
    qc_internal_audit {
        INTEGER audit_id "PK"
        INTEGER request_id "FK"
        INTEGER target_unit_id "FK"
        TEXT audit_scope
        TEXT finding_level
        TEXT conclusion_text
        TEXT zamora_doc_no
    }
    qc_legal_review {
        INTEGER review_id "PK"
        INTEGER request_id "FK"
        INTEGER source_unit_id "FK"
        TEXT doc_type
        TEXT doc_title
        TEXT compliance_status
    }
    qc_unit_coordination {
        INTEGER coord_id "PK"
        INTEGER request_id "FK"
        INTEGER target_unit_id "FK"
        TEXT task_summary
        TEXT due_date
        TEXT responded_at
        INTEGER reminder_count
        TEXT handoff_channel
    }
    ug_class_section {
        INTEGER section_id "PK"
        TEXT section_code
        INTEGER course_id "FK"
        TEXT term "FK"
        INTEGER lecturer_id "FK"
    }
    ug_course {
        INTEGER course_id "PK"
        TEXT course_code
        TEXT course_name
        INTEGER credits
        INTEGER faculty_id "FK"
    }
    ug_diploma {
        INTEGER diploma_id "PK"
        TEXT serial_no
        INTEGER student_id "FK"
        INTEGER program_id "FK"
        INTEGER grad_year
        TEXT degree_type
    }
    ug_exam_score {
        INTEGER score_id "PK"
        INTEGER student_id "FK"
        INTEGER section_id "FK"
        TEXT exam_kind
        REAL original_grade
        TEXT published_at
    }
    ug_program {
        INTEGER program_id "PK"
        TEXT program_code
        TEXT program_name
        INTEGER faculty_id "FK"
    }
    core_person ||--o{ core_approval : "approver_id"
    core_person ||--o{ core_identifier : "person_id"
    core_person ||--o{ fact_request : "assignee_id"
    core_person ||--o{ fact_request : "person_id"
    core_person ||--o{ qc_audit_log : "changed_by"
    core_person ||--o{ qc_evidence_criterion : "mapped_by"
    core_person ||--o{ qc_grade_appeal : "reviewer_id"
    core_person ||--o{ ug_class_section : "lecturer_id"
    core_person ||--o{ ug_diploma : "student_id"
    core_person ||--o{ ug_exam_score : "student_id"
    core_term ||--o{ fact_request : "term"
    core_term ||--o{ ug_class_section : "term"
    core_unit ||--o{ core_approval : "unit_id"
    core_unit ||--o{ fact_request : "unit_id"
    core_unit ||--o{ qc_evidence : "owner_unit_id"
    core_unit ||--o{ qc_internal_audit : "target_unit_id"
    core_unit ||--o{ qc_legal_review : "source_unit_id"
    core_unit ||--o{ qc_unit_coordination : "target_unit_id"
    core_unit ||--o{ ug_course : "faculty_id"
    core_unit ||--o{ ug_program : "faculty_id"
    fact_request ||--o{ core_approval : "request_id"
    fact_request ||--o{ qc_diploma_verification : "request_id"
    fact_request ||--o{ qc_grade_appeal : "request_id"
    fact_request ||--o{ qc_internal_audit : "request_id"
    fact_request ||--o{ qc_legal_review : "request_id"
    fact_request ||--o{ qc_unit_coordination : "request_id"
    qc_accreditation_criterion ||--o{ qc_evidence_criterion : "criterion_id"
    qc_evidence ||--o{ qc_evidence_criterion : "evidence_id"
    ug_class_section ||--o{ ug_exam_score : "section_id"
    ug_course ||--o{ ug_class_section : "course_id"
    ug_diploma ||--o{ qc_diploma_verification : "diploma_id"
    ug_exam_score ||--o{ qc_grade_appeal : "score_id"
    ug_program ||--o{ qc_accreditation_criterion : "program_id"
    ug_program ||--o{ ug_diploma : "program_id"
```

### 3.3. Mô hình Vật lý & Ánh xạ Quy tắc nghiệp vụ → Ràng buộc / Trigger

| Quy tắc nghiệp vụ (từ khảo sát) | Thực thi trong CSDL (SQLite & PostgreSQL) |
| :--- | :--- |
| Điểm thi gốc & điểm chấm lại phải nằm trong `[0..10]` | `CHECK (original_grade BETWEEN 0 AND 10)` và `CHECK (regraded_score IS NULL OR (regraded_score BETWEEN 0 AND 10))` |
| Mã nhân sự ở mỗi hệ thống ngoài không được trùng | `UNIQUE (system_name, external_code)` trên `core_identifier` |
| Một đầu điểm thi chỉ được nộp phúc khảo tối đa 1 lần | `UNIQUE` trên `qc_grade_appeal(score_id)` |
| Hồ sơ chỉ có 5 trạng thái chuẩn khảo sát | `CHECK (status IN ('received','processing','need_info','forwarded','completed'))` |
| Hạn nộp phúc khảo trong **5 ngày làm việc** từ `published_at` | Trigger `trg_appeal_5_working_days` (PL/pgSQL `fn_add_working_days` loại T7/CN & biểu thức `julianday` + `strftime('%w')` trên SQLite) |
| Không được hoàn tất hồ sơ khi chưa có phê duyệt | Trigger `trg_block_complete_without_approval` kiểm tra `core_approval.decision = 'approved'` |
| Tự động lưu vết lịch sử đổi trạng thái & điểm chấm lại | Trigger `trg_audit_request_status` & `trg_audit_appeal_regrade` ghi vào `qc_audit_log` |
| 1 minh chứng dùng chung nhiều tiêu chí / CTĐT | Khóa chính ghép `PRIMARY KEY (evidence_id, criterion_id)` trên `qc_evidence_criterion` |

**4 Chỉ mục (Index) tối ưu truy vấn thường xuyên:**
- `ix_fact_req_person_term ON fact_request(person_id, term)`
- `ix_fact_req_status_type ON fact_request(status, type)`
- `ix_coord_due ON qc_unit_coordination(responded_at, due_date)`
- `ix_ev_crit_criterion ON qc_evidence_criterion(criterion_id)`

**Đối chiếu cú pháp 2 Engine:**
- PostgreSQL dùng `GENERATED BY DEFAULT AS IDENTITY`, `NUMERIC(4,2)`, `DATE`, `TIMESTAMPTZ`, `BOOLEAN`, `STRING_AGG(..., ' | ')`, hàm `fn_add_working_days()`, và chạy `setval()` sau seed.
- SQLite dùng `INTEGER PRIMARY KEY AUTOINCREMENT`, `REAL`, `TEXT` (ISO-8601), `INTEGER (0/1)`, `GROUP_CONCAT(..., ' | ')`, `CAST(julianday(...) AS INTEGER)`, và bật `PRAGMA foreign_keys = ON;` trên mọi kết nối.

---

## Chương 4. Kết nối dữ liệu trung tâm & Chiến lược mở rộng an toàn

1. **Kết nối trung tâm (Single Source of Truth):**
   - `core_unit`, `core_term`, `core_person` là bảng gốc duy nhất toàn trường.
   - `core_identifier` hợp nhất mã rời rạc giữa `Edusoft`, `Zamora`, `HRM`, `AIS`, `FTUGate` về 1 `person_id`.
   - `fact_request` gom mọi loại yêu cầu toàn trường vào 1 bảng fact; `core_approval` xử lý phê duyệt đa cấp.
   - `ug_program`, `ug_course`, `ug_class_section`, `ug_exam_score`, `ug_diploma` thuộc sở hữu Phòng QLĐT (`ug_`), được Phòng QLCL&TT tham chiếu bằng khóa ngoại — **không tạo bản sao rời rạc**.
2. **Mở rộng an toàn Mảng 5 (`migration_001_complaints.sql`):**
   - Chỉ thêm bảng mới `qc_complaint` (FK `request_id -> fact_request`, `accused_unit_id -> core_unit`) và thêm cột cho phép NULL `is_confidential` vào `qc_unit_coordination`.
   - Không đổi tên cột, không xóa cột, không đổi khóa chính; `fact_request.type` kiểm tra `length(trim(type)) > 0` nên loại `'complaint'` hoạt động ngay mà không cần sửa cấu trúc `fact_request`.

---

## Chương 5. Kiểm thử 4 tầng & Benchmark thực tế

### 5.1. Kiểm thử chức năng & hồi quy trên bộ dữ liệu Demo (32/32 PASS trên cả 2 Engine)
- **Bản Local (SQLite 3.46.1):** Chạy `python3 local-sqlite/ftu_qc_mac_x86.py --test` đạt **`32/32 PASS` (`7,34 ms`)**; kiểm thử HTTP End-to-End qua `.venv/bin/pytest` đạt `100%` trên cả 17 endpoint.
- **Bản Server (PostgreSQL 17.12 + FastAPI trong Docker):** Chạy `docker compose exec -T web python /tests/run_checks.py` trong schema sandbox tách biệt đạt **`32/32 PASS` (`201,34 ms`)**; `.venv/bin/pytest -v tests/test_dual_engine.py` đạt **`9/9 PASSED` (`1,60 s`)** trên cả hai engine song song:
  - **Tầng 1–2 (4 Negative Tests):** CHECK điểm `11.5`, UNIQUE mã `Edusoft:2311110001`, Trigger quá 5 ngày làm việc (`2026-12-01` → `2026-12-26`), Trigger chặn đóng `request_id=3` chưa phê duyệt → **4/4 bị chặn chính xác**.
  - **Tầng 3 (13 truy vấn trước migration):** `OP-01` (3 dòng), `OP-02` (1), `OP-03` (4), `OP-04` (3), `OP-05` (2), `OP-06` (2), `OP-07` (1), `OP-08` (4), `Q-01` (3), `Q-02` (2), `Q-03` (2), `Q-04` (2), `Q-05` (3) → **13/13 PASS**.
  - **Tầng 4 (Migration Mảng 5 + 14 truy vấn hồi quy):** Sau khi áp dụng `migration_001_complaints.sql`, cả 13/13 truy vấn cũ trả về nguyên vẹn số dòng + `Q-06` trả về 1 dòng khiếu nại → **15/15 PASS**.

### 5.2. Kiểm thử tải & Benchmark Index bằng `testing/generate_test_data.py`
Đã sinh và kiểm chứng thực tế trên SQLite với 3 quy mô dữ liệu (`seed=313`):

| Quy mô | Tổng số dòng | Thời gian nạp | Kiểm thử biên & hồi quy | `OP-01` / `Q-01` | `Q-03` (thiếu MC) | `Q-05` (trễ hạn) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| `small` | 1.167 dòng | 13,2 ms | **34/34 PASS** | 50 dòng | 9 tiêu chí | 22 nhiệm vụ |
| `medium` | 3.065 dòng | 18,2 ms | **34/34 PASS** | 180 dòng | 9 tiêu chí | 55 nhiệm vụ |
| `large` | 8.331 dòng | 39,9 ms | **34/34 PASS** | 550 dòng | 9 tiêu chí | 181 nhiệm vụ |

**Kết quả `EXPLAIN QUERY PLAN` thực tế trên SQLite (trung bình 50 lần chạy):**

| Truy vấn kiểm chứng | Kế hoạch thực thi (`EXPLAIN QUERY PLAN`) | `small` | `medium` | `large` |
| :--- | :--- | :---: | :---: | :---: |
| Tra cứu đơn `person_id + term` | `SEARCH fact_request USING INDEX ix_fact_req_person_term (person_id=? AND term=?)` | 0,013 ms | 0,010 ms | 0,010 ms |
| Lọc đơn `status + type` | `SEARCH fact_request USING COVERING INDEX ix_fact_req_status_type (status=? AND type=?)` | 0,012 ms | 0,009 ms | 0,011 ms |
| Cảnh báo đơn vị trễ hạn | `SEARCH qc_unit_coordination USING INDEX ix_coord_due (responded_at=? AND due_date<?)` | 0,045 ms | 0,053 ms | 0,157 ms |
| Đếm minh chứng theo `criterion_id` | `SEARCH qc_evidence_criterion USING COVERING INDEX ix_ev_crit_criterion (criterion_id=?)` | 0,011 ms | 0,008 ms | 0,009 ms |

**Kết quả kiểm thử trực tiếp trên PostgreSQL 17.12 (`--scale large` — 8.331 dòng, nạp `301,3 ms`):**
- 4/4 Negative Tests (CHECK, UNIQUE, Trigger 5 ngày làm việc, Trigger chặn đóng chưa duyệt) → **4/4 PASS**.
- **Kết quả `EXPLAIN (ANALYZE, BUFFERS)` thực tế:**
  - `Lọc fact_request(status, type)` → `Bitmap Index Scan on ix_fact_req_status_type` (`shared hit=9`, **Execution Time: 0,062 ms**).
  - `Cảnh báo đơn vị trễ hạn` (`vw_overdue_coordination`, 181 dòng trễ hạn / 543 dòng) → `Hash Join` + `Sort` (`shared hit=26`, **Execution Time: 0,340 ms**).
  - `Minh chứng dùng chung N-N` → `HashAggregate` + `Hash Join` (`shared hit=2`, **Execution Time: 0,083 ms**).

---

## Chương 6. Kiến trúc Dual-Engine & Kết luận

- **Bản Server (`server-postgres/` & `ftu-qc-postgres-server.zip`):** PostgreSQL + FastAPI + psycopg v3 + Docker Compose, có OpenAPI `/docs`, schema sandbox kiểm thử, phù hợp triển khai VPS/HTTPS.
- **Bản Local (`local-sqlite/ftu_qc_mac_x86.py`):** 1 file Python stdlib duy nhất (0 thư viện ngoài, 0 CDN), tự sinh `ftu_qc_standalone.db`, chạy trực tiếp trên macOS x86_64 / Linux / Windows kể cả khi mất Internet.
- **Đối chiếu 3 tiêu chí chấm điểm TINE313:**
  1. **Đầy đủ:** 8/8 nghiệp vụ + 6/6 câu hỏi thường gặp đều có truy vấn SQL chạy trực tiếp trên cả 2 engine.
  2. **Kết nối:** Mọi dữ liệu chung tập trung tại `core_*`, `fact_request`, `ug_*`; liên thông đa mã qua `core_identifier`.
  3. **Mở rộng được:** Thêm Mảng 5 (`qc_complaint` + `is_confidential` NULL) với 0 ảnh hưởng tới 13 truy vấn cũ.

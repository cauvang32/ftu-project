# Kịch bản Thuyết trình 5 phút & Live Demo 90 giây (TINE313)
**Đơn vị:** Phòng Quản lý chất lượng và Tuân thủ (`QC`) — FTU

---

## 1. Cấu trúc 8 Slide (Tổng thời lượng ≤ 5 phút)

| Slide | Thời lượng | Nội dung cốt lõi |
| :---: | :---: | :--- |
| **1** | 0:00 – 0:15 | **Bìa & Giới thiệu đơn vị:** Phòng Quản lý chất lượng và Tuân thủ (FTU) — 5 mảng công tác (tập trung 4 mảng lõi + mở rộng Mảng 5). |
| **2** | 0:15 – 0:40 | **Nỗi đau từ khảo sát thực tế (chị Ánh):** 5/5 công cụ rời rạc (Excel, Forms, Zamora, Edusoft, Zalo); nhập lặp dữ liệu; 3 nỗi đau chính (phân tán, trùng lặp, tốn công nhắc nhở đơn vị trễ hạn). |
| **3** | 0:40 – 1:10 | **4 Mục tiêu & 8 Nghiệp vụ (`OP-01..08`):** Khảo thí (phúc khảo, xác minh văn bằng), ĐBCL (minh chứng N–N), Pháp chế, KTNB, Điều phối toàn trường. |
| **4** | 1:10 – 1:35 | **Swimlane Quy trình Phúc khảo:** Nhấn mạnh luồng liên đơn vị SV → Phòng QLCL&TT (check 5 ngày làm việc) → Khoa (chấm lại) → QLĐT (Zamora + bản cứng). |
| **5** | 1:35 – 2:20 | **ERD chuẩn 3NF & Lớp kết nối `core_*`:** `core_person` + `core_identifier` (gom Edusoft/Zamora/HRM/AIS), `fact_request`, `ug_*` dùng chung, `qc_*` nội bộ. |
| **6** | 2:20 – 3:55 | **Live Demo 90 giây** (trên giao diện Web 4 tab — bản Server PostgreSQL hoặc dự phòng Local SQLite). |
| **7** | 3:55 – 4:35 | **Mở rộng Mảng 5 & Benchmark thực tế:** `migration_001_complaints.sql` an toàn + kết quả 34/34 PASS trên 8.331 dòng (`< 0,2 ms` nhờ Index). |
| **8** | 4:35 – 5:00 | **Chốt 3 tiêu chí TINE313:** Đầy đủ (`14/14` query) · Kết nối (`core_*`, `ug_*`) · Mở rộng được (thêm Mảng 5, 0 lỗi hồi quy). |

---

## 2. Kịch bản bấm máy Live Demo 90 giây (Slide 6)

> **Chuẩn bị trước khi lên trình bày:** Bấm nút **Reset Demo DB** ở góc trên bên phải để đưa CSDL về trạng thái sạch ban đầu (20 bảng, 9 hồ sơ, chưa chạy migration).

1. **Giây 0–20 (Tab 1 — Tổng quan & ERD):**
   - Chỉ badge engine (`PostgreSQL` hoặc `SQLite Local`) và số liệu `20 bảng`, `9 hồ sơ`, `3 nhiệm vụ trễ hạn`.
   - Kéo xuống mục ERD: *"Sơ đồ này được sinh trực tiếp từ metadata thật của CSDL, không phải hình vẽ tĩnh."*
2. **Giây 20–50 (Tab 2 — Demo Phúc khảo & 2 Trigger nghiệp vụ):**
   - Bấm **Tra cứu Edusoft** mã `2311110001` → chỉ `core_identifier` nối `Edusoft` & `FTUGate`.
   - Bấm **Thử nộp quá hạn** ở môn công bố `2026-12-01` → **Banner đỏ hiện lỗi Trigger 5 ngày làm việc**.
   - Bấm **Nộp phúc khảo** ở môn `TINE313` công bố `2026-12-23` → **Thành công (`request_id = 10`)**.
   - Ở danh sách bên dưới, chọn đơn `received` (`#3`) → bấm **Thử đóng chưa duyệt** → **Banner đỏ hiện lỗi Trigger chặn đóng đơn chưa có `core_approval`**.
   - Bấm **Chuyển Khoa** → nhập điểm `8.0` → bấm **Phê duyệt & Đổi điểm** → chỉ bảng **`qc_audit_log`** tự động ghi nhận thay đổi trạng thái và điểm mới.
3. **Giây 50–70 (Tab 3 — 14 Truy vấn):**
   - Bấm nhanh `Q-03` (*CTĐT nào còn thiếu minh chứng?*) và `Q-05` (*Đơn vị nào đang trễ hạn cần nhắc nhở?*) → cho thấy kết quả trả về trong vài mili-giây; chỉ `Q-06` đang bị khóa.
4. **Giây 70–90 (Tab 4 — Mở rộng Mảng 5 & Auto-Test):**
   - Bấm **Áp dụng Migration Mảng 5** → quay lại Tab 3 hoặc chỉ `Q-06` đã mở khóa.
   - Bấm **Chạy Auto-Test (32 ca)** → bảng kết quả hiện **`32/32 PASS`** (4 ca Negative + 13 truy vấn trước migration + Migration + 14 truy vấn hồi quy).

# FTU · Phòng Quản lý chất lượng và Tuân thủ (TINE313) — Bản Server PostgreSQL

## 1. Khởi chạy nhanh bằng Docker Compose
```bash
cp .env.example .env
docker compose up -d --build
```
- **Giao diện Web Demo (4 tab offline):** `http://localhost:8313`
- **Tài liệu OpenAPI (Swagger):** `http://localhost:8313/docs`
- **PostgreSQL (chỉ bind localhost):** cổng `5432` (tự nạp `01_core.sql` → `05_seed.sql` khi khởi tạo volume mới)

## 2. Chạy bộ kiểm thử tự động (32 Test Cases trong schema sandbox)
```bash
docker compose exec web python /tests/run_checks.py
```
Bộ kiểm thử tự động xác minh:
1. **4 Negative Tests**: CHECK điểm `0..10`, UNIQUE mã `Edusoft`, Trigger quá hạn **5 ngày làm việc**, Trigger chặn đóng đơn chưa phê duyệt.
2. **13/13 truy vấn gốc** (`OP-01..08` + `Q-01..05`) trước migration.
3. **Áp dụng `db/migrations/migration_001_complaints.sql`** (mở rộng an toàn Mảng 5 — Tiếp công dân & Khiếu nại).
4. **Hồi quy 13/13 truy vấn cũ + truy vấn mới `Q-06`** sau migration.

## 3. Triển khai Reverse Proxy HTTPS trên VPS
- Đặt `127.0.0.1:5432:5432` (hoặc bỏ mục `ports` của `db`) để không lộ cổng PostgreSQL ra Internet.
- Trỏ Nginx / Nginx Proxy Manager vào `http://127.0.0.1:8313`.
- Trước buổi thuyết trình, bấm nút **Reset Demo DB** ở góc trên bên phải để đưa dữ liệu về trạng thái sạch trước migration.

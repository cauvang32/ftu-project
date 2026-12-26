# Hướng dẫn Sử dụng Bản Local (macOS · Windows x86_64 · Python 3)

**Bản Local** đóng gói toàn bộ CSDL SQLite 3 (20 bảng 3NF, 4 Index, 4 Trigger, 2 View, dữ liệu mẫu FTU, 14 truy vấn, `migration_001` Mảng 5, bộ Auto-Test 32 ca và Web UI 4 tab offline) vào **1 tệp duy nhất** — chạy độc lập hoàn toàn không cần Docker hay Internet.

---

## 1. Cách chạy theo từng hệ điều hành

### A. Trên macOS (hỗ trợ cả Intel `x86_64` và Apple Silicon `arm64`, macOS 12+)
Tải tệp **`ftu-qc-demo-macos-universal2`** (và `.sha256`) từ mục **Releases** trên GitHub:

```bash
# 1. Kiểm tra toàn vẹn SHA-256
shasum -a 256 -c ftu-qc-demo-macos-universal2.sha256

# 2. Gỡ cờ Gatekeeper (chỉ cần làm 1 lần sau khi tải từ GitHub) & cấp quyền chạy
xattr -d com.apple.quarantine ./ftu-qc-demo-macos-universal2
chmod +x ./ftu-qc-demo-macos-universal2

# 3. Chạy Web Demo (tự mở trình duyệt tại http://127.0.0.1:8313)
./ftu-qc-demo-macos-universal2
```
*(Nếu tự build trên máy Mac từ mã nguồn: `cd local-sqlite && ./build_mac_x86.sh`.)*

### B. Trên Windows x86_64 (Windows 10 / 11 / Server 64-bit)
Tải tệp **`ftu-qc-demo-windows-x64.exe`** (và `.sha256`) từ mục **Releases** trên GitHub:

1. Mở PowerShell tại thư mục chứa tệp vừa tải và kiểm tra mã băm SHA-256:
   ```powershell
   Get-FileHash .\ftu-qc-demo-windows-x64.exe -Algorithm SHA256
   Get-Content .\ftu-qc-demo-windows-x64.exe.sha256
   ```
2. Nhấp đúp `ftu-qc-demo-windows-x64.exe` hoặc chạy trong PowerShell:
   ```powershell
   .\ftu-qc-demo-windows-x64.exe
   ```
   *(Nếu Windows SmartScreen hiện cảnh báo tệp tải từ Internet chưa ký số, chọn **More info → Run anyway**.)*
3. *(Tùy chọn tự build trên Windows từ mã nguồn)*:
   ```powershell
   cd local-sqlite
   .\build_windows.ps1
   ```

### C. Chạy trực tiếp bằng Python 3 (Linux / macOS / Windows — 0 thư viện ngoài)
Không cần `pip install`:
```bash
python3 local-sqlite/ftu_qc_mac_x86.py
```

---

## 2. Lưu trữ dữ liệu & Các lệnh CLI hỗ trợ

Khi chạy lần đầu, ứng dụng tự tạo tệp CSDL **`ftu_qc_standalone.db`** nằm **cùng thư mục với file `.exe` / binary / `.py`** để dữ liệu thay đổi khi demo luôn được lưu lại qua các lần tắt/mở.

| Lệnh CLI | Công dụng |
| :--- | :--- |
| `(mặc định, không tham số)` | Khởi tạo DB (nếu chưa có), bật web server tại `http://127.0.0.1:8313` và tự mở trình duyệt |
| `--test` | Chạy đủ **32 ca kiểm thử tự động** trong DB tạm tách biệt (không làm bẩn `ftu_qc_standalone.db`) |
| `--erd` | Đọc metadata trực tiếp từ SQLite (`PRAGMA`) và in mã **Mermaid `erDiagram`** ra terminal |
| `--reset` | Xóa DB hiện tại (gồm cả tệp `-wal`/`-shm`) và tạo lại trạng thái sạch ban đầu (20 bảng, 9 hồ sơ) |
| `--port 9000` | Đổi cổng web server (mặc định `8313`) |
| `--db /duong/dan/custom.db` | Chỉ định đường dẫn tệp SQLite `.db` riêng |
| `--no-browser` | Không tự mở trình duyệt khi khởi động |
| `--export-ddl <thư_mục>` | Xuất trọn bộ file `.sql` tách rời (`01_core.sql`..`06_queries.sql` + `migrations/`) |

Ví dụ:
```bash
./ftu-qc-demo-macos-universal2 --test
./ftu-qc-demo-macos-universal2 --erd > erd.mmd
./ftu-qc-demo-macos-universal2 --port 8080 --no-browser
```

---

## 3. Hướng dẫn thao tác trên Giao diện Web 4 Tab (`http://127.0.0.1:8313`)

1. **Tab 1 — Tổng quan & ERD 3NF:**
   - Xem nhanh KPI (20 bảng, 9 hồ sơ, 3 nhiệm vụ trễ hạn, 4 minh chứng dùng chung).
   - Bấm **Copy Mermaid ERD** để dán vào `mermaid.live` xuất ảnh SVG/PNG cho báo cáo.
2. **Tab 2 — Demo Phúc khảo (Live Workflow):**
   - Bấm **Tra cứu Edusoft** với mã `2311110001` để xem các mã định danh liên thông (`Edusoft`, `FTUGate`) và 2 đầu điểm mẫu:
     - Môn công bố `2026-12-01` → bấm **Thử nộp quá hạn (Test Trigger)** → bị Trigger **5 ngày làm việc** chặn ngay lập tức.
     - Môn `TINE313` công bố `2026-12-23` → bấm **Nộp phúc khảo** → tạo đơn thành công.
   - Ở danh sách bên dưới (ví dụ đơn `received` `#3`):
     - Bấm **Thử đóng chưa duyệt** → bị Trigger chặn vì chưa có bản ghi `approved` trong `core_approval`.
     - Bấm **Chuyển Khoa** → nhập điểm mới → bấm **Phê duyệt & Đổi điểm** → kiểm tra bảng **`qc_audit_log`** tự động ghi nhận lịch sử thay đổi.
3. **Tab 3 — 14 Truy vấn (`OP-01..08` & `Q-01..06`):**
   - Bấm từng mục bên trái để chạy SQL thật trên CSDL và xem câu SQL, số dòng, thời gian thực thi (`ms`).
   - Truy vấn `Q-06` (Mảng 5) mặc định bị khóa cho đến khi áp dụng migration ở Tab 4.
4. **Tab 4 — Mở rộng Mảng 5 & Auto-Test (32 ca):**
   - Bấm **Áp dụng Migration Mảng 5** để thêm bảng `qc_complaint` và cột `is_confidential` (mở khóa `Q-06`).
   - Bấm **Chạy Auto-Test (32 ca)** để kiểm chứng 4 ca Negative + 13 truy vấn trước migration + Migration + 14 truy vấn hồi quy đạt `32/32 PASS`.
5. **Nút `Reset Demo DB` (góc trên bên phải):** Đưa CSDL về trạng thái sạch ban đầu trước giờ thuyết trình.

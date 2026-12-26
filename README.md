# FTU · Phòng Quản lý chất lượng và Tuân thủ (TINE313)

![Dual-Engine](https://img.shields.io/badge/Architecture-Dual--Engine%20(PostgreSQL%20%2B%20SQLite)-0f2942)
![Schema](https://img.shields.io/badge/Schema-3NF%20(20%20Base%20%2B%201%20Extension)-9e1b32)
![macOS](https://img.shields.io/badge/macOS-Universal2%20(x86__64%20%2B%20arm64)-137333)
![Tests](https://img.shields.io/badge/Verified-32%2F32%20Checks%20%26%209%2F9%20Pytest-137333)

Hệ thống cơ sở dữ liệu chuẩn **3NF** thiết kế theo kiến trúc **Dual-Engine (1 Lõi Nghiệp vụ — 2 Bản Triển khai)** cho **Phòng Quản lý chất lượng và Tuân thủ (`QC`)**, Trường Đại học Ngoại thương (FTU — Đồ án TINE313).

Toàn bộ lược đồ, ràng buộc toàn vẹn, 4 Trigger nghiệp vụ, 2 View, 14 truy vấn (`OP-01..08`, `Q-01..06`), bộ mở rộng an toàn Mảng 5 (`migration_001_complaints.sql`) và giao diện Web SPA 4 tab hoạt động **100% offline** (không CDN) đều được đồng bộ tuyệt đối giữa 2 engine:
1. **Bản Server (`server-postgres/`):** PostgreSQL 17 + FastAPI + `psycopg` v3 + Docker Compose + OpenAPI (`/docs`).
2. **Bản Local 1-File (`local-sqlite/ftu_qc_mac_x86.py`):** 100% Python Standard Library + SQLite 3 (0 thư viện ngoài), có thể đóng gói thành **1 file nhị phân macOS `universal2` duy nhất** chạy được trên cả Intel (`x86_64`) lẫn Apple Silicon (`arm64`).

---

## 1. Kiến trúc Dual-Engine

```mermaid
flowchart TB
    UI["Web SPA 4 Tab (100% Offline, 0 CDN)<br/>Tong quan & ERD · Phuc khao · 14 Queries · Migration & Auto-Test"]
    UI -->|HTTP / JSON| API_PG["Bản Server: FastAPI + Uvicorn + psycopg v3<br/>OpenAPI /docs · Schema Sandbox Test"]
    UI -->|HTTP / JSON| API_SQ["Bản Local: http.server + ThreadingMixIn<br/>1 File Python Stdlib · 0 Dependency"]

    API_PG --> DB_PG[("PostgreSQL 17 (Docker)<br/>PGDATA /var/lib/postgresql/pgdata<br/>fn_add_working_days() · PL/pgSQL Triggers")]
    API_SQ --> DB_SQ[("SQLite 3 (ftu_qc_standalone.db)<br/>PRAGMA foreign_keys = ON<br/>julianday() + strftime('%w') Triggers")]

    GEN["testing/generate_test_data.py<br/>small (1.167) · medium (3.065) · large (8.331)"] -.->|Nạp trực tiếp / Export .sql| DB_PG
    GEN -.->|Nạp trực tiếp / Verify 34/34| DB_SQ
```

| Thành phần | Bản Server (`server-postgres/`) | Bản Local 1-File (`local-sqlite/`) |
| :--- | :--- | :--- |
| **CSDL** | PostgreSQL 17 (`postgres:17-alpine`) | SQLite 3 (tích hợp sẵn trong Python 3) |
| **Backend / API** | FastAPI + Uvicorn + `psycopg[binary]` (`/docs` Swagger) | `http.server` + `ThreadingMixIn` (100% Python stdlib) |
| **Đóng gói** | `docker-compose.yml` (`db` + `web`) / `ftu-qc-postgres-server.zip` | 1 file `ftu_qc_mac_x86.py` hoặc 1 binary `universal2` (`x86_64` + `arm64`) |
| **Cơ chế Sandbox Test** | Tạo schema tạm `test_sandbox_<id>` rồi `DROP SCHEMA CASCADE` | Tạo DB tạm trong `tempfile.TemporaryDirectory()` rồi xóa |
| **Hạn 5 ngày làm việc** | Hàm PL/pgSQL `fn_add_working_days(DATE, INT)` bỏ T7/CN | Biểu thức `julianday()` + `CASE strftime('%w', published_at)` |

---

## 2. Mô hình Dữ liệu 3NF (20 Bảng gốc + 1 Bảng mở rộng)

### Tầng 1 — Bảng trung tâm (`01_core.sql`, 6 bảng)
- `core_unit(unit_id, unit_code, unit_name)` — Danh mục đơn vị FTU (`1: QC — Phòng Quản lý chất lượng và Tuân thủ`, `2: UG`, `3: SA`, `4: IT`, `5: FAC_FBF`, `6: FAC_IB`, `7: FIN`).
- `core_term(term, year, semester)` — Học kỳ chuẩn (`20252`, `20261`, `20262`).
- `core_person(person_id, full_name, birth_date, email, person_role)` — Bảng nhân sự gốc duy nhất (`student`, `lecturer`, `staff`, `external`).
- `core_identifier(identifier_id, person_id, system_name, external_code)` — Hợp nhất mã rời rạc giữa `Edusoft`, `Zamora`, `HRM`, `AIS`, `FTUGate` (`UNIQUE(system_name, external_code)`).
- `fact_request(request_id, person_id, unit_id, assignee_id, term, type, status, retention_years, opened_at, closed_at)` — Bảng fact trung tâm toàn trường; 5 trạng thái chuẩn khảo sát (`received`, `processing`, `need_info`, `forwarded`, `completed`).
- `core_approval(approval_id, request_id, unit_id, approver_id, decision, comment, decided_at)` — Phê duyệt đa cấp (`approved`, `rejected`, `need_info`).

### Tầng 2 — Tham chiếu QLĐT dùng chung (`02_external.sql`, 5 bảng)
- `ug_program` · `ug_course` · `ug_class_section` · `ug_exam_score` (`CHECK original_grade BETWEEN 0 AND 10`, `exam_kind IN ('final_exam', 'thesis')`) · `ug_diploma` (`serial_no UNIQUE`).

### Tầng 3 — Nghiệp vụ Phòng QLCL&TT (`03_qc_schema.sql`, 9 bảng + 4 Index)
- `qc_grade_appeal` — Đơn phúc khảo điểm (`request_id UNIQUE`, `score_id UNIQUE` chống nộp trùng).
- `qc_diploma_verification` — Xác minh văn bằng/chứng chỉ đối chiếu `ug_diploma`.
- `qc_accreditation_criterion` · `qc_evidence` · `qc_evidence_criterion` — Kho minh chứng dùng chung **N–N** cho nhiều tiêu chí và CTĐT (FIBAA/MOET).
- `qc_legal_review` — Rà soát quy chế, hợp đồng, quyết định, MOU (`regulation`, `contract`, `decision`, `mou`).
- `qc_internal_audit` — Kết luận kiểm tra/kiểm soát nội bộ kèm mã văn bản `zamora_doc_no`.
- `qc_unit_coordination` — Điều phối liên đơn vị (`due_date`, `responded_at`, `reminder_count`, `handoff_channel`).
- `qc_audit_log` — Nhật ký lưu vết chỉnh sửa tự động.

**4 Chỉ mục (Index):** `ix_fact_req_person_term`, `ix_fact_req_status_type`, `ix_coord_due`, `ix_ev_crit_criterion`.

### Tầng 4 — 4 Triggers & 2 Views (`04_triggers_views.sql`)
1. `trg_appeal_5_working_days`: Chặn nộp phúc khảo trước ngày công bố hoặc quá **5 ngày làm việc** (bỏ T7/CN).
2. `trg_block_complete_without_approval`: Chặn chuyển `fact_request.status = 'completed'` nếu chưa có dòng `approved` trong `core_approval`.
3. `trg_audit_request_status`: Tự ghi `qc_audit_log` khi đổi trạng thái hồ sơ.
4. `trg_audit_appeal_regrade`: Tự ghi `qc_audit_log` khi cập nhật `regraded_score`.
5. Views: `vw_request_tracker` và `vw_overdue_coordination`.

### Tầng 5 — Mở rộng an toàn Mảng 5 (`migration_001_complaints.sql`)
- Thêm bảng `qc_complaint` (Tiếp công dân & Khiếu nại, tố cáo) và thêm cột NULLable `is_confidential` vào `qc_unit_coordination` — **không đổi tên/xóa cột cũ hay đổi khóa chính**, toàn bộ 13 truy vấn trước đó tiếp tục chạy nguyên vẹn.

---

## 3. Danh sách 17 REST API Endpoints

| Method | Endpoint | Mô tả |
| :---: | :--- | :--- |
| `GET` | `/` | Giao diện Web SPA 4 tab (offline-ready) |
| `GET` | `/docs` | Tài liệu OpenAPI / Swagger *(chỉ có ở Bản Server FastAPI)* |
| `GET` | `/api/health` | Trạng thái kết nối, tên Engine & trạng thái Migration Mảng 5 |
| `GET` | `/api/overview` | Số liệu KPI (tổng bảng, hồ sơ, trễ hạn, minh chứng) & phân bố |
| `GET` | `/api/erd` | Sinh mã Mermaid `erDiagram` trực tiếp từ metadata CSDL |
| `GET` | `/api/lookup?code=...` | Tra cứu đa mã `core_identifier` (vd `2311110001`) & hạn 5 ngày LV |
| `GET` | `/api/appeals` | Danh sách đơn phúc khảo kèm trạng thái |
| `POST` | `/api/appeals` | Nộp đơn phúc khảo mới (kích hoạt Trigger 5 ngày làm việc) |
| `POST` | `/api/requests/{id}/forward` | Chuyển hồ sơ sang Khoa & tạo nhiệm vụ `qc_unit_coordination` |
| `POST` | `/api/requests/{id}/complete` | Đóng hồ sơ (kích hoạt Trigger chặn nếu chưa có `core_approval`) |
| `POST` | `/api/requests/{id}/approve` | Phê duyệt, cập nhật `regraded_score` & hoàn tất + ghi `qc_audit_log` |
| `GET` | `/api/audit` | Nhật ký chỉnh sửa tự động `qc_audit_log` |
| `GET` | `/api/queries` | Danh sách 14 truy vấn (`OP-01..08`, `Q-01..06`) & trạng thái khóa |
| `GET` | `/api/queries/{code}` | Thực thi 1 truy vấn, trả về SQL, số dòng, thời gian `elapsed_ms` |
| `GET` | `/api/migration` | Xem nội dung SQL `migration_001_complaints.sql` |
| `POST` | `/api/migrate` | Áp dụng Migration Mảng 5 (idempotent) |
| `POST` | `/api/tests` | Chạy bộ kiểm thử 32 ca trong DB/schema sandbox tách biệt |
| `POST` | `/api/reset` | Reset CSDL demo về trạng thái sạch ban đầu (20 bảng, 9 hồ sơ) |

---

## 4. Hướng dẫn chạy nhanh (Quickstart)

### A. Bản Local 1-File (SQLite — chạy mọi OS, 0 cài đặt)
```bash
# 1. Chạy Web Demo tại http://127.0.0.1:8313 (tự mở trình duyệt)
python3 local-sqlite/ftu_qc_mac_x86.py

# 2. Chạy bộ kiểm thử tự động 32 ca
python3 local-sqlite/ftu_qc_mac_x86.py --test

# 3. Xuất sơ đồ Mermaid ERD đọc trực tiếp từ SQLite
python3 local-sqlite/ftu_qc_mac_x86.py --erd

# 4. Reset DB demo về trạng thái sạch
python3 local-sqlite/ftu_qc_mac_x86.py --reset
```

### B. Đóng gói 1 Binary duy nhất cho macOS (`x86_64` Intel + `arm64` Apple Silicon)
File `local-sqlite/ftu_qc_mac_x86.py` chỉ dùng Python Standard Library nên có thể đóng gói thành **1 file thực thi `universal2` duy nhất** chạy native trên cả máy Mac Intel lẫn Mac M1/M2/M3/M4:
```bash
# Chạy trực tiếp trên máy Mac (cài Python.org universal2 3.12+ trước nếu muốn universal2)
cd local-sqlite
chmod +x build_mac_x86.sh
./build_mac_x86.sh            # mặc định build universal2 (x86_64 + arm64)
# hoặc: ./build_mac_x86.sh x86_64
```
Sau khi build (hoặc tải file từ GitHub Actions Release), chạy thẳng:
```bash
./ftu-qc-demo-macos-universal2 --test
./ftu-qc-demo-macos-universal2
```

### C. Bản Server (PostgreSQL 17 + FastAPI + Docker Compose)
```bash
cd server-postgres
cp .env.example .env
docker compose up -d --build

# Kiểm tra trạng thái & chạy 32 ca Auto-Test trong schema sandbox
docker compose ps
docker compose exec web python /tests/run_checks.py
```
- **Web Demo:** `http://localhost:8313`
- **Swagger OpenAPI:** `http://localhost:8313/docs`
- **Reverse Proxy HTTPS (Nginx):** giữ `127.0.0.1:5432:5432` (không mở cổng 5432 ra Internet) và trỏ `proxy_pass http://127.0.0.1:8313`.

### D. Kiểm thử toàn diện trong `.venv` & Sinh dữ liệu tải lớn
```bash
# Thiết lập .venv (nếu chưa có)
python3 -m venv .venv
.venv/bin/pip install --upgrade pip pytest httpx "psycopg[binary]>=3.2.0" fastapi "uvicorn[standard]" pyyaml

# Chạy toàn bộ pytest suite (Local SQLite + Parity + Live Docker PostgreSQL)
.venv/bin/pytest -v tests/test_dual_engine.py

# Sinh dữ liệu lớn & benchmark EXPLAIN trên SQLite
.venv/bin/python testing/generate_test_data.py --target sqlite --scale large --verify --benchmark

# Sinh dữ liệu lớn & benchmark EXPLAIN (ANALYZE, BUFFERS) trên PostgreSQL đang chạy
.venv/bin/python testing/generate_test_data.py \
  --target postgres \
  --dsn "postgresql://ftu_qc:ftu_qc_secret_change_me@127.0.0.1:5432/ftu_qc" \
  --scale large --verify --benchmark

# Đưa PostgreSQL demo về bộ dữ liệu 9 hồ sơ gọn sau khi test tải lớn
curl -fsS -X POST http://127.0.0.1:8313/api/reset
```

---

## 5. Kết quả Kiểm thử & Benchmark thực tế đã đo

| Bộ kiểm thử | Lệnh chạy | Kết quả thực tế |
| :--- | :--- | :--- |
| Local SQLite CLI (`--test`) | `python3 local-sqlite/ftu_qc_mac_x86.py --test` | **`32/32 PASS`** (`10,37 ms`) |
| PostgreSQL 17.12 Docker Sandbox | `docker compose exec -T web python /tests/run_checks.py` | **`32/32 PASS`** (`201,34 ms`) |
| Pytest Dual-Engine Suite | `.venv/bin/pytest -v tests/test_dual_engine.py` | **`9/9 PASSED`** (`1,60 s`) |
| Bulk Data SQLite (`small` / `medium` / `large`) | `generate_test_data.py --target sqlite --verify --benchmark` | **`34/34 PASS`** ở cả 3 mức (`1.167` / `3.065` / `8.331` dòng) |
| Bulk Data PostgreSQL 17.12 (`large` = 8.331 dòng) | `generate_test_data.py --target postgres --scale large --verify --benchmark` | Nạp `301,3 ms` · **`4/4` Negative PASS** · `Bitmap Index Scan ix_fact_req_status_type` **`0,062 ms`** |

---

## 6. Kiến trúc Bảo mật & Chất lượng Phần mềm (ISO/IEC 27001:2022 & ISO/IEC 25010:2023)

Phiên bản Web (cả Bản Server FastAPI/PostgreSQL lẫn Bản Local SQLite) được tăng cường các lớp kiểm soát theo **ISO/IEC 27001:2022** và mô hình chất lượng **ISO/IEC 25010:2023** *(chỉ ghi chú trong mã nguồn và `README.md`, giữ nguyên giao diện Web gọn sạch)*:

| Nhóm kiểm soát (ISO/IEC) | Biện pháp triển khai thực tế trong mã nguồn & Docker |
| :--- | :--- |
| **Truyền tải & Tiêu đề HTTP** (`A.8.20`, `A.8.26`) | Bắt buộc trên mọi phản hồi: `Content-Security-Policy` (`frame-ancestors 'none'`, `object-src 'none'`), `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `Permissions-Policy`, `Cross-Origin-Opener-Policy: same-origin`, `Cross-Origin-Resource-Policy: same-origin`, `Cache-Control: no-store` cho `/api/*`, `Strict-Transport-Security` (khi bật `ENABLE_HSTS=true` hoặc từ trusted proxy `https`), và ẩn banner server (`--no-server-header` / `more_clear_headers` / `Server: FTU-QC`). |
| **Xác thực, Secret & Chống CSRF** (`A.8.2`, `A.8.3`, `A.8.5`) | Tự sinh secret bằng [`server-postgres/scripts/init_secrets.sh`](server-postgres/scripts/init_secrets.sh) (`chmod 600`); fail-closed khi `ENV_MODE=production` còn mật khẩu mẫu; hỗ trợ `AUTO_GEN_ADMIN_KEY=true`, xác thực `X-API-Key` hằng thời gian (`hmac.compare_digest`), kiểm tra `Origin`/`Referer` trên mọi request `POST` (`403`), `TrustedHostMiddleware`, và tắt Swagger (`ENABLE_DOCS=false`). |
| **Kiểm tra đầu vào & Chống SQLi** (`A.8.26`, `A.8.28`) | Toàn bộ truy vấn dùng **parameterized query** (`%s` / `?`) và `psycopg.sql.Identifier` cho schema sandbox; Pydantic v2 `extra="forbid"`, chỉ cho phép method `GET|HEAD|POST|OPTIONS` (`405`), bắt buộc `Content-Type: application/json` khi `POST` có body (`415`), regex strict (`LOOKUP_CODE_RE`, `QUERY_CODE_RE`, `YYYY-MM-DD`, điểm `0..10`, cấm null byte). |
| **Chống lạm dụng, Bẫy Probe & Trusted Proxy** (`A.8.6`, `ISO/IEC 25010`) | Chỉ tin `X-Real-IP`/`X-Forwarded-*` từ `TRUSTED_PROXY_CIDRS` và `FORWARDED_ALLOW_IPS` (không dùng `*`); bộ giới hạn tần suất theo IP (`RATE_LIMIT_PER_MIN`, `429`), giới hạn body `64 KB` (`413`), bẫy probe `/.env`, `/.git`, `/wp-admin`, `*.sql` (`404` + log `path_probe` cho CrowdSec), và timeout DB (`connect_timeout=5`, `statement_timeout=10000`, SQLite `WAL`). |
| **Nhật ký kiểm toán & Che lỗi** (`A.8.15`, `A.8.24`) | Log truy cập & sự kiện bảo mật dạng **JSON có cấu trúc** gắn `X-Request-ID` và IP thật (không ghi log `X-API-Key` hay `DATABASE_URL`); ngoại lệ chưa bắt trả về HTTP `500` chuẩn hóa kèm `request_id`. |
| **Container & Edge Hardening** (`A.8.9`) | `web` chạy non-root `appuser` (`uid 10001`), `read_only: true` + `tmpfs /tmp` (`noexec,nosuid`), `cap_drop: ALL`, `no-new-privileges:true`, `cpus`/`pids_limit`/`mem_limit`, mặc định chỉ bind `127.0.0.1:8313` (hoặc 0 cổng mở với `docker-compose.npmplus.yml`), PostgreSQL bật `scram-sha-256`. |

### Tự động sinh Secrets & Triển khai sau NPMplus + CrowdSec + Firewall Bouncer
```bash
cd server-postgres

# 1. Tự động sinh mật khẩu DB, ADMIN_API_KEY và APP_SECRET_KEY (file .env quyền 600)
./scripts/init_secrets.sh --mode prod --domain qc.ftu.edu.vn

# 2a. Triển khai zero-port trực tiếp trên Docker network `npmplus` (NPMplus trỏ tới http://ftu-qc-web:8313)
docker compose -f docker-compose.yml -f docker-compose.npmplus.yml up -d --build

# 2b. Hoặc triển khai qua loopback 127.0.0.1:8313 (nếu NPMplus chạy host mode / trỏ 127.0.0.1:8313)
docker compose up -d --build
```
- **NPMplus → Proxy Host → Advanced → Custom Nginx Configuration:** dán nội dung [`server-postgres/deploy/npmplus/proxy-host-custom.conf`](server-postgres/deploy/npmplus/proxy-host-custom.conf) (dùng `$forward_scheme://$server:$port`, `more_clear_headers`, `client_max_body_size 64k;`, chặn method lạ `405`, bẫy probe cho CrowdSec/Firewall Bouncer, và block khóa `/api/(reset|migrate|tests)` theo IP nội bộ).
- **NPMplus Global `http_top.conf` (tùy chọn):** chép [`server-postgres/deploy/npmplus/http_top.conf.snippet`](server-postgres/deploy/npmplus/http_top.conf.snippet) vào `/opt/npmplus/custom_nginx/http_top.conf` để bật `limit_req_zone` và `limit_conn_zone` ở tầng Nginx trước khi traffic chạm container.

---

## 7. GitHub Actions CI/CD (Chuẩn 2026)

Repo tích hợp sẵn 2 workflow trong `.github/workflows/`:

1. **[`.github/workflows/ci.yml`](.github/workflows/ci.yml)** — Chạy tự động mỗi khi `push` / `pull_request`:
   - `test-local-sqlite`: dùng `actions/checkout@v7` + `actions/setup-python@v7`, chạy `--test` (32/32), `generate_test_data.py` (`medium`), và `pytest`.
   - `test-postgres-docker`: dựng `server-postgres/docker-compose.yml`, chạy `/tests/run_checks.py` (32/32), chạy `generate_test_data.py --target postgres --verify --benchmark`, và chạy trọn bộ `pytest`.

2. **[`.github/workflows/build-macos-universal.yml`](.github/workflows/build-macos-universal.yml)** — Build **1 file nhị phân macOS `universal2` (`x86_64` + `arm64`)**:
   - **Job `build-universal2` (trên `macos-15` Apple Silicon):** Cài đặt bộ cài chính thức `python-3.12.10-macos11.pkg` từ `python.org` (universal2 framework), kiểm tra `lipo -archs` có đủ `x86_64 arm64`, đóng gói bằng `pyinstaller --onefile --target-arch universal2`, kiểm tra `arch -arm64 ./dist/ftu-qc-demo --test`, và upload artifact qua `actions/upload-artifact@v7`.
   - **Job `verify-intel-x86_64` (trên `macos-15-intel`):** Tải chính artifact đó qua `actions/download-artifact@v8`, kiểm tra `uname -m == x86_64`, xác minh SHA-256 và chạy `./ftu-qc-demo-macos-universal2 --test` trực tiếp trên phần cứng Intel macOS.
   - **Job `release` (khi đẩy tag `v*`):** Tự động tạo GitHub Release bằng `softprops/action-gh-release@v3` đính kèm `ftu-qc-demo-macos-universal2`, `.sha256` và `ftu-qc-postgres-server.zip`.

**Cách kích hoạt build & phát hành bản macOS Universal2 trên GitHub:**
```bash
git init && git add . && git commit -m "Initial FTU QC&Compliance TINE313 Dual-Engine"
git branch -M main
git remote add origin <URL_REPO_GITHUB>
git push -u origin main

# Đẩy tag để tự động build universal2 + kiểm thử cả ARM64 & x86_64 + tạo GitHub Release:
git tag v1.0.0 && git push origin v1.0.0
```

---

## 8. Cấu trúc thư mục & Xử lý sự cố thường gặp

```text
ftu-project/
├── .github/workflows/
│   ├── ci.yml                              # CI tự động test SQLite + PostgreSQL Docker
│   └── build-macos-universal.yml           # Build 1 binary macOS universal2 (x86_64 + arm64)
├── local-sqlite/
│   ├── ftu_qc_mac_x86.py                   # Bản Local 1-File (Python stdlib + SQLite 3)
│   └── build_mac_x86.sh                    # Build script macOS universal2 / x86_64 / arm64
├── server-postgres/                        # Bản Server Docker (PostgreSQL 17 + FastAPI)
├── ftu-qc-postgres-server.zip              # Gói nén 15 tệp sạch của server-postgres/
├── testing/
│   └── generate_test_data.py               # Bộ sinh dữ liệu small/medium/large & Benchmark
├── tests/
│   └── test_dual_engine.py                 # Bộ Pytest tự động kiểm chứng cả 2 engine
└── docs/
    ├── BAO_CAO_TINE313_QLCL_VA_TUAN_THU.md # Báo cáo kỹ thuật hoàn chỉnh (hạn 31/12)
    ├── KICH_BAN_THUYET_TRINH_5_PHUT.md     # Kịch bản slide & Live Demo 90 giây
    ├── erd_logic_3nf.mmd                   # Mã Mermaid ERD trích từ SQLite metadata
    └── sqlite_ddl/                         # Bộ tệp SQLite .sql tách rời
```

- **Lỗi `permission denied` với `/var/run/docker.sock` trên Ubuntu dù đã thuộc nhóm `docker`:** Phiên shell hiện tại chưa nạp nhóm mới — chạy `newgrp docker` (hoặc đăng xuất/đăng nhập lại) hoặc chạy tạm qua `sg docker -c "docker compose ..."`.
- **macOS Gatekeeper chặn chạy binary tải từ GitHub Release:** Gỡ quarantine bằng `xattr -d com.apple.quarantine ./ftu-qc-demo-macos-universal2 && chmod +x ./ftu-qc-demo-macos-universal2`.

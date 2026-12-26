# Hướng dẫn Cài đặt & Vận hành Bản Server (PostgreSQL + Docker + NPMplus + CrowdSec)

Tài liệu hướng dẫn từng bước triển khai **Bản Server** của hệ thống **Phòng Quản lý chất lượng và Tuân thủ — FTU (TINE313)** lên VPS Ubuntu/Debian có **NPMplus**, **CrowdSec** và **Firewall Bouncer**.

---

## 1. Yêu cầu hệ thống & Kiến trúc triển khai

- **Hệ điều hành:** Ubuntu 22.04 / 24.04 / 26.04 LTS hoặc Debian 12+ (kiến trúc `x86_64` hoặc `arm64`).
- **Phần mềm trên host:** Docker Engine (`>= 24`) + Docker Compose plugin (`docker compose version`), `openssl`, `curl`.
- **Reverse Proxy & Bảo mật biên:** Đã cài đặt **NPMplus** (ZoeyVid) + **CrowdSec** + **CrowdSec Firewall Bouncer** (nftables/iptables).

```text
Internet (HTTPS :443)
   │
   ▼
Firewall Bouncer (chặn IP từ CrowdSec ở tầng kernel)
   │
   ▼
NPMplus + CrowdSec HTTP Bouncer (Custom Nginx Configuration + http_top.conf)
   │  Forward nội bộ: http://ftu-qc-web:8313 (hoặc http://127.0.0.1:8313)
   ▼
Container `web` (FastAPI + Uvicorn · non-root uid 10001 · read_only · cap_drop ALL)
   ├──▶ Container `db` (PostgreSQL 17 Alpine · scram-sha-256 · read_only + tmpfs · bind 127.0.0.1:5432)
   └──▶ Container `redis` (Redis 7 Alpine · 0 host port · read_only + tmpfs · rate limit Lua + O(1) cache)
```

---

## 2. Chuẩn bị mã nguồn trên Server

### Cách 1: Clone từ GitHub
```bash
git clone https://github.com/cauvang32/ftu-project.git
cd ftu-project/server-postgres
```

### Cách 2: Giải nén gói bàn giao `ftu-qc-postgres-server.zip`
```bash
unzip ftu-qc-postgres-server.zip
cd ftu-qc-postgres-server
```

*(Nếu gặp lỗi `permission denied` với `/var/run/docker.sock` khi user vừa mới thêm vào nhóm `docker`, chạy `newgrp docker` hoặc đăng xuất/đăng nhập lại.)*

---

## 3. Tự động sinh Secrets (`init_secrets.sh`)

Không dùng mật khẩu mặc định trên VPS công khai. Chạy script tự sinh toàn bộ secrets ngẫu nhiên với quyền tệp `chmod 600`:

```bash
chmod +x scripts/init_secrets.sh
./scripts/init_secrets.sh --mode prod --domain qc.ftu.edu.vn
```

### Các tùy chọn thường dùng của `init_secrets.sh`
- `--mode prod`: đặt `ENV_MODE=production` (bắt buộc mật khẩu DB và Redis khác giá trị mẫu), `ENABLE_DOCS=false` (tắt Swagger `/docs`), `ENABLE_HSTS=true`, `RATE_LIMIT_PER_MIN=120`, sinh tự động `POSTGRES_PASSWORD`, `REDIS_PASSWORD`, `ADMIN_API_KEY` và `APP_SECRET_KEY`.
- `--mode demo`: mở sẵn Swagger `/docs`, không bắt buộc `X-API-Key` trên `/api/reset|migrate|tests` để dễ bấm thử khi thuyết trình.
- `--strict-writes`: bật `REQUIRE_API_KEY_FOR_WRITES=true` (mọi thao tác `POST` ghi dữ liệu đều đòi header `X-API-Key`).
- `--show-admin-key`: in `ADMIN_API_KEY` ra màn hình khi vừa sinh (hoặc đọc lại trực tiếp từ `.env`).
- `--force`: ghi đè tệp `.env` cũ.

---

## 4. Khởi chạy Docker Compose

### Phương án A — Chạy 0 cổng host sau NPMplus (Khuyến nghị cao nhất)
1. Kiểm tra tên Docker network mà NPMplus đang dùng (mặc định thường là `npmplus`):
   ```bash
   docker network ls
   ```
   *(Nếu network tên khác, sửa biến `NPMPLUS_NETWORK=...` trong `.env`.)*
2. Khởi chạy kèm file override [docker-compose.npmplus.yml](../server-postgres/docker-compose.npmplus.yml):
   ```bash
   docker compose -f docker-compose.yml -f docker-compose.npmplus.yml up -d --build
   ```
   Container `web` mang tên `ftu-qc-web`, **không mở bất kỳ cổng nào ra host**, chỉ kết nối với NPMplus qua Docker network nội bộ.

### Phương án B — Chạy bind Loopback (`127.0.0.1:8313`)
Nếu NPMplus chạy chế độ `network_mode: host` hoặc proxy qua `127.0.0.1`:
```bash
docker compose up -d --build
```
Web app chỉ lắng nghe trên `127.0.0.1:8313` (không mở `0.0.0.0`), PostgreSQL chỉ lắng nghe trên `127.0.0.1:5432`.

### Kiểm tra trạng thái container
```bash
docker compose ps
```
Cả `db`, `redis` và `web` phải hiển thị **`Up (healthy)`** (`redis` chạy hoàn toàn nội bộ Docker, không mở cổng ra host).

### Cấu hình Redis Cache & Distributed Rate Limit (chỉ có ở Bản Server)
- Container `redis` dùng `redis:7-alpine`, bật `read_only: true`, `user: "999:999"`, `cap_drop: ALL`, vô hiệu hóa các lệnh nguy hiểm (`FLUSHALL`, `FLUSHDB`, `CONFIG`, `DEBUG`, `SHUTDOWN`, `MODULE`) và giới hạn RAM `allkeys-lru` (`128mb`).
- Backend FastAPI dùng Redis cho 2 nhiệm vụ:
  1. **Distributed Sliding-Window Rate Limiter** (Lua atomic trên `ftu_qc:rl:*`), tự fallback về bộ đếm bộ nhớ có trần `10.000` key nếu Redis tạm gián đoạn.
  2. **O(1) Versioned Response Cache** (`ftu_qc:cache_ver`) với `REDIS_CACHE_TTL_SEC=30` cho `GET /api/overview`, `/api/erd`, `/api/queries`, `/api/queries/{code}` (trả header `X-Cache: HIT|MISS`) và tự tăng version vô hiệu hóa cache ngay khi có thao tác ghi/migrate/reset.

---

## 5. Cấu hình NPMplus + CrowdSec

### Bước 5.1 — Tạo Proxy Host trên giao diện NPMplus
- **Domain Names:** `qc.ftu.edu.vn`
- **Scheme:** `http`
- **Forward Hostname / IP:** `ftu-qc-web` *(Phương án A)* hoặc `127.0.0.1` *(Phương án B)*
- **Forward Port:** `8313`
- **Block Common Exploits:** Bật (`ON`)
- **Tab SSL:** Chọn Let's Encrypt, bật **Force SSL**, **HTTP/2 Support**, và **HSTS Enabled**.

### Bước 5.2 — Dán Custom Nginx Configuration
Mở **Proxy Host → Edit → Advanced → Custom Nginx Configuration**, dán toàn bộ nội dung tệp [`deploy/npmplus/proxy-host-custom.conf`](../server-postgres/deploy/npmplus/proxy-host-custom.conf).

Cấu hình này thực hiện ngay tại tầng Nginx/OpenResty:
- Trỏ `proxy_pass http://127.0.0.1:8313;` (hoặc `http://ftu-qc-web:8313;` nếu dùng bridge mode `docker-compose.npmplus.yml`) vì **NPMplus (ZoeyVid)** dùng `upstream` riêng và không định nghĩa biến `$forward_scheme`/`$server`/`$port` của NPM gốc.
- Ép giới hạn body `client_max_body_size 64k;` và timeout ngắn chống slowloris.
- Xóa header lộ phiên bản (`more_clear_headers 'Server' 'X-Powered-By';`).
- Chặn HTTP method lạ (`405`).
- Bẫy các path dò quét (`/.git`, `/.env`, `/wp-admin`, `/phpinfo`, `*.sql`, `*.bak`...) trả `404` kèm `access_log on;` để **CrowdSec** đọc log và kích hoạt **Firewall Bouncer**.
- Bảo toàn IP thật của người dùng (`X-Real-IP`, `X-Forwarded-For`, `X-Forwarded-Proto`, `X-Forwarded-Host`) để FastAPI ghi đúng IP vào log JSON.
- *(Tùy chọn)* Bỏ comment các block `location ~* ^/api/(reset|migrate|tests)$` và `location ~* ^/(docs|redoc|openapi\.json)$` trong file để chỉ cho phép IP VPN/LAN nội bộ truy cập.

### Bước 5.3 — Bật Rate Limit ở tầng Nginx (`http_top.conf`, tùy chọn)
Trên host cài NPMplus, thêm nội dung [`deploy/npmplus/http_top.conf.snippet`](../server-postgres/deploy/npmplus/http_top.conf.snippet) vào `/opt/npmplus/custom_nginx/http_top.conf`, bỏ comment `limit_req` / `limit_conn` trong Custom Nginx Configuration của Proxy Host, rồi khởi động lại NPMplus:
```bash
docker compose restart npmplus
```
*(Nếu NPMplus đặt sau Cloudflare, bỏ comment danh sách `set_real_ip_from` + `real_ip_header CF-Connecting-IP;` trong `http_top.conf` để CrowdSec thấy IP thật của client thay vì IP Cloudflare.)*

---

## 6. Kiểm thử, Sao lưu & Vận hành hằng ngày

### 6.1. Chạy bộ kiểm thử tự động (32 ca trong schema sandbox)
```bash
docker compose exec web python /tests/run_checks.py
```
*(Nếu đã bật `ADMIN_API_KEY` trong `.env`, container `web` tự đọc biến này và `run_checks.py` tự gửi kèm header `X-API-Key`.)*

### 6.2. Xem log bảo mật JSON có cấu trúc
```bash
docker compose logs -f web
```
Mỗi request xuất ra một dòng JSON gồm `ts`, `level`, `event` (`http_access`, `auth_failed`, `origin_mismatch`, `rate_limit_exceeded`, `path_probe`), `request_id`, `client_ip`, `method`, `path`, `status_code`, `elapsed_ms`.

### 6.3. Sao lưu & Khôi phục PostgreSQL
```bash
# Sao lưu ra file nén có gắn ngày
docker compose exec -T db pg_dump -U ftu_qc -d ftu_qc | gzip > backup_ftu_qc_$(date +%F).sql.gz

# Khôi phục từ file sao lưu
gunzip -c backup_ftu_qc_2026-12-26.sql.gz | docker compose exec -T db psql -U ftu_qc -d ftu_qc
```

### 6.4. Reset dữ liệu Demo về trạng thái sạch ban đầu
- Nếu ở chế độ `demo`: bấm nút **Reset Demo DB** trên giao diện hoặc `curl -fsS -X POST http://127.0.0.1:8313/api/reset`.
- Nếu ở chế độ `prod` có `ADMIN_API_KEY`:
  ```bash
  curl -fsS -X POST -H "X-API-Key: <ADMIN_API_KEY>" http://127.0.0.1:8313/api/reset
  ```

### 6.5. Xoay vòng Secrets (Secret Rotation)
```bash
./scripts/init_secrets.sh --mode prod --domain qc.ftu.edu.vn --force
docker compose exec -T db psql -U ftu_qc -d ftu_qc -c "ALTER USER ftu_qc WITH PASSWORD '<POSTGRES_PASSWORD_MOI>';"
docker compose -f docker-compose.yml -f docker-compose.npmplus.yml up -d --force-recreate web
```

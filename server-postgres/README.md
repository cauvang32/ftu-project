# FTU · Phòng Quản lý chất lượng và Tuân thủ (TINE313) — Bản Server PostgreSQL

## 1. Tự động sinh Secrets & Khởi chạy an toàn
### A. Chế độ Production sau NPMplus + CrowdSec + Firewall Bouncer (Khuyến nghị)
```bash
# 1. Tự động sinh POSTGRES_PASSWORD, REDIS_PASSWORD, ADMIN_PASSWORD, APP_SECRET_KEY (chmod 600)
./scripts/init_secrets.sh --mode prod --domain qc.ftu.edu.vn

# 2. Xem tài khoản đăng nhập Web UI vừa sinh
grep -E '^ADMIN_' .env

# 2. Chạy kèm override không mở cổng ra host (NPMplus trỏ trực tiếp tới ftu-qc-web:8313)
docker compose -f docker-compose.yml -f docker-compose.npmplus.yml up -d --build
```
- **Hoặc chạy bind localhost (`127.0.0.1:8313`):**
  ```bash
  ./scripts/init_secrets.sh --mode prod --domain qc.ftu.edu.vn
  docker compose up -d --build
  ```

### B. Chế độ Demo nhanh (vào thẳng giao diện, mở sẵn Swagger `/docs`)
```bash
cp .env.example .env
docker compose up -d --build
```
- **Giao diện Web Demo (4 tab offline):** `http://127.0.0.1:8313`
- **Tài liệu OpenAPI (Swagger):** `http://127.0.0.1:8313/docs`
- **PostgreSQL (chỉ bind `127.0.0.1`):** cổng `5432` (tự nạp `01_core.sql` → `05_seed.sql` khi khởi tạo volume mới)
- **Redis 7 Cache & Rate Limiter (chỉ nội bộ Docker, 0 host port):** tự động cache phản hồi đọc (`X-Cache: HIT|MISS`, O(1) invalidation khi ghi) và rate limit sliding-window bằng Lua script (`REDIS_CACHE_TTL_SEC=30`).

## 2. Cấu hình NPMplus (Custom Nginx Configuration) & CrowdSec
1. Trong **NPMplus → Proxy Hosts → Edit → Advanced → Custom Nginx Configuration**, dán toàn bộ nội dung file [`deploy/npmplus/proxy-host-custom.conf`](deploy/npmplus/proxy-host-custom.conf).
   - Bật **Block Common Exploits** và **Force SSL / HTTP/2** ở tab SSL.
   - Đích Forward Hostname / IP: `ftu-qc-web` (nếu dùng `docker-compose.npmplus.yml`) hoặc `127.0.0.1`, port `8313`, scheme `http`.
2. *(Tùy chọn)* Để bật rate-limit + connection-limit ngay tại tầng Nginx/OpenResty: chép nội dung [`deploy/npmplus/http_top.conf.snippet`](deploy/npmplus/http_top.conf.snippet) vào `/opt/npmplus/custom_nginx/http_top.conf`, bỏ comment `limit_req` / `limit_conn` trong Custom Nginx Configuration và khởi động lại NPMplus (`docker compose restart npmplus`).
3. Các probe `/.env`, `/.git`, `/wp-admin`, `*.sql`... trả về `404` kèm `access_log on;` để **CrowdSec** đọc log NPMplus và kích hoạt **Firewall Bouncer** chặn IP tấn công ở tầng kernel.

## 3. Chạy bộ kiểm thử tự động (32 Test Cases trong schema sandbox)
```bash
docker compose exec web python /tests/run_checks.py
```
*(Nếu đã bật `AUTH_REQUIRED=true` trong `.env`, `run_checks.py` tự động đăng nhập qua `/api/auth/login` bằng `ADMIN_USERNAME`/`ADMIN_PASSWORD`.)*

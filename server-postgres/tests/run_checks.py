#!/usr/bin/env python3
"""
CLI Auto-Test Runner cho Bản Server PostgreSQL (TINE313).
Tự động đăng nhập qua /api/auth/login nếu AUTH_REQUIRED=true.
Chạy bên trong container `web`:
    docker compose exec web python /tests/run_checks.py
"""

import argparse
import http.cookiejar
import json
import os
import sys
import urllib.parse
import urllib.request


def _json_req(opener, url: str, method: str = "GET", payload: dict | None = None) -> dict:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"} if payload is not None else {}
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    with opener.open(req, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main():
    parser = argparse.ArgumentParser(description="Chạy bộ kiểm thử 32 ca cho bản PostgreSQL Server")
    parser.add_argument("--url", default=os.environ.get("API_URL", "http://127.0.0.1:8313/api/tests"))
    args = parser.parse_args()

    parsed = urllib.parse.urlparse(args.url)
    base = f"{parsed.scheme}://{parsed.netloc}"
    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj))

    try:
        me = _json_req(opener, f"{base}/api/auth/me")
        if me.get("auth_required") and not me.get("authenticated"):
            username = os.environ.get("ADMIN_USERNAME", "admin").strip()
            password = os.environ.get("ADMIN_PASSWORD", "").strip()
            _json_req(opener, f"{base}/api/auth/login", method="POST", payload={"username": username, "password": password})
        data = _json_req(opener, args.url, method="POST", payload={})
    except Exception as exc:
        print(f"Lỗi khi gọi {args.url}: {exc}", file=sys.stderr)
        sys.exit(2)

    for c in data["cases"]:
        mark = "PASS" if c["ok"] else "FAIL"
        print(f"[{mark}] ({c['group']}) {c['name']} -> {c['detail']}")

    print(f"\nTỔNG KẾT: {data['passed']}/{data['total']} PASS ({data['elapsed_ms']} ms)")
    sys.exit(0 if data["passed"] == data["total"] else 1)


if __name__ == "__main__":
    main()

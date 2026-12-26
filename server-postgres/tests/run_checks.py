#!/usr/bin/env python3
"""
CLI Auto-Test Runner cho Bản Server PostgreSQL (TINE313).
Chạy bên trong container `web`:
    docker compose exec web python /tests/run_checks.py
"""

import argparse
import json
import os
import sys
import urllib.request


def main():
    parser = argparse.ArgumentParser(description="Chạy bộ kiểm thử 32 ca cho bản PostgreSQL Server")
    parser.add_argument("--url", default=os.environ.get("API_URL", "http://127.0.0.1:8313/api/tests"))
    args = parser.parse_args()

    req = urllib.request.Request(args.url, data=b"{}", method="POST", headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read().decode("utf-8"))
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

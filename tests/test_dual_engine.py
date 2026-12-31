import importlib.util
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parent.parent
LOCAL_SCRIPT = ROOT / "local-sqlite" / "ftu_qc_mac_x86.py"
BULK_SCRIPT = ROOT / "testing" / "generate_test_data.py"
PG_DIR = ROOT / "server-postgres"
ZIP_PATH = ROOT / "ftu-qc-postgres-server.zip"


def _free_port() -> int:
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _docker_server_ready() -> bool:
    if os.environ.get("SKIP_DOCKER_TESTS") == "1":
        return False
    try:
        r = httpx.get("http://127.0.0.1:8313/api/health", timeout=2.0)
        return r.status_code == 200 and r.json().get("engine") == "postgres"
    except Exception:
        return False


def _run_e2e_workflow(base_url: str, expected_engine: str):
    with httpx.Client(base_url=base_url, timeout=10.0) as client:
        r = client.post("/api/reset")
        assert r.status_code == 200

        h = client.get("/api/health")
        assert h.status_code == 200
        h_json = h.json()
        assert h_json["engine"] == expected_engine
        assert h_json["migrated"] is False

        ov = client.get("/api/overview").json()
        assert ov["table_count"] == 22
        assert ov["request_count"] == 9
        assert ov["overdue_count"] == 3
        assert ov["evidence_count"] == 4

        # T-07: Policies & holiday calendar endpoint
        pol_res = client.get("/api/policies")
        assert pol_res.status_code == 200
        pol_json = pol_res.json()
        assert len(pol_json["policies"]) >= 4
        gp = next(p for p in pol_json["policies"] if p["policy_code"] == "grade_appeal")
        assert gp["duration_days"] == 5 and gp["counting_mode"] == "working_days"
        assert gp["exclude_weekends"] is True and gp["exclude_public_holidays"] is True
        assert any(h["holiday_date"] == "2027-01-01" for h in pol_json["holidays"])

        erd = client.get("/api/erd").json()
        assert "erDiagram" in erd["mermaid"]
        assert "fact_request" in erd["mermaid"]
        assert "core_holiday" in erd["mermaid"]
        assert "core_deadline_policy" in erd["mermaid"]

        lk = client.get("/api/lookup", params={"code": "2311110001"})
        assert lk.status_code == 200
        lk_json = lk.json()
        assert lk_json["person"]["full_name"] == "Nguyễn Minh Anh"
        assert lk_json["deadline_policy"]["policy_code"] == "grade_appeal"
        assert len(lk_json["scores"]) == 3
        by_sid = {s["score_id"]: s for s in lk_json["scores"]}
        # T-01: Weekend-only window (2026-12-23 -> 2026-12-30)
        assert by_sid[1]["deadline_date"] == "2026-12-30"
        assert [x["date"] for x in by_sid[1]["skipped_dates"]] == ["2026-12-26", "2026-12-27"]
        assert by_sid[1]["is_expired"] is False
        # T-02: Holiday crossing (2026-12-29 -> 2027-01-06)
        assert by_sid[8]["deadline_date"] == "2027-01-06"
        assert [x["date"] for x in by_sid[8]["skipped_dates"]] == ["2027-01-01", "2027-01-02", "2027-01-03"]
        assert by_sid[8]["is_before_publish"] is True

        # as_of query param verification (2027-01-06 eligible vs 2027-01-07 expired)
        lk_jan6 = client.get("/api/lookup", params={"code": "2311110001", "as_of": "2027-01-06"}).json()
        assert {s["score_id"]: s for s in lk_jan6["scores"]}[8]["eligible"] is True
        lk_jan7 = client.get("/api/lookup", params={"code": "2311110001", "as_of": "2027-01-07"}).json()
        assert {s["score_id"]: s for s in lk_jan7["scores"]}[8]["is_expired"] is True

        # Expired score (2026-12-01 vs 2026-12-26) -> blocked by 5 working-days trigger with rich metadata
        expired = client.post("/api/appeals", json={"score_id": 2, "submitted_date": "2026-12-26"})
        assert expired.status_code == 400
        exp_json = expired.json()
        assert "5 ngay lam viec" in exp_json["error"]
        assert exp_json["detail"] == exp_json["error"]
        assert exp_json["published_at"] == "2026-12-01"
        assert exp_json["deadline_date"] == "2026-12-08"
        assert exp_json["submitted_date"] == "2026-12-26"
        assert exp_json["policy_summary"]
        assert isinstance(exp_json["skipped_dates"], list)

        # Holiday-extended score (2026-12-29): submit on 2027-01-07 blocked, submit on 2027-01-06 succeeds
        hol_late = client.post("/api/appeals", json={"score_id": 8, "submitted_date": "2027-01-07"})
        assert hol_late.status_code == 400
        assert hol_late.json()["deadline_date"] == "2027-01-06"
        hol_ok = client.post("/api/appeals", json={"score_id": 8, "submitted_date": "2027-01-06"})
        assert hol_ok.status_code == 200
        assert hol_ok.json()["deadline_date"] == "2027-01-06"

        # Valid score (2026-12-23 vs 2026-12-26) -> succeeds
        valid = client.post("/api/appeals", json={"score_id": 1, "submitted_date": "2026-12-26"})
        assert valid.status_code == 200
        # PostgreSQL IDENTITY sequences do not roll back after failed earlier inserts (11 vs SQLite 10)
        assert valid.json()["request_id"] >= 10
        assert valid.json()["appeal_id"] >= 4

        # Forward request #3
        fwd = client.post("/api/requests/3/forward", json={})
        assert fwd.status_code == 200

        # Attempt closing request #3 without approval -> blocked by trigger
        unapproved = client.post("/api/requests/3/complete")
        assert unapproved.status_code == 400
        assert "core_approval" in unapproved.json()["error"]

        # Approve request #3 with regraded_score -> succeeds + writes qc_audit_log
        approved = client.post("/api/requests/3/approve", json={"regraded_score": 8.25})
        assert approved.status_code == 200

        audit = client.get("/api/audit").json()
        assert len(audit["rows"]) >= 3
        assert audit["total"] >= 3
        audit_p = client.get("/api/audit", params={"limit": 1, "offset": 0}).json()
        assert len(audit_p["rows"]) == 1
        assert audit_p["limit"] == 1 and audit_p["offset"] == 0
        assert client.get("/api/audit", params={"limit": 999}).status_code in (400, 422)

        # Pre-migration queries (13 unlocked, Q-06 locked)
        ql = client.get("/api/queries").json()
        assert len(ql["queries"]) == 14
        assert client.get("/api/queries/Q-06").status_code == 400
        for q in ql["queries"]:
            if not q["locked"]:
                qr = client.get(f"/api/queries/{q['code']}")
                assert qr.status_code == 200, (q["code"], qr.text)
                assert qr.json()["row_count"] > 0
                if q["code"] == "OP-01":
                    first_row = qr.json()["rows"][0]
                    assert "deadline_date" in first_row and "counting_rule" in first_row

        # Student portal pre-migration checks
        st_me = client.get("/api/student/me", params={"code": "2311110001"})
        assert st_me.status_code == 200
        st_json = st_me.json()
        assert st_json["person"]["full_name"] == "Nguyễn Minh Anh"
        assert st_json["deadline_policy"]["policy_code"] == "grade_appeal"
        assert len(st_json["scores"]) == 3
        assert len(st_json["diplomas"]) == 1
        # Cross-student score ownership check (score_id=4 belongs to student 2) -> 403
        assert client.post("/api/student/appeals?code=2311110001", json={"score_id": 4, "submitted_date": "2026-12-26"}).status_code == 403
        # Complaints disabled pre-migration -> 400
        assert client.post("/api/student/complaints?code=2311110001", json={"category": "academic", "summary": "Test before mig"}).status_code == 400

        # Apply safe migration Mảng 5 & verify Q-06 unlocks + Student complaint submission
        mig = client.post("/api/migrate")
        assert mig.status_code == 200
        q6 = client.get("/api/queries/Q-06")
        assert q6.status_code == 200
        assert q6.json()["row_count"] == 1
        comp_res = client.post("/api/student/complaints?code=2311110001", json={"category": "academic", "accused_unit_id": 5, "is_anonymous": True, "summary": "Góp ý quy trình phúc khảo"})
        assert comp_res.status_code == 200
        assert client.get("/api/student/me", params={"code": "2311110001"}).json()["complaints"]
        assert client.get("/api/queries/Q-06").json()["row_count"] == 2

        # Sandbox 40-case self-test (32 core + 8 deadline policy T-01..T-06)
        tests_res = client.post("/api/tests")
        assert tests_res.status_code == 200
        assert tests_res.json()["passed"] == 40
        assert tests_res.json()["total"] == 40

        # Reset DB cleanly back to 22 tables & 9 requests
        assert client.post("/api/reset").status_code == 200
        ov_after = client.get("/api/overview").json()
        assert ov_after["table_count"] == 22
        assert ov_after["request_count"] == 9


def _assert_iso_security_controls(base_url: str):
    with httpx.Client(base_url=base_url, timeout=10.0) as client:
        # 1. Security headers on HTML & API + no server version banner leak + no X-Request-ID reflection
        home = client.get("/", headers={"X-Request-ID": "client_supplied_12345"})
        assert home.status_code == 200
        for hdr, expected in [
            ("x-content-type-options", "nosniff"),
            ("x-frame-options", "DENY"),
            ("referrer-policy", "no-referrer"),
            ("cross-origin-opener-policy", "same-origin"),
            ("cross-origin-resource-policy", "same-origin"),
        ]:
            assert home.headers.get(hdr) == expected, (hdr, home.headers)
        assert "permissions-policy" in home.headers
        assert "frame-ancestors 'none'" in home.headers.get("content-security-policy", "")
        rid = home.headers.get("x-request-id", "")
        assert re.fullmatch(r"[0-9a-f]{32}", rid), rid
        assert rid != "client_supplied_12345"
        srv = home.headers.get("server", "").lower()
        assert "uvicorn" not in srv and "python/" not in srv, srv

        api_h = client.get("/api/health")
        assert api_h.status_code == 200
        assert "no-store" in api_h.headers.get("cache-control", "")
        label = str(api_h.json().get("engine_label", ""))
        assert not re.search(r"postgresql|sqlite|docker|redis|\b17\.|\b3\.", label, re.IGNORECASE), label

        # 2. Strict input validation & injection / payload-size resistance
        assert client.get("/api/lookup", params={"code": "' OR 1=1;--"}).status_code in (400, 422)
        assert client.get("/api/lookup", params={"code": "2311110001", "as_of": "not-a-date"}).status_code in (400, 422)
        assert client.get("/api/queries/OP-01;DROP").status_code in (400, 404, 422)
        assert client.post("/api/appeals", json={"score_id": 1, "submitted_date": "not-a-date"}).status_code in (400, 422)
        assert client.post("/api/appeals", json={"score_id": 1, "extra_field": "bad"}).status_code in (400, 422)
        assert client.post("/api/requests/3/approve", json={"regraded_score": 15.0}).status_code in (400, 422)
        assert client.post("/api/requests/3/approve", json={"regraded_score": -1.0}).status_code in (400, 422)
        assert client.post("/api/requests/-5/forward", json={}).status_code in (400, 404, 422)
        oversized = client.post("/api/appeals", json={"score_id": 1, "reason": "A" * 70000})
        assert oversized.status_code == 413


def test_local_sqlite_cli_32_checks():
    res = subprocess.run(
        [sys.executable, str(LOCAL_SCRIPT), "--test"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stdout + "\n" + res.stderr
    assert "40/40 PASS" in res.stdout


def test_local_sqlite_erd_generation(tmp_path):
    db_file = tmp_path / "erd_check.db"
    res = subprocess.run(
        [sys.executable, str(LOCAL_SCRIPT), "--erd", "--db", str(db_file)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    assert res.stdout.startswith("erDiagram")
    assert "fact_request" in res.stdout
    assert "qc_grade_appeal" in res.stdout


def test_local_sqlite_http_e2e(tmp_path):
    port = _free_port()
    db_file = tmp_path / "e2e_sqlite.db"
    proc = subprocess.Popen(
        [sys.executable, str(LOCAL_SCRIPT), "--port", str(port), "--db", str(db_file), "--no-browser"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        base = f"http://127.0.0.1:{port}"
        for _ in range(40):
            try:
                if httpx.get(f"{base}/api/health", timeout=1.0).status_code == 200:
                    break
            except Exception:
                time.sleep(0.1)
        _run_e2e_workflow(base, "sqlite")
        _assert_iso_security_controls(base)
        _assert_edge_hardening(base)
    finally:
        proc.terminate()
        proc.wait(timeout=5)


@pytest.mark.parametrize("scale", ["small", "medium"])
def test_bulk_generator_sqlite_verify_and_indexes(tmp_path, scale):
    db_file = tmp_path / f"bulk_{scale}.db"
    res = subprocess.run(
        [
            sys.executable,
            str(BULK_SCRIPT),
            "--target",
            "sqlite",
            "--db",
            str(db_file),
            "--scale",
            scale,
            "--verify",
            "--benchmark",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stdout + "\n" + res.stderr
    assert "40/40 PASS" in res.stdout
    assert "USING INDEX ix_fact_req_person_term" in res.stdout
    assert "USING COVERING INDEX ix_fact_req_status_type" in res.stdout
    assert "USING INDEX ix_coord_due" in res.stdout
    assert "USING COVERING INDEX ix_ev_crit_criterion" in res.stdout


def test_bulk_generator_export_postgres_sql(tmp_path):
    out_sql = tmp_path / "bulk_pg.sql"
    res = subprocess.run(
        [
            sys.executable,
            str(BULK_SCRIPT),
            "--export-sql",
            str(out_sql),
            "--dialect",
            "postgres",
            "--scale",
            "small",
            "--with-complaints",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    txt = out_sql.read_text(encoding="utf-8")
    assert "INSERT INTO core_unit" in txt
    assert "Phòng Quản lý chất lượng và Tuân thủ" in txt
    assert "INSERT INTO qc_complaint" in txt
    assert "pg_get_serial_sequence" in txt


def test_cross_engine_schema_and_static_parity():
    def extract_tables_cols(sql_text: str):
        tbls = {}
        for m in re.finditer(r"CREATE TABLE(?:\s+IF NOT EXISTS)?\s+(\w+)\s*\((.*?)\n\);", sql_text, re.S):
            cols = []
            for line in m.group(2).splitlines():
                line = line.strip()
                if not line or line.startswith("--") or line.upper().startswith(
                    ("UNIQUE", "PRIMARY KEY", "CHECK", "FOREIGN KEY", "CONSTRAINT")
                ):
                    continue
                cols.append(line.split()[0])
            tbls[m.group(1)] = cols
        return tbls

    pg_sql = "\n".join(
        (PG_DIR / "db" / f).read_text(encoding="utf-8")
        for f in ["01_core.sql", "02_external.sql", "03_qc_schema.sql", "migrations/migration_001_complaints.sql"]
    )
    pg_tbls = extract_tables_cols(pg_sql)

    spec = importlib.util.spec_from_file_location("mac_mod", LOCAL_SCRIPT)
    mac_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mac_mod)
    sq_tbls = extract_tables_cols(
        "\n".join([mac_mod.SQL_CORE, mac_mod.SQL_EXTERNAL, mac_mod.SQL_QC, mac_mod.SQL_MIGRATION_001])
    )

    assert len(pg_tbls) == 23
    assert set(pg_tbls) == set(sq_tbls)
    for t in pg_tbls:
        assert pg_tbls[t] == sq_tbls[t], f"Column mismatch on {t}"

    # 14 queries in 06_queries.sql
    q_txt = (PG_DIR / "db" / "06_queries.sql").read_text(encoding="utf-8")
    codes = [
        m.group(1).strip()
        for m in re.finditer(r"^-- === QUERY:\s*([^|]+)\|\s*([^|]+)\|\s*(\w+)\s*===$", q_txt, re.MULTILINE)
    ]
    assert codes == [
        "OP-01", "OP-02", "OP-03", "OP-04", "OP-05", "OP-06", "OP-07", "OP-08",
        "Q-01", "Q-02", "Q-03", "Q-04", "Q-05", "Q-06",
    ]

    # Offline UI parity
    pg_html = (PG_DIR / "app" / "static" / "index.html").read_text(encoding="utf-8")
    assert pg_html == mac_mod.INDEX_HTML
    assert "http://" not in pg_html and "https://" not in pg_html

    # Consistent department naming
    for p in [
        LOCAL_SCRIPT,
        BULK_SCRIPT,
        PG_DIR / "app" / "server.py",
        PG_DIR / "app" / "static" / "index.html",
        PG_DIR / "db" / "05_seed.sql",
    ]:
        txt = p.read_text(encoding="utf-8")
        assert "Phòng Quản lý chất lượng và Tuân thủ" in txt
        assert "Khảo thí & Đảm bảo chất lượng" not in txt


def test_postgres_zip_cleanliness():
    assert ZIP_PATH.exists()
    with zipfile.ZipFile(ZIP_PATH) as zf:
        names = set(zf.namelist())
    assert not any(n.endswith("/.env") or "__pycache__" in n for n in names), names
    expected = {
        "ftu-qc-postgres-server/.env.example",
        "ftu-qc-postgres-server/README.md",
        "ftu-qc-postgres-server/docker-compose.yml",
        "ftu-qc-postgres-server/docker-compose.npmplus.yml",
        "ftu-qc-postgres-server/app/Dockerfile",
        "ftu-qc-postgres-server/app/requirements.txt",
        "ftu-qc-postgres-server/app/server.py",
        "ftu-qc-postgres-server/app/ftu_qc/__init__.py",
        "ftu-qc-postgres-server/app/ftu_qc/app_factory.py",
        "ftu-qc-postgres-server/app/ftu_qc/cache.py",
        "ftu-qc-postgres-server/app/ftu_qc/config.py",
        "ftu-qc-postgres-server/app/ftu_qc/db.py",
        "ftu-qc-postgres-server/app/ftu_qc/deadlines.py",
        "ftu-qc-postgres-server/app/ftu_qc/schemas.py",
        "ftu-qc-postgres-server/app/ftu_qc/security.py",
        "ftu-qc-postgres-server/app/ftu_qc/routers/__init__.py",
        "ftu-qc-postgres-server/app/ftu_qc/routers/admin.py",
        "ftu-qc-postgres-server/app/ftu_qc/routers/appeals.py",
        "ftu-qc-postgres-server/app/ftu_qc/routers/auth.py",
        "ftu-qc-postgres-server/app/ftu_qc/routers/overview.py",
        "ftu-qc-postgres-server/app/ftu_qc/routers/queries.py",
        "ftu-qc-postgres-server/app/ftu_qc/routers/student.py",
        "ftu-qc-postgres-server/app/static/index.html",
        "ftu-qc-postgres-server/db/01_core.sql",
        "ftu-qc-postgres-server/db/02_external.sql",
        "ftu-qc-postgres-server/db/03_qc_schema.sql",
        "ftu-qc-postgres-server/db/04_triggers_views.sql",
        "ftu-qc-postgres-server/db/05_seed.sql",
        "ftu-qc-postgres-server/db/06_queries.sql",
        "ftu-qc-postgres-server/db/migrations/migration_001_complaints.sql",
        "ftu-qc-postgres-server/deploy/npmplus/proxy-host-custom.conf",
        "ftu-qc-postgres-server/deploy/npmplus/http_top.conf.snippet",
        "ftu-qc-postgres-server/scripts/init_secrets.sh",
        "ftu-qc-postgres-server/tests/run_checks.py",
    }
    assert expected.issubset(names), expected - names


def test_init_secrets_script_and_permissions(tmp_path):
    script = PG_DIR / "scripts" / "init_secrets.sh"
    assert script.exists()
    out_env = tmp_path / "prod.env"
    res = subprocess.run(
        [str(script), "--out", str(out_env), "--mode", "prod", "--domain", "qc.ftu.edu.vn", "--admin-user", "qc_admin"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    assert (out_env.stat().st_mode & 0o777) == 0o600
    env_map = {}
    for line in out_env.read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            env_map[k] = v
    assert env_map["ENV_MODE"] == "production"
    assert env_map["AUTH_REQUIRED"] == "true"
    assert env_map["ADMIN_USERNAME"] == "qc_admin"
    assert len(env_map["ADMIN_PASSWORD"]) >= 20
    assert env_map["ADMIN_PASSWORD"] not in {"ftu_qc_admin_change_me", "ftu_qc_demo"}
    assert env_map["ALLOW_STUDENT_DEMO_LOGIN"] == "false"
    assert env_map["STUDENT_DEMO_PASSWORD"] == ""
    assert "ADMIN_API_KEY" not in env_map
    assert env_map["ENABLE_DOCS"] == "false"
    assert env_map["ENABLE_HSTS"] == "true"
    assert "qc.ftu.edu.vn" in env_map["ALLOWED_HOSTS"]
    assert env_map["CORS_ORIGINS"] == "https://qc.ftu.edu.vn"
    assert len(env_map["POSTGRES_PASSWORD"]) >= 32
    assert env_map["POSTGRES_PASSWORD"] != "ftu_qc_secret_change_me"
    assert len(env_map["REDIS_PASSWORD"]) >= 32
    assert env_map["REDIS_PASSWORD"] != "ftu_qc_redis_secret_change_me"
    assert env_map["REDIS_CACHE_TTL_SEC"] == "30"
    assert len(env_map["APP_SECRET_KEY"]) >= 64
    # Must refuse overwrite without --force
    again = subprocess.run([str(script), "--out", str(out_env)], capture_output=True, text=True, check=False)
    assert again.returncode != 0


def test_npmplus_configs_valid():
    proxy_conf = (PG_DIR / "deploy" / "npmplus" / "proxy-host-custom.conf").read_text(encoding="utf-8")
    top_conf = (PG_DIR / "deploy" / "npmplus" / "http_top.conf.snippet").read_text(encoding="utf-8")
    assert "$forward_scheme" not in proxy_conf
    assert "proxy_pass http://127.0.0.1:8313;" in proxy_conf
    assert "more_clear_headers" in proxy_conf
    assert "client_max_body_size 64k;" in proxy_conf
    assert not re.search(r"^\s*limit_req_zone\b", proxy_conf, re.MULTILINE)
    assert "limit_req_zone" in top_conf
    assert "limit_conn_zone" in top_conf


def test_ui_contains_no_iso_mentions():
    spec = importlib.util.spec_from_file_location("mac_mod", LOCAL_SCRIPT)
    mac_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mac_mod)
    pg_html = (PG_DIR / "app" / "static" / "index.html").read_text(encoding="utf-8")
    for txt in (pg_html, mac_mod.INDEX_HTML):
        assert not re.search(r"\biso\b|iso/iec|owasp|crowdsec|npmplus", txt, re.IGNORECASE)


def _assert_edge_hardening(base_url: str):
    with httpx.Client(base_url=base_url, timeout=10.0) as client:
        # Cross-origin CSRF rejection
        r_csrf = client.post("/api/appeals", headers={"Origin": "https://evil.example"}, json={"score_id": 1})
        assert r_csrf.status_code == 403
        # Method allowlist enforcement
        assert client.delete("/api/appeals").status_code == 405
        # Non-JSON Content-Type enforcement on non-empty POST
        r_ct = client.post("/api/appeals", content=b"score_id=1", headers={"Content-Type": "text/plain"})
        assert r_ct.status_code == 415
        # Scanner probe trap
        assert client.get("/.env").status_code == 404
        assert client.get("/.git/config").status_code == 404


def test_server_rate_limiter_and_proxy_ip_extraction():
    pytest.importorskip("fastapi")
    pytest.importorskip("psycopg")
    spec = importlib.util.spec_from_file_location("pg_server_mod", PG_DIR / "app" / "server.py")
    srv = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(srv)

    # 1. Bounded rate limiter caps keys at max_keys (in-memory fallback)
    limiter = srv.SlidingWindowRateLimiter(limit_per_min=5, max_keys=3)
    for ip in ("1.1.1.1", "2.2.2.2", "3.3.3.3", "4.4.4.4"):
        assert limiter.allow(ip) is True
    assert len(limiter._hits) <= 3

    # Graceful fallback when Redis client is None
    cache = srv.RedisResponseCache(redis_client=None, ttl_sec=30)
    assert cache.ping() is False
    assert cache.get_json("overview") is None
    cache.set_json("overview", {"table_count": 20})
    cache.invalidate()

    # SessionManager create, verify, role metadata, tamper detection, and revoke
    sm = srv.SessionManager("unit-test-secret", ttl_sec=600, redis_client=None)
    tok = sm.create("admin")
    assert sm.verify(tok) == "admin"
    assert sm.verify(tok + "tampered") is None
    sm.revoke(tok)
    assert sm.verify(tok) is None

    st_tok = sm.create("2311110001", role="student", person_id=1, full_name="Nguyễn Minh Anh", student_code="2311110001")
    st_sess = sm.verify_session(st_tok)
    assert st_sess is not None and st_sess["role"] == "student" and st_sess["person_id"] == 1

    # 2. Right-to-left X-Forwarded-For blocks leftmost spoofing
    ip, trusted = srv._extract_client_ip(
        "172.18.0.5",
        x_forwarded_for="8.8.8.8, 203.0.113.42, 10.0.0.2",
    )
    assert trusted is True
    assert ip == "203.0.113.42"

    # Untrusted direct peer cannot spoof X-Forwarded-For / X-Real-IP
    ip2, trusted2 = srv._extract_client_ip(
        "198.51.100.7",
        x_real_ip="1.2.3.4",
        x_forwarded_for="1.2.3.4",
    )
    assert trusted2 is False
    assert ip2 == "198.51.100.7"

    # 3. Production startup refuses shared student demo password
    with pytest.raises(RuntimeError):
        srv.validate_production_config(
            env_mode="production",
            database_url="postgresql://ftu_qc:real_pw_12345@db:5432/ftu_qc",
            redis_url="redis://:real_redis_12345@redis:6379/0",
            auth_required=True,
            admin_password="super_strong_admin_password_123",
            allow_student_demo_login=True,
            student_demo_password="ftu12345",
        )
    srv.validate_production_config(
        env_mode="production",
        database_url="postgresql://ftu_qc:real_pw_12345@db:5432/ftu_qc",
        redis_url="redis://:real_redis_12345@redis:6379/0",
        auth_required=True,
        admin_password="super_strong_admin_password_123",
        allow_student_demo_login=False,
        student_demo_password="",
    )

    # 4. Safe DB error classifier never leaks internal stack/path text
    is_client, msg = srv.classify_db_error(Exception("secret internal path /app/ftu_qc/db.py traceback"))
    assert is_client is False
    assert "/app/ftu_qc" not in msg and "secret" not in msg


def test_github_workflows_supply_chain_and_windows_x64():
    import yaml

    ci = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    rel = yaml.safe_load((ROOT / ".github" / "workflows" / "build-release.yml").read_text(encoding="utf-8"))
    assert ci["permissions"] == {"contents": "read"}
    assert rel["permissions"] == {"contents": "read"}
    assert "windows-2025" in str(rel["jobs"]["build-windows-x64"]["runs-on"])
    assert "build-windows-arm64" not in rel["jobs"]
    assert "windows-11-arm" not in str(rel)


def _assert_postgres_redis_cache(base_url: str):
    with httpx.Client(base_url=base_url, timeout=10.0) as client:
        h = client.get("/api/health")
        assert h.status_code == 200
        assert h.json().get("cache") == "redis"

        assert client.post("/api/reset").status_code == 200
        ov1 = client.get("/api/overview")
        assert ov1.status_code == 200
        assert ov1.headers.get("x-cache") == "MISS"
        ov2 = client.get("/api/overview")
        assert ov2.status_code == 200
        assert ov2.headers.get("x-cache") == "HIT"
        assert ov2.json() == ov1.json()

        q1 = client.get("/api/queries/OP-01")
        assert q1.status_code == 200
        assert q1.headers.get("x-cache") == "MISS"
        q2 = client.get("/api/queries/OP-01")
        assert q2.status_code == 200
        assert q2.headers.get("x-cache") == "HIT"

        p1 = client.get("/api/policies")
        assert p1.status_code == 200
        assert p1.headers.get("x-cache") == "MISS"
        p2 = client.get("/api/policies")
        assert p2.status_code == 200
        assert p2.headers.get("x-cache") == "HIT"
        assert p2.json() == p1.json()

        # Mutation must immediately invalidate versioned cache
        assert client.post("/api/migrate").status_code == 200
        ov3 = client.get("/api/overview")
        assert ov3.status_code == 200
        assert ov3.headers.get("x-cache") == "MISS"
        assert ov3.json()["table_count"] == 23

        assert client.post("/api/reset").status_code == 200
        ov4 = client.get("/api/overview")
        assert ov4.status_code == 200
        assert ov4.headers.get("x-cache") == "MISS"
        assert ov4.json()["table_count"] == 22


@pytest.mark.skipif(not _docker_server_ready(), reason="PostgreSQL Docker server not running on :8313")
def test_postgres_docker_server_openapi_and_e2e():
    docs = httpx.get("http://127.0.0.1:8313/docs", timeout=5.0)
    assert docs.status_code == 200
    assert "Swagger UI" in docs.text or "OpenAPI" in docs.text
    _run_e2e_workflow("http://127.0.0.1:8313", "postgres")
    _assert_postgres_redis_cache("http://127.0.0.1:8313")
    _assert_iso_security_controls("http://127.0.0.1:8313")
    _assert_edge_hardening("http://127.0.0.1:8313")

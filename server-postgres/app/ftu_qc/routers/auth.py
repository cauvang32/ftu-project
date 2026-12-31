"""Root SPA serving, authentication (student/staff split login), and health check routes."""

import hmac
import uuid

from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse

from ..cache import CACHE, LOGIN_LIMITER, SESSIONS
from ..config import (
    ADMIN_PASSWORD,
    ADMIN_USERNAME,
    ALLOW_STUDENT_DEMO_LOGIN,
    AUTH_REQUIRED,
    ENV_MODE,
    LOOKUP_CODE_RE,
    SESSION_COOKIE_NAME,
    SESSION_TTL_SEC,
    STATIC_INDEX,
    STUDENT_DEMO_PASSWORD,
    STUDENT_PASSWORDS,
    emit_log,
)
from ..db import get_conn, is_migrated
from ..schemas import LoginRequest
from ..security import client_ip

router = APIRouter(tags=["auth"])


@router.get("/", include_in_schema=False)
def root():
    return FileResponse(STATIC_INDEX)


@router.get("/api/auth/me")
def auth_me(request: Request):
    if AUTH_REQUIRED:
        sess = SESSIONS.verify_session(request.cookies.get(SESSION_COOKIE_NAME, ""))
        return {
            "authenticated": bool(sess),
            "username": sess["username"] if sess else None,
            "role": sess.get("role") if sess else None,
            "person_id": sess.get("person_id") if sess else None,
            "full_name": sess.get("full_name") if sess else None,
            "student_code": sess.get("student_code") if sess else None,
            "auth_required": True,
        }
    return {
        "authenticated": True,
        "username": ADMIN_USERNAME,
        "role": "staff",
        "person_id": None,
        "full_name": "Cán bộ / Giảng viên",
        "student_code": None,
        "auth_required": False,
    }


@router.post("/api/auth/login")
def auth_login(body: LoginRequest, request: Request):
    req_id = getattr(request.state, "request_id", uuid.uuid4().hex)
    ip, trusted_proxy = client_ip(request)
    if not LOGIN_LIMITER.allow(f"login:{ip}"):
        emit_log("WARNING", "login_rate_limited", request_id=req_id, client_ip=ip)
        return JSONResponse(status_code=429, content={"error": "Quá nhiều lần thử đăng nhập, vui lòng đợi 1 phút", "request_id": req_id})

    ident = body.username.strip()
    if body.role == "student":
        student_row = None
        if LOOKUP_CODE_RE.match(ident) or ("@" in ident and len(ident) <= 64):
            with get_conn() as conn, conn.cursor() as cur:
                cur.execute(
                    """SELECT p.person_id, p.full_name, p.email,
                              COALESCE((SELECT external_code FROM core_identifier
                                        WHERE person_id = p.person_id AND system_name = 'Edusoft' LIMIT 1), i.external_code) AS student_code
                       FROM core_person p
                       LEFT JOIN core_identifier i ON i.person_id = p.person_id
                       WHERE p.person_role = 'student'
                         AND (i.external_code = %s OR LOWER(p.email) = LOWER(%s))
                       ORDER BY CASE WHEN i.system_name = 'Edusoft' THEN 0 ELSE 1 END
                       LIMIT 1""",
                    (ident, ident),
                )
                student_row = cur.fetchone()
        pass_ok = False
        if student_row:
            pid, full_name, stu_email, student_code = student_row
            expected_pw = (
                STUDENT_PASSWORDS.get((student_code or "").lower())
                or STUDENT_PASSWORDS.get((stu_email or "").lower())
                or STUDENT_PASSWORDS.get(ident.lower())
            )
            if expected_pw:
                pass_ok = hmac.compare_digest(body.password.encode("utf-8"), expected_pw.encode("utf-8"))
            elif ENV_MODE != "production" and ALLOW_STUDENT_DEMO_LOGIN and STUDENT_DEMO_PASSWORD:
                pass_ok = hmac.compare_digest(body.password.encode("utf-8"), STUDENT_DEMO_PASSWORD.encode("utf-8"))
        if not (pass_ok and student_row):
            emit_log("WARNING", "login_failed", request_id=req_id, client_ip=ip, role="student", username=ident[:32])
            return JSONResponse(status_code=401, content={"error": "Sai mã sinh viên hoặc mật khẩu", "request_id": req_id})
        pid, full_name, _, student_code = student_row
        uname = student_code or ident
        token = SESSIONS.create(uname, role="student", person_id=pid, full_name=full_name, student_code=uname)
        payload = {
            "authenticated": True,
            "username": uname,
            "role": "student",
            "person_id": pid,
            "full_name": full_name,
            "student_code": uname,
        }
    else:
        user_ok = hmac.compare_digest(ident.encode("utf-8"), ADMIN_USERNAME.encode("utf-8"))
        pass_ok = bool(ADMIN_PASSWORD) and hmac.compare_digest(body.password.encode("utf-8"), ADMIN_PASSWORD.encode("utf-8"))
        if not (user_ok and pass_ok):
            emit_log("WARNING", "login_failed", request_id=req_id, client_ip=ip, role="staff", username=ident[:32])
            return JSONResponse(status_code=401, content={"error": "Sai tên đăng nhập hoặc mật khẩu", "request_id": req_id})
        token = SESSIONS.create(ADMIN_USERNAME, role="staff", full_name="Cán bộ / Giảng viên")
        payload = {
            "authenticated": True,
            "username": ADMIN_USERNAME,
            "role": "staff",
            "person_id": None,
            "full_name": "Cán bộ / Giảng viên",
            "student_code": None,
        }

    resp = JSONResponse(payload)
    is_https = (request.url.scheme == "https") or (trusted_proxy and request.headers.get("x-forwarded-proto", "").lower() == "https")
    resp.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        max_age=SESSION_TTL_SEC,
        httponly=True,
        samesite="lax",
        secure=is_https,
        path="/",
    )
    emit_log("INFO", "login_success", request_id=req_id, client_ip=ip, role=body.role, username=payload["username"])
    return resp


@router.post("/api/auth/logout")
def auth_logout(request: Request):
    token = request.cookies.get(SESSION_COOKIE_NAME, "")
    SESSIONS.revoke(token)
    resp = JSONResponse({"authenticated": False})
    resp.delete_cookie(key=SESSION_COOKIE_NAME, path="/")
    return resp


@router.get("/api/health")
def health():
    with get_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT 1")
            cur.fetchone()
        return {
            "status": "ok",
            "engine": "postgres",
            "engine_label": "Cổng dữ liệu tập trung · FTU",
            "cache": "redis" if CACHE.ping() else "memory",
            "migrated": is_migrated(conn),
        }

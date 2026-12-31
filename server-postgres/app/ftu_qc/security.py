"""HTTP security middleware, trusted proxy IP extraction, CSRF origin guard, and RBAC checks."""

import ipaddress
import time
from typing import Optional
import urllib.parse
import uuid

from fastapi import Request
from fastapi.responses import JSONResponse

from .cache import RATE_LIMITER, SESSIONS
from .config import (
    ALLOWED_METHODS,
    AUTH_REQUIRED,
    CORS_HOSTNAMES,
    ENABLE_HSTS,
    MAX_BODY_BYTES,
    PROBE_PATH_RE,
    PUBLIC_API_PATHS,
    REQUEST_ID_RE,
    SESSION_COOKIE_NAME,
    STUDENT_API_PATHS,
    TRUSTED_PROXY_NETS,
    emit_log,
)


def _valid_ip(raw: str) -> Optional[str]:
    try:
        return str(ipaddress.ip_address(raw.strip()))
    except ValueError:
        return None


def _extract_client_ip(
    peer_ip: str,
    x_real_ip: str = "",
    x_forwarded_for: str = "",
    trusted_nets=None,
) -> tuple[str, bool]:
    nets = TRUSTED_PROXY_NETS if trusted_nets is None else trusted_nets
    try:
        peer_addr = ipaddress.ip_address(peer_ip.strip())
        trusted = any(peer_addr in net for net in nets)
    except ValueError:
        trusted = False

    if not trusted:
        return peer_ip, False

    if x_real_ip:
        valid_real = _valid_ip(x_real_ip)
        if valid_real and not any(ipaddress.ip_address(valid_real) in net for net in nets):
            return valid_real, True

    if x_forwarded_for:
        hops = [h.strip() for h in x_forwarded_for.split(",") if h.strip()]
        for hop in reversed(hops):
            valid_hop = _valid_ip(hop)
            if not valid_hop:
                break
            if not any(ipaddress.ip_address(valid_hop) in net for net in nets):
                return valid_hop, True

    if x_real_ip:
        valid_real = _valid_ip(x_real_ip)
        if valid_real:
            return valid_real, True

    return peer_ip, True


def client_ip(request: Request) -> tuple[str, bool]:
    peer = request.client.host if request.client else "unknown"
    return _extract_client_ip(
        peer,
        request.headers.get("x-real-ip", ""),
        request.headers.get("x-forwarded-for", ""),
    )


def _effective_hostname(request: Request, trusted_proxy: bool) -> str:
    raw_host = ""
    if trusted_proxy:
        raw_host = request.headers.get("x-forwarded-host", "").split(",")[0].strip()
    if not raw_host:
        raw_host = request.headers.get("host", "").strip()
    if not raw_host:
        return ""
    if raw_host.startswith("["):
        return raw_host.split("]", 1)[0].lstrip("[").lower()
    return raw_host.split(":", 1)[0].lower()


def _origin_allowed(request: Request, trusted_proxy: bool) -> bool:
    if request.method not in {"POST", "PUT", "PATCH", "DELETE"}:
        return True
    origin = request.headers.get("origin", "").strip()
    referer = request.headers.get("referer", "").strip()
    source = origin or referer
    if not source:
        return True
    if source.lower() == "null":
        return False
    parsed = urllib.parse.urlparse(source)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return False
    src_host = parsed.hostname.lower()
    eff_host = _effective_hostname(request, trusted_proxy)
    return src_host == eff_host or src_host in CORS_HOSTNAMES


def attach_security_headers(response, request: Request, req_id: str, trusted_proxy: bool) -> None:
    path = request.url.path
    response.headers["X-Request-ID"] = req_id
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Permissions-Policy"] = "geolocation=(), microphone=(), camera=(), payment=(), usb=()"
    response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
    response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
    if path.startswith("/docs") or path.startswith("/redoc"):
        response.headers["Content-Security-Policy"] = (
            "default-src 'self' https://cdn.jsdelivr.net; "
            "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
            "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
            "img-src 'self' data: https://fastapi.tiangolo.com; "
            "object-src 'none'; base-uri 'self'; frame-ancestors 'none'"
        )
    else:
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; "
            "script-src 'self' 'unsafe-inline'; "
            "style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; "
            "object-src 'none'; base-uri 'self'; frame-ancestors 'none'; form-action 'self'"
        )
    if path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store, max-age=0"
        response.headers["Pragma"] = "no-cache"
    proto = request.headers.get("x-forwarded-proto", "").lower() if trusted_proxy else ""
    if ENABLE_HSTS or proto == "https":
        response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"


async def iso_security_middleware(request: Request, call_next):
    t0 = time.perf_counter()
    raw_req_id = request.headers.get("x-request-id", "")
    req_id = raw_req_id if REQUEST_ID_RE.match(raw_req_id) else uuid.uuid4().hex
    request.state.request_id = req_id
    ip, trusted_proxy = client_ip(request)
    path = request.url.path

    if request.method not in ALLOWED_METHODS:
        resp = JSONResponse(status_code=405, content={"error": "Method not allowed", "request_id": req_id})
        attach_security_headers(resp, request, req_id, trusted_proxy)
        emit_log("WARNING", "method_not_allowed", request_id=req_id, client_ip=ip, method=request.method, path=path, status_code=405)
        return resp

    if PROBE_PATH_RE.search(path):
        resp = JSONResponse(status_code=404, content={"error": "Not found", "request_id": req_id})
        attach_security_headers(resp, request, req_id, trusted_proxy)
        emit_log(
            "WARNING",
            "path_probe",
            request_id=req_id,
            client_ip=ip,
            method=request.method,
            path=path,
            user_agent=request.headers.get("user-agent", "")[:160],
            status_code=404,
        )
        return resp

    if not RATE_LIMITER.allow(ip):
        resp = JSONResponse(
            status_code=429,
            content={"error": "Too many requests", "request_id": req_id},
            headers={"Retry-After": "60"},
        )
        attach_security_headers(resp, request, req_id, trusted_proxy)
        emit_log("WARNING", "rate_limit_exceeded", request_id=req_id, client_ip=ip, method=request.method, path=path, status_code=429)
        return resp

    if not _origin_allowed(request, trusted_proxy):
        resp = JSONResponse(status_code=403, content={"error": "Forbidden: cross-origin request rejected", "request_id": req_id})
        attach_security_headers(resp, request, req_id, trusted_proxy)
        emit_log("WARNING", "origin_mismatch", request_id=req_id, client_ip=ip, method=request.method, path=path, status_code=403)
        return resp

    content_len = request.headers.get("content-length")
    if content_len:
        try:
            if int(content_len) > MAX_BODY_BYTES:
                resp = JSONResponse(
                    status_code=413,
                    content={"error": "Payload too large", "max_bytes": MAX_BODY_BYTES, "request_id": req_id},
                )
                attach_security_headers(resp, request, req_id, trusted_proxy)
                emit_log("WARNING", "payload_too_large", request_id=req_id, client_ip=ip, method=request.method, path=path, status_code=413)
                return resp
        except ValueError:
            resp = JSONResponse(status_code=400, content={"error": "Invalid Content-Length", "request_id": req_id})
            attach_security_headers(resp, request, req_id, trusted_proxy)
            return resp

    if request.method == "POST":
        body = await request.body()
        if len(body) > MAX_BODY_BYTES:
            resp = JSONResponse(
                status_code=413,
                content={"error": "Payload too large", "max_bytes": MAX_BODY_BYTES, "request_id": req_id},
            )
            attach_security_headers(resp, request, req_id, trusted_proxy)
            emit_log("WARNING", "payload_too_large", request_id=req_id, client_ip=ip, method=request.method, path=path, status_code=413)
            return resp
        if len(body) > 0:
            ctype = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
            if ctype != "application/json":
                resp = JSONResponse(
                    status_code=415,
                    content={"error": "Unsupported Media Type: expected application/json", "request_id": req_id},
                )
                attach_security_headers(resp, request, req_id, trusted_proxy)
                emit_log("WARNING", "unsupported_media_type", request_id=req_id, client_ip=ip, method=request.method, path=path, status_code=415)
                return resp

    request.state.session = SESSIONS.verify_session(request.cookies.get(SESSION_COOKIE_NAME, "")) if AUTH_REQUIRED else None
    if AUTH_REQUIRED and path.startswith("/api/") and path not in PUBLIC_API_PATHS:
        sess = request.state.session
        if not sess:
            resp = JSONResponse(
                status_code=401,
                content={"error": "Vui lòng đăng nhập để tiếp tục", "code": "AUTH_REQUIRED", "request_id": req_id},
            )
            attach_security_headers(resp, request, req_id, trusted_proxy)
            emit_log("WARNING", "auth_required", request_id=req_id, client_ip=ip, method=request.method, path=path, status_code=401)
            return resp
        if sess.get("role") == "student" and path not in STUDENT_API_PATHS:
            resp = JSONResponse(
                status_code=403,
                content={"error": "Chức năng này chỉ dành cho Cán bộ / Giảng viên", "request_id": req_id},
            )
            attach_security_headers(resp, request, req_id, trusted_proxy)
            emit_log("WARNING", "rbac_forbidden", request_id=req_id, client_ip=ip, method=request.method, path=path, role="student", status_code=403)
            return resp

    try:
        response = await call_next(request)
    except Exception as exc:
        emit_log(
            "ERROR",
            "unhandled_exception",
            request_id=req_id,
            client_ip=ip,
            method=request.method,
            path=path,
            error_type=type(exc).__name__,
        )
        response = JSONResponse(status_code=500, content={"error": "Internal server error", "request_id": req_id})

    attach_security_headers(response, request, req_id, trusted_proxy)
    elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
    emit_log(
        "INFO",
        "http_access",
        request_id=req_id,
        client_ip=ip,
        method=request.method,
        path=path,
        status_code=response.status_code,
        elapsed_ms=elapsed_ms,
    )
    return response

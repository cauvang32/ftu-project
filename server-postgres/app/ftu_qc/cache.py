"""Redis client, distributed sliding-window rate limiter, versioned response cache, and session store."""

from collections import deque
import hashlib
import hmac
import json
import secrets
import threading
import time
from typing import Any, Optional
import uuid

try:
    import redis as redis_lib
    from redis.exceptions import RedisError
except ImportError:  # pragma: no cover - optional fallback for minimal environments
    redis_lib = None
    RedisError = Exception

from .config import (
    APP_SECRET_KEY,
    RATE_LIMIT_PER_MIN,
    REDIS_CACHE_TTL_SEC,
    REDIS_URL,
    SESSION_TTL_SEC,
)

_REDIS_RATE_LIMIT_LUA = """
local key = KEYS[1]
local now_ms = tonumber(ARGV[1])
local cutoff_ms = tonumber(ARGV[2])
local limit = tonumber(ARGV[3])
local member = ARGV[4]
redis.call('ZREMRANGEBYSCORE', key, '-inf', cutoff_ms)
local count = redis.call('ZCARD', key)
if count >= limit then
    redis.call('PEXPIRE', key, 65000)
    return 0
end
redis.call('ZADD', key, now_ms, member)
redis.call('PEXPIRE', key, 65000)
return 1
"""


def _build_redis_client():
    if not REDIS_URL or redis_lib is None:
        return None
    return redis_lib.Redis.from_url(
        REDIS_URL,
        decode_responses=True,
        socket_connect_timeout=1.5,
        socket_timeout=1.5,
    )


class SlidingWindowRateLimiter:
    """Thread-safe Redis-backed + bounded in-memory sliding-window rate limiter (ISO/IEC 27001 A.8.6)."""

    def __init__(self, limit_per_min: int, max_keys: int = 10000, redis_client: Any = None):
        self.limit = limit_per_min
        self.max_keys = max_keys
        self._redis = redis_client
        self._lua = redis_client.register_script(_REDIS_RATE_LIMIT_LUA) if redis_client is not None else None
        self._hits: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def _evict_stale(self, cutoff: float) -> None:
        stale = [k for k, q in self._hits.items() if not q or q[-1] < cutoff]
        for k in stale:
            del self._hits[k]
        if len(self._hits) >= self.max_keys:
            excess = len(self._hits) - self.max_keys + 1
            for k in sorted(self._hits, key=lambda item: self._hits[item][-1])[:excess]:
                del self._hits[k]

    def allow(self, key: str) -> bool:
        if self.limit <= 0:
            return True
        if self._lua is not None:
            try:
                now_ms = int(time.time() * 1000)
                cutoff_ms = now_ms - 60_000
                member = f"{now_ms}:{uuid.uuid4().hex[:8]}"
                res = self._lua(keys=[f"ftu_qc:rl:{key}"], args=[now_ms, cutoff_ms, self.limit, member])
                return int(res) == 1
            except RedisError:
                pass
        now = time.monotonic()
        cutoff = now - 60.0
        with self._lock:
            if key not in self._hits and len(self._hits) >= self.max_keys:
                self._evict_stale(cutoff)
            q = self._hits.setdefault(key, deque())
            while q and q[0] < cutoff:
                q.popleft()
            if len(q) >= self.limit:
                return False
            q.append(now)
            return True


class RedisResponseCache:
    """O(1) generation-versioned Redis response cache with graceful fallback."""

    VERSION_KEY = "ftu_qc:cache_ver"

    def __init__(self, redis_client: Any = None, ttl_sec: int = 30):
        self._redis = redis_client
        self.ttl_sec = max(0, ttl_sec)

    def _get_version(self) -> int:
        val = self._redis.get(self.VERSION_KEY)
        if val is None:
            self._redis.set(self.VERSION_KEY, "1", nx=True)
            val = self._redis.get(self.VERSION_KEY) or "1"
        return int(val)

    def get_json(self, cache_key: str) -> Optional[dict]:
        if self._redis is None or self.ttl_sec <= 0:
            return None
        try:
            ver = self._get_version()
            raw = self._redis.get(f"ftu_qc:v{ver}:{cache_key}")
            return json.loads(raw) if raw else None
        except (RedisError, ValueError, TypeError):
            return None

    def set_json(self, cache_key: str, payload: dict) -> None:
        if self._redis is None or self.ttl_sec <= 0:
            return
        try:
            ver = self._get_version()
            self._redis.setex(f"ftu_qc:v{ver}:{cache_key}", self.ttl_sec, json.dumps(payload, ensure_ascii=False))
        except RedisError:
            pass

    def invalidate(self) -> None:
        if self._redis is None:
            return
        try:
            self._redis.incr(self.VERSION_KEY)
        except RedisError:
            pass

    def ping(self) -> bool:
        if self._redis is None:
            return False
        try:
            return bool(self._redis.ping())
        except RedisError:
            return False


class SessionManager:
    """Role-aware signed HttpOnly session store (Redis-backed with bounded in-memory fallback)."""

    def __init__(self, secret_key: str, ttl_sec: int = 43200, redis_client: Any = None, max_mem: int = 5000):
        self._secret = secret_key.encode("utf-8")
        self.ttl_sec = max(300, ttl_sec)
        self._redis = redis_client
        self._max_mem = max_mem
        self._mem: dict[str, tuple[str, float]] = {}
        self._lock = threading.Lock()

    def _sign(self, sid: str) -> str:
        return hmac.new(self._secret, sid.encode("utf-8"), hashlib.sha256).hexdigest()[:32]

    def create(
        self,
        username: str,
        role: str = "staff",
        person_id: Optional[int] = None,
        full_name: str = "",
        student_code: Optional[str] = None,
    ) -> str:
        sid = secrets.token_urlsafe(24)
        token = f"{sid}.{self._sign(sid)}"
        payload = json.dumps(
            {
                "username": username,
                "role": role,
                "person_id": person_id,
                "full_name": full_name,
                "student_code": student_code,
            },
            ensure_ascii=False,
        )
        if self._redis is not None:
            try:
                self._redis.setex(f"ftu_qc:sess:{sid}", self.ttl_sec, payload)
                return token
            except RedisError:
                pass
        now = time.time()
        with self._lock:
            if len(self._mem) >= self._max_mem:
                expired = [k for k, (_, exp) in self._mem.items() if exp <= now]
                for k in expired:
                    del self._mem[k]
                if len(self._mem) >= self._max_mem:
                    oldest = min(self._mem, key=lambda k: self._mem[k][1])
                    del self._mem[oldest]
            self._mem[sid] = (payload, now + self.ttl_sec)
        return token

    def verify_session(self, token: str) -> Optional[dict[str, Any]]:
        if not token or "." not in token:
            return None
        sid, sig = token.split(".", 1)
        if not sid or not hmac.compare_digest(self._sign(sid), sig):
            return None
        raw: Optional[str] = None
        if self._redis is not None:
            try:
                val = self._redis.get(f"ftu_qc:sess:{sid}")
                raw = str(val) if val else None
            except RedisError:
                raw = None
        if raw is None and self._redis is None:
            with self._lock:
                item = self._mem.get(sid)
                if not item:
                    return None
                val, exp = item
                if exp <= time.time():
                    del self._mem[sid]
                    return None
                raw = val
        elif raw is None:
            with self._lock:
                item = self._mem.get(sid)
                if item and item[1] > time.time():
                    raw = item[0]
        if not raw:
            return None
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict) and parsed.get("username"):
                return parsed
        except (ValueError, TypeError):
            pass
        return {"username": raw, "role": "staff", "person_id": None, "full_name": "", "student_code": None}

    def verify(self, token: str) -> Optional[str]:
        sess = self.verify_session(token)
        return str(sess["username"]) if sess else None

    def revoke(self, token: str) -> None:
        if not token or "." not in token:
            return
        sid = token.split(".", 1)[0]
        if self._redis is not None:
            try:
                self._redis.delete(f"ftu_qc:sess:{sid}")
            except RedisError:
                pass
        with self._lock:
            self._mem.pop(sid, None)


REDIS_CLIENT = _build_redis_client()
RATE_LIMITER = SlidingWindowRateLimiter(RATE_LIMIT_PER_MIN, redis_client=REDIS_CLIENT)
LOGIN_LIMITER = SlidingWindowRateLimiter(10, redis_client=REDIS_CLIENT)
CACHE = RedisResponseCache(redis_client=REDIS_CLIENT, ttl_sec=REDIS_CACHE_TTL_SEC)
SESSIONS = SessionManager(APP_SECRET_KEY, ttl_sec=SESSION_TTL_SEC, redis_client=REDIS_CLIENT)

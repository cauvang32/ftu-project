"""
FTU · Phòng Quản lý chất lượng và Tuân thủ (TINE313) — FastAPI Entrypoint.

Application logic is organized as a modular package under `ftu_qc/`:
  - `ftu_qc.config`: Environment configuration, allowlists, regex validators, JSON logging.
  - `ftu_qc.cache`: Redis client, Lua sliding-window rate limiter, versioned response cache, sessions.
  - `ftu_qc.db`: PostgreSQL connection helpers, serializers, query catalog parser, error responses.
  - `ftu_qc.deadlines`: Working-day, holiday, university break, and compensatory workday engine.
  - `ftu_qc.schemas`: Strict Pydantic v2 request models (extra="forbid").
  - `ftu_qc.security`: ISO/IEC 27001 & 25010 security middleware, proxy IP extraction, RBAC, CSRF guard.
  - `ftu_qc.routers.*`: Auth/health, overview/ERD/policies/lookup, student portal, appeals, queries, admin.
  - `ftu_qc.app_factory`: Lifespan checks and FastAPI application assembly.
"""

from pathlib import Path
import sys

_APP_DIR = str(Path(__file__).resolve().parent)
if _APP_DIR not in sys.path:
    sys.path.insert(0, _APP_DIR)

from ftu_qc import create_app
from ftu_qc.app_factory import validate_production_config
from ftu_qc.cache import CACHE, LOGIN_LIMITER, RATE_LIMITER, SESSIONS, RedisResponseCache, SessionManager, SlidingWindowRateLimiter
from ftu_qc.db import classify_db_error
from ftu_qc.deadlines import add_working_days, compute_deadline_breakdown
from ftu_qc.routers.admin import apply_migration, reset_db, run_tests
from ftu_qc.security import _extract_client_ip

app = create_app()

__all__ = [
    "CACHE",
    "LOGIN_LIMITER",
    "RATE_LIMITER",
    "SESSIONS",
    "RedisResponseCache",
    "SessionManager",
    "SlidingWindowRateLimiter",
    "_extract_client_ip",
    "add_working_days",
    "app",
    "apply_migration",
    "classify_db_error",
    "compute_deadline_breakdown",
    "create_app",
    "reset_db",
    "run_tests",
    "validate_production_config",
]

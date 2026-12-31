"""FastAPI APIRouter modules for FTU QC & Compliance backend."""

from .admin import router as admin_router
from .appeals import router as appeals_router
from .auth import router as auth_router
from .overview import router as overview_router
from .queries import router as queries_router
from .student import router as student_router

__all__ = [
    "admin_router",
    "appeals_router",
    "auth_router",
    "overview_router",
    "queries_router",
    "student_router",
]

"""Database tool top-level router.

Mounts the per-mode sub-routers. Online migration is not yet implemented.
"""

from fastapi import APIRouter

from app.tools.database.offline.router import router as offline_router

router = APIRouter()
router.include_router(offline_router)


@router.get("/api/tools/database/online/status", tags=["database-online"])
def online_status():
    return {
        "status": "coming_soon",
        "message": "Online (CDC / replication-based) database migration is not yet implemented.",
    }

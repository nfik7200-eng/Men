from __future__ import annotations

import time
from typing import Any

from fastapi import APIRouter

from bip import __version__
from bip.api.deps import Context
from bip.api.schemas import Health
from bip.core.exceptions import StorageLimitError
from bip.db.engine import check_connectivity
from bip.db.types import utcnow

_STARTED_AT = time.monotonic()

router = APIRouter(tags=["system"])
liveness_router = APIRouter(tags=["system"])


@liveness_router.get("/healthz", include_in_schema=True)
def get_healthz() -> dict[str, Any]:
    """Lightweight unauthenticated liveness probe (no database or secret exposure)."""
    return {
        "status": "ok",
        "service": "bip-api",
        "version": __version__,
        "uptime_seconds": round(max(0.0, time.monotonic() - _STARTED_AT), 2),
    }


@router.get("/health", response_model=Health)
def get_health(ctx: Context) -> Health:
    db_ok = check_connectivity(ctx.repo.engine)
    try:
        writes = "allowed" if ctx.disk_guard.check().allowed else "refused"
    except StorageLimitError:
        writes = "unknown"
    return Health(
        status="ok" if db_ok and writes == "allowed" else "degraded",
        version=__version__,
        environment=ctx.settings.env.value,
        database="ok" if db_ok else "unavailable",
        storage_writes=writes,
        timestamp=utcnow(),
    )

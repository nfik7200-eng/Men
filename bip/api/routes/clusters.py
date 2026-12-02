"""Wallet clusters and money movement between them (ADR-061, Proposed).

GETs read stored data only (viewer). ``POST /clusters/{chain}/expand`` runs bounded wallet
ingestion through the free providers and is admin-only under ``bip.api.access`` (it spends quota).
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Path, Query
from pydantic import BaseModel, Field

from bip.api.deps import INGEST_RESERVE_BYTES, AppContext, Context, WritableContext
from bip.api.errors import error_response
from bip.api.routes.chains import _require_chain  # pyright: ignore[reportPrivateUsage]
from bip.api.routes.intelligence import _wallet, envelope  # pyright: ignore[reportPrivateUsage]
from bip.intel.cluster_service import MAX_EXPAND, ClusterBusyError, ClusterService

router = APIRouter(prefix="/clusters", tags=["clusters"])
ChainP = Annotated[str, Path(min_length=1, max_length=32)]
ClusterP = Annotated[str, Path(pattern=r"^c:[a-z0-9_\-]{1,32}:[0-9a-f]{12}$")]
LevelQ = Annotated[Literal["probable", "strong"], Query()]


class ExpandIn(BaseModel):
    address: Annotated[str, Field(min_length=3, max_length=100)]
    limit: Annotated[int, Field(ge=0, le=MAX_EXPAND)] = 5


def _svc(ctx: AppContext) -> ClusterService:
    return ClusterService(ctx.repo)


@router.get("/{chain}")
def overview(
    ctx: Context,
    chain: ChainP,
    level: LevelQ = "probable",
    limit: Annotated[int, Query(ge=1, le=500)] = 200,
) -> dict[str, Any]:
    _require_chain(ctx, chain)
    return envelope(ctx, _svc(ctx).overview(chain, level, limit))


@router.get("/{chain}/{cluster_id}", response_model=None)
def detail(ctx: Context, chain: ChainP, cluster_id: ClusterP, level: LevelQ = "probable") -> Any:
    _require_chain(ctx, chain)
    body = _svc(ctx).detail(chain, cluster_id, level)
    if body is None:
        return error_response(404, "not_found", "No such cluster in the current data.")
    return envelope(ctx, body)


@router.post("/{chain}/expand", response_model=None)
def expand(ctx: WritableContext, chain: ChainP, body: ExpandIn) -> Any:
    """Ingest a seed wallet and up to ``limit`` of its counterparties (free providers, bounded)."""
    chain, seed = _wallet(ctx, chain, body.address)
    ctx.disk_guard.require(INGEST_RESERVE_BYTES)

    def ingest(address: str) -> dict[str, Any]:
        if not ctx.ingest_lock.acquire(blocking=False):
            return {"status": "skipped", "message": "another ingestion run is in progress"}
        try:
            run_id = ctx.ingestor.run(chain, address, None)
        finally:
            ctx.ingest_lock.release()
        row = ctx.ingestor.store.get_run(run_id) or {}
        return {
            "run_id": run_id,
            "status": row.get("status"),
            "rpc_calls": row.get("rpc_calls"),
            "transactions_stored": row.get("transactions_stored"),
            "transfers_stored": row.get("transfers_stored"),
            "message": row.get("message"),
        }

    try:
        return envelope(ctx, _svc(ctx).expand(chain, seed, body.limit, ingest))
    except ClusterBusyError as exc:
        return error_response(409, "busy", str(exc))

"""Visual connection graph (read-only, bounded). GET /graph/connections."""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Query

from bip.api.deps import Context
from bip.api.routes.intelligence import envelope  # pyright: ignore[reportPrivateUsage]
from bip.contracts.blockchain import ChainId
from bip.db.errors import InvalidRecordError
from bip.intel import connections_graph as cg
from bip.intel.common import J

ChainNameOrAll = Literal["all"] | ChainId

router = APIRouter(prefix="/graph", tags=["graph"])


@router.get("/connections")
def connections(
    ctx: Context,
    chain: Annotated[ChainNameOrAll, Query()] = "all",
    address: Annotated[str | None, Query(min_length=3, max_length=100)] = None,
    entity_id: Annotated[int | None, Query(ge=1)] = None,
    q: Annotated[str | None, Query(min_length=1, max_length=100)] = None,
    depth: Annotated[int, Query(ge=1, le=2)] = 1,
    edge_types: Annotated[str | None, Query(max_length=120)] = None,
    min_weight: Annotated[float, Query(ge=0, le=1_000_000)] = 0.0,
    limit: Annotated[int, Query(ge=2, le=cg.HARD_MAX_NODES)] = cg.DEFAULT_MAX_NODES,
    max_edges: Annotated[int, Query(ge=1, le=cg.HARD_MAX_EDGES)] = cg.DEFAULT_MAX_EDGES,
) -> J:
    """Ego-graph around ``address``/``entity_id``/``q`` (1 or 2 hops), or a watched-network
    overview.

    Reads stored data only; never contacts a provider and never writes.
    """
    types: list[str] | None = None
    if edge_types:
        types = [t.strip() for t in edge_types.split(",") if t.strip()]
        bad = [t for t in types if t not in cg.EDGE_TYPES]
        if bad or not types:
            raise InvalidRecordError(
                f"edge_types must be a comma-separated subset of {', '.join(cg.EDGE_TYPES)}"
            )
    return envelope(
        ctx,
        cg.build_connections(
            ctx.repo,
            chain=chain,
            address=address,
            entity_id=entity_id,
            q=q,
            depth=depth,
            edge_types=types,
            min_weight=min_weight,
            max_nodes=limit,
            max_edges=max_edges,
        ),
    )

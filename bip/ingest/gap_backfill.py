"""Low-priority historical EVM gap-backfill worker.

Incrementally fills historical block gaps recorded by Phase 1/2's collector jump-to-head
(collector:<chain>:gaps in app_metadata) and CheckpointStore (SKIPPED/FAILED coverage ranges)
strictly when live head ingestion is idle and spare RPC budget is available.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from bip.chains.common import ParseError
from bip.chains.ethereum.adapter import EthereumAdapter
from bip.config.settings import Settings
from bip.core.logging import get_logger
from bip.db.checkpoints import CheckpointStatus, CheckpointStore, CoverageStatus, StreamRef
from bip.db.repository import Repository
from bip.db.types import utcnow
from bip.ingest.collector import COLLECTOR_VERSION, ChainCollector
from bip.router.router import (
    BudgetExhaustedError,
    CallBudget,
    NoEligibleProviderError,
    ProviderRouter,
    RoutingFailedError,
)
from bip.rpc.jsonrpc import RpcError
from bip.rpc.transport import TransportError

log = get_logger("bip.gap_backfill")

STALE_LIVE_RUNNING = timedelta(seconds=180)
READ_ERRORS = (RpcError, ParseError, RoutingFailedError, TransportError)


@dataclass(frozen=True, slots=True)
class GapRange:
    first: int
    last: int
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"first": self.first, "last": self.last, "reason": self.reason}


@dataclass(slots=True)
class GapBackfillResult:
    chain: str
    status: str
    blocks_filled: int = 0
    blocks_failed: int = 0
    rpc_calls: int = 0
    remaining_gaps: int = 0
    spare_budget_ratio: float | None = None
    detail: str = ""
    filled_blocks: list[int] = field(default_factory=list)

    def summary(self) -> str:
        return (
            f"chain={self.chain} status={self.status} filled={self.blocks_filled} "
            f"failed={self.blocks_failed} rpc_calls={self.rpc_calls} "
            f"remaining_gaps={self.remaining_gaps}"
            + (f" detail={self.detail}" if self.detail else "")
        )


def _gaps_key(chain: str) -> str:
    return f"collector:{chain}:gaps"


def load_recorded_gaps(repo: Repository, chain: str = "ethereum") -> list[GapRange]:
    """Read recorded block gap ranges from app_metadata and CheckpointStore."""
    merged: list[GapRange] = []
    raw = repo.get_meta(_gaps_key(chain))
    if raw:
        try:
            items = json.loads(raw)
        except json.JSONDecodeError:
            items = []
        if isinstance(items, list):
            for it in items:
                if not isinstance(it, dict):
                    continue
                lo_raw = it.get("first", it.get("from_block", it.get("from_slot")))
                hi_raw = it.get("last", it.get("to_block", it.get("to_slot")))
                if isinstance(lo_raw, int) and isinstance(hi_raw, int) and lo_raw <= hi_raw:
                    merged.append(GapRange(int(lo_raw), int(hi_raw), str(it.get("reason", ""))))

    store = CheckpointStore(repo)
    gap_statuses = (
        CoverageStatus.SKIPPED,
        CoverageStatus.INCOMPLETE,
        CoverageStatus.FAILED,
        CoverageStatus.PROVIDER_UNAVAILABLE,
    )
    try:
        cov_rows = store.ranges(
            chain,
            stream="collector",
            statuses=gap_statuses,
            include_resolved=False,
            limit=500,
        )
    except Exception:  # noqa: BLE001
        cov_rows = []
    for row in cov_rows:
        lo = row.get("from_pos") if isinstance(row, dict) else getattr(row, "from_pos", None)
        hi = row.get("to_pos") if isinstance(row, dict) else getattr(row, "to_pos", None)
        reason = (row.get("reason") if isinstance(row, dict) else getattr(row, "reason", "")) or ""
        if isinstance(lo, int) and isinstance(hi, int) and lo <= hi:
            merged.append(GapRange(lo, hi, str(reason)))

    return _coalesce_gaps(merged)


def _coalesce_gaps(gaps: list[GapRange]) -> list[GapRange]:
    """Sort and merge overlapping/adjacent gap ranges."""
    if not gaps:
        return []
    ordered = sorted(gaps, key=lambda g: (g.first, g.last))
    out: list[GapRange] = [ordered[0]]
    for g in ordered[1:]:
        prev = out[-1]
        if g.first <= prev.last + 1:
            reason = prev.reason or g.reason
            out[-1] = GapRange(prev.first, max(prev.last, g.last), reason)
        else:
            out.append(g)
    return out


def save_recorded_gaps(repo: Repository, gaps: list[GapRange], chain: str = "ethereum") -> None:
    """Persist updated gap list back to collector:<chain>:gaps."""
    coalesced = _coalesce_gaps(gaps)
    repo.set_meta(_gaps_key(chain), json.dumps([g.to_dict() for g in coalesced]))


def subtract_block(gaps: list[GapRange], block_number: int) -> list[GapRange]:
    """Remove a single recovered block from the gap list, splitting a range if needed."""
    out: list[GapRange] = []
    for g in gaps:
        if block_number < g.first or block_number > g.last:
            out.append(g)
        else:
            if g.first < block_number:
                out.append(GapRange(g.first, block_number - 1, g.reason))
            if block_number < g.last:
                out.append(GapRange(block_number + 1, g.last, g.reason))
    return out


class LowPriorityGapBackfill:
    """Spare-budget historical gap-backfill worker for EVM chains."""

    def __init__(
        self,
        router: ProviderRouter,
        repo: Repository,
        settings: Settings,
        *,
        chain: str = "ethereum",
        max_blocks_per_run: int = 10,
        max_rpc_calls_per_run: int = 25,
        min_spare_budget_ratio: float = 0.25,
    ) -> None:
        self._router = router
        self._repo = repo
        self._settings = settings
        self._chain = chain
        self._max_blocks = max(1, max_blocks_per_run)
        self._max_rpc_calls = max(2, max_rpc_calls_per_run)
        self._min_spare_budget_ratio = max(0.0, min(1.0, min_spare_budget_ratio))
        self._store = CheckpointStore(repo)

    def _live_is_running(self) -> bool:
        cp = self._store.get(StreamRef(self._chain, "collector"), "live")
        if cp is None or str(cp.status) != str(CheckpointStatus.RUNNING):
            return False
        ts = getattr(cp, "updated_at", None) or getattr(cp, "last_run_at", None)
        if ts is None:
            return True
        return (utcnow() - ts) < STALE_LIVE_RUNNING

    def _spare_budget_ratio(self) -> tuple[float, int]:
        eligible = self._router.eligible(self._chain, "eth_getBlockByNumber")
        if not eligible:
            return 0.0, 0
        ratios: list[float] = []
        for spec in eligible:
            daily_cap = getattr(spec, "daily_call_limit", None)
            if not daily_cap or daily_cap <= 0:
                ratios.append(1.0)
                continue
            used = 0
            try:
                view = self._router.view(spec.id)
                used = int(view.get("calls_today", 0) or 0)
            except Exception:  # noqa: BLE001
                used = 0
            ratios.append(max(0.0, (daily_cap - used) / daily_cap))
        return (max(ratios) if ratios else 0.0), len(eligible)

    def run(self) -> GapBackfillResult:
        if self._live_is_running():
            return GapBackfillResult(
                chain=self._chain,
                status="deferred_live_running",
                remaining_gaps=len(load_recorded_gaps(self._repo, self._chain)),
                detail="live head collector is currently running",
            )

        gaps = load_recorded_gaps(self._repo, self._chain)
        if not gaps:
            return GapBackfillResult(
                chain=self._chain,
                status="idle",
                remaining_gaps=0,
                detail="no recorded historical gaps",
            )

        spare_ratio, eligible_count = self._spare_budget_ratio()
        if eligible_count == 0:
            return GapBackfillResult(
                chain=self._chain,
                status="no_provider",
                remaining_gaps=len(gaps),
                spare_budget_ratio=0.0,
                detail="no eligible RPC provider available",
            )
        if spare_ratio < self._min_spare_budget_ratio:
            return GapBackfillResult(
                chain=self._chain,
                status="deferred_low_budget",
                remaining_gaps=len(gaps),
                spare_budget_ratio=round(spare_ratio, 4),
                detail=(
                    f"spare RPC budget ratio {spare_ratio:.2f} below reserve "
                    f"{self._min_spare_budget_ratio:.2f}"
                ),
            )

        budget = CallBudget.create(self._max_rpc_calls, 60.0)
        adapter = EthereumAdapter(self._router, budget=budget, chain=self._chain)
        collector = ChainCollector(self._router, self._repo, self._settings, chain=self._chain)
        stream = StreamRef(self._chain, "collector")

        filled: list[int] = []
        failed = 0
        working_gaps = list(gaps)

        candidates: list[int] = []
        for g in reversed(working_gaps):
            for blk in range(g.last, g.first - 1, -1):
                candidates.append(blk)
                if len(candidates) >= self._max_blocks:
                    break
            if len(candidates) >= self._max_blocks:
                break

        for block_number in candidates:
            try:
                block = adapter.block_full(block_number)
            except (BudgetExhaustedError, NoEligibleProviderError) as exc:
                log.info("gap_backfill_stopped chain=%s reason=%s", self._chain, exc)
                break
            except READ_ERRORS as exc:
                failed += 1
                log.warning("gap_backfill_block_failed chain=%s block=%s error=%s", self._chain, block_number, exc)
                continue

            if block is None:
                failed += 1
                continue

            try:
                header, txs, source = block; collector.ingest_single_block(header, txs, source, adapter=adapter)
            except Exception as exc:  # noqa: BLE001
                log.warning("gap_backfill_persist_failed chain=%s block=%s error=%s", self._chain, block_number, exc)
                failed += 1
                continue

            self._store.record_range(
                stream,
                block_number,
                block_number,
                CoverageStatus.PROCESSED,
                decoder_version=COLLECTOR_VERSION,
                reason="recovered by low-priority gap backfill",
            )
            working_gaps = subtract_block(working_gaps, block_number)
            filled.append(block_number)

        save_recorded_gaps(self._repo, working_gaps, self._chain)
        remaining = len(working_gaps)
        status = "completed" if remaining == 0 and filled else ("partial" if filled else "idle")
        return GapBackfillResult(
            chain=self._chain,
            status=status,
            blocks_filled=len(filled),
            blocks_failed=failed,
            rpc_calls=budget.calls,
            remaining_gaps=remaining,
            spare_budget_ratio=round(spare_ratio, 4),
            filled_blocks=filled,
        )

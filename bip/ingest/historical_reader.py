"""On-demand historical retrieval layer (Phase 3).

Fetches older unstored blocks, transactions, or receipts on demand from archive-capable
providers, caches them transiently in raw_response_buffer (category='on_demand_cache',
configurable 24-72h TTL), and promotes them to canonical content-hashed evidence_blobs
ONLY when marked relevant by an analyst, investigation, or detector.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from bip.config.settings import Settings
from bip.contracts.blockchain import is_evm_chain
from bip.core.logging import get_logger
from bip.db.repository import Repository
from bip.router.router import CallBudget, ProviderRouter, RoutingFailedError
from bip.rpc.jsonrpc import RpcError
from bip.rpc.transport import TransportError
from bip.storage.historical_store import EvidenceStore, RawResponseBuffer

log = get_logger("bip.historical_reader")


@dataclass(slots=True)
class HistoricalReadResult:
    chain: str
    method: str
    item_ref: str
    payload: Any
    from_cache: bool
    provider_id: str | None
    buffer_id: int | None
    promoted_sha256: str | None = None


class HistoricalReader:
    """On-demand retrieval of unstored historical blockchain records with TTL cache & promotion."""

    def __init__(
        self,
        router: ProviderRouter,
        repo: Repository,
        settings: Settings,
    ) -> None:
        self._router = router
        self._repo = repo
        self._settings = settings
        self._buffer = RawResponseBuffer(repo, settings)
        self._evidence = EvidenceStore(repo)

    def _call_with_fallback(
        self,
        chain: str,
        method: str,
        params: list[Any],
        *,
        budget: CallBudget,
        prefer_archive: bool = True,
    ) -> tuple[Any, str]:
        eligible = list(self._router.eligible(chain, method))
        if prefer_archive:
            # Sort known archive providers first
            eligible.sort(key=lambda s: 0 if getattr(s, "archive", None) == "yes" else 1)
        last_exc: Exception | None = None
        for spec in eligible:
            try:
                out = self._router.call(chain, method, params, budget=budget, provider_id=spec.id)
                if out.result is not None:
                    return out.result, out.provider_id
            except (RpcError, TransportError, RoutingFailedError) as exc:
                last_exc = exc
                continue
        if last_exc is not None:
            raise last_exc
        raise RoutingFailedError(f"no provider returned data for {chain} {method}")

    def fetch_block(
        self,
        chain: str,
        position: int,
        *,
        full_transactions: bool = True,
        ttl_hours: int | None = None,
    ) -> HistoricalReadResult:
        method = "eth_getBlockByNumber" if is_evm_chain(chain) else "getBlock"
        item_ref = f"{position}:{'full' if full_transactions else 'hdr'}"
        cached = self._buffer.get_cached(chain, method, item_ref, category="on_demand_cache")
        if cached is not None:
            buf_id, payload = cached
            return HistoricalReadResult(
                chain=chain,
                method=method,
                item_ref=item_ref,
                payload=payload,
                from_cache=True,
                provider_id=None,
                buffer_id=buf_id,
            )
        budget = CallBudget.create(12, 25.0)
        params: list[Any] = (
            [hex(position), full_transactions]
            if is_evm_chain(chain)
            else [
                position,
                {
                    "encoding": "json",
                    "transactionDetails": "full" if full_transactions else "none",
                    "rewards": False,
                    "maxSupportedTransactionVersion": 0,
                },
            ]
        )
        payload, pid = self._call_with_fallback(chain, method, params, budget=budget)
        buf_id = self._buffer.put_raw(
            chain,
            pid,
            method,
            payload,
            category="on_demand_cache",
            position=position,
            item_ref=item_ref,
            ttl_hours=ttl_hours,
        )
        return HistoricalReadResult(
            chain=chain,
            method=method,
            item_ref=item_ref,
            payload=payload,
            from_cache=False,
            provider_id=pid,
            buffer_id=buf_id,
        )

    def fetch_transaction(
        self,
        chain: str,
        tx_id: str,
        *,
        ttl_hours: int | None = None,
    ) -> HistoricalReadResult:
        method = "eth_getTransactionByHash" if is_evm_chain(chain) else "getTransaction"
        cached = self._buffer.get_cached(chain, method, tx_id, category="on_demand_cache")
        if cached is not None:
            buf_id, payload = cached
            return HistoricalReadResult(
                chain=chain,
                method=method,
                item_ref=tx_id,
                payload=payload,
                from_cache=True,
                provider_id=None,
                buffer_id=buf_id,
            )
        budget = CallBudget.create(12, 25.0)
        params: list[Any] = (
            [tx_id]
            if is_evm_chain(chain)
            else [tx_id, {"encoding": "json", "maxSupportedTransactionVersion": 0, "commitment": "finalized"}]
        )
        payload, pid = self._call_with_fallback(chain, method, params, budget=budget)
        buf_id = self._buffer.put_raw(
            chain,
            pid,
            method,
            payload,
            category="on_demand_cache",
            item_ref=tx_id,
            ttl_hours=ttl_hours,
        )
        return HistoricalReadResult(
            chain=chain,
            method=method,
            item_ref=tx_id,
            payload=payload,
            from_cache=False,
            provider_id=pid,
            buffer_id=buf_id,
        )

    def fetch_receipt(
        self,
        tx_hash: str,
        *,
        ttl_hours: int | None = None,
        chain: str = "ethereum",
    ) -> HistoricalReadResult:
        method = "eth_getTransactionReceipt"
        cached = self._buffer.get_cached(chain, method, tx_hash, category="on_demand_cache")
        if cached is not None:
            buf_id, payload = cached
            return HistoricalReadResult(
                chain=chain,
                method=method,
                item_ref=tx_hash,
                payload=payload,
                from_cache=True,
                provider_id=None,
                buffer_id=buf_id,
            )
        budget = CallBudget.create(12, 25.0)
        payload, pid = self._call_with_fallback(chain, method, [tx_hash], budget=budget)
        buf_id = self._buffer.put_raw(
            chain,
            pid,
            method,
            payload,
            category="on_demand_cache",
            item_ref=tx_hash,
            ttl_hours=ttl_hours,
        )
        return HistoricalReadResult(
            chain=chain,
            method=method,
            item_ref=tx_hash,
            payload=payload,
            from_cache=False,
            provider_id=pid,
            buffer_id=buf_id,
        )

    def promote_if_relevant(
        self,
        read_result: HistoricalReadResult,
        *,
        kind: str,
        protected: bool = False,
        protection_reason: str | None = None,
    ) -> str | None:
        """Promote a transiently cached on-demand read into permanent canonical evidence_blobs."""
        if read_result.buffer_id is not None:
            sha = self._buffer.promote_to_evidence(
                read_result.buffer_id,
                kind=kind,
                protected=protected,
                protection_reason=protection_reason,
            )
            read_result.promoted_sha256 = sha
            return sha
        sha, _ = self._evidence.put_evidence(
            read_result.chain,
            kind,
            read_result.payload,
            protected=protected,
            protection_reason=protection_reason,
        )
        read_result.promoted_sha256 = sha
        return sha


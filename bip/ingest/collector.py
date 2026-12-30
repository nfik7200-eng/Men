"""Bounded Ethereum block collector: activity nobody asked about.

Wallet ingestion needs an address. Discovery needs the opposite, so this reads **full finalized
blocks** in order and keeps only what the detectors can use:

* contract creations (the receipt names the new contract),
* top-level native transfers of at least ``collector.min_native_value_eth``, and
* liquidity-pool creation events (Uniswap v2/v3-style factory logs, one ``eth_getLogs`` call per
  planned block range, no address filter), with the creating transaction stored as evidence.

Everything else in a block is counted and discarded: ordinary transactions are not stored.
Only blocks at or below the provider's ``finalized`` tag are read, so nothing it stores can be
reorganised away. Work per run is bounded by a block count, a receipt count, an RPC call budget
and a deadline. The cursor (last fully scanned block) lives in ``app_metadata`` and advances only
over blocks that were read completely, so an interrupted run resumes instead of skipping.

What this is **not**: it is not a chain index. It sees no ERC-20 transfer events, no internal
transfers, no liquidity or reserve changes, no holder data, only the two factory event layouts it
knows (a layout is not proof of a DEX), and it does not run for Solana. Those need an
event/stream source and are BLOCKED pending an owner decision on data source and cost (see
``CURRENT_STATE.md``). No raw block payloads are retained (disk constraint), so ``raw_ref`` is
empty for these rows.
"""

from __future__ import annotations

import json
from typing import Any

from bip.chains.common import ParseError
from bip.chains.ethereum import parse as eth
from bip.chains.ethereum.adapter import EthereumAdapter
from bip.config.settings import Settings
from bip.contracts.provenance import Finality
from bip.contracts.transactions import TxStatus
from bip.core.logging import get_logger
from bip.db.checkpoints import CheckpointStatus, CheckpointStore, CoverageStatus, StreamRef
from bip.db.errors import DatabaseError
from bip.db.observations import ObservationStore
from bip.db.repository import Repository
from bip.db.types import utcnow
from bip.ingest.ethereum_events import EventFeeds, persist_transaction
from bip.router.router import (
    BudgetExhaustedError,
    CallBudget,
    NoEligibleProviderError,
    ProviderRouter,
    RoutingFailedError,
)
from bip.rpc.jsonrpc import RpcError
from bip.rpc.transport import TransportError
from bip.security.secrets import redact_text
from bip.storage.historical_store import RelevanceIndex

log = get_logger("bip.collector")

CURSOR_KEY = "collector:ethereum:last_block"
LAST_RUN_KEY = "collector:ethereum:last_run"
COLLECTOR_VERSION = "3"

GAPS_KEY = "collector:ethereum:gaps"
ATTEMPTS_KEY = "collector:ethereum:attempts"
HASH_KEY = "collector:ethereum:last_block_hash"
MAX_GAPS_KEPT = 50
STREAM = StreamRef("ethereum", "collector")

NOT_COVERED = (
    "ordinary transactions below the value threshold (counted, not stored)",
    "ERC-721 transfers (counted, not stored) and internal transfers",
    "ERC-20 transfers of tokens without a known pool are counted per token, not stored",
    "v3-style pool reserves and liquidity (only v2-style Sync events are read)",
    "pools created by factories with an event layout other than Uniswap v2/v3-style",
    "blocks above the finalized tag",
    "other chains (Solana has its own collector)",
)


class ChainCollector:
    def __init__(
        self,
        router: ProviderRouter,
        repo: Repository,
        settings: Settings,
        *,
        chain: str = 'ethereum',
    ) -> None:
        self._chain = chain
        self._cursor_key = f'collector:{chain}:last_block'
        self._last_run_key = f'collector:{chain}:last_run'
        self._gaps_key = f'collector:{chain}:gaps'
        self._attempts_key = f'collector:{chain}:attempts'
        self._hash_key = f'collector:{chain}:last_block_hash'
        self._stream = StreamRef(chain, 'collector')
        self._router = router
        self._repo = repo
        self._store = ObservationStore(repo)
        self._cfg = settings.collector
        self._feeds = EventFeeds(repo, settings.collector, self._record_gap, chain=chain)
        self._checkpoints = CheckpointStore(repo)

    def ingest_single_block(
        self,
        header: eth.BlockHeader,
        txs: list[object],
        source: Any,
        *,
        adapter: EthereumAdapter | None = None,
    ) -> dict[str, int]:
        """Parse and selectively persist relevant transactions from one finalized block."""
        min_wei = self._cfg.min_native_value_eth * 10**18
        rel_idx = RelevanceIndex.load(self._repo, self._chain)
        m: dict[str, Any] = {
            "rejected": 0,
            "skipped_below_threshold": 0,
            "receipt_missing": 0,
            "contract_creations_stored": 0,
            "large_transfers_stored": 0,
            "relevant_entity_stored": 0,
        }
        wanted = self._wanted(txs, min_wei, m, relevance=rel_idx)
        stored = 0
        if adapter is not None:
            self._scan_block(adapter, header, source, wanted, m)
            stored = len(wanted) - m["receipt_missing"] - m["rejected"]
        else:
            self._store.store_block(
                chain=self._chain,
                block_hash=header.hash,
                block_number=header.number,
                slot=None,
                parent_hash=header.parent_hash,
                block_time=header.timestamp,
                tx_count=header.tx_count,
                finality=Finality.FINALIZED.value,
                provenance_json=eth.to_block_contract(
                    header, source, Finality.FINALIZED, chain=self._chain
                ).provenance.model_dump_json(),
            )
            for raw, _txh, _creation in wanted:
                try:
                    parsed = eth.parse_transaction(
                        raw,
                        None,
                        block_time=header.timestamp,
                        src=source,
                        finality=Finality.FINALIZED,
                        chain=self._chain,
                    )
                    if persist_transaction(self._repo, parsed):
                        stored += 1
                except Exception:  # noqa: BLE001
                    continue
        return {
            "transactions_seen": len(txs),
            "stored": max(0, stored),
            "discarded": max(0, len(txs) - len(wanted)),
        }

    def status(self) -> dict[str, Any]:
        raw = self._repo.get_meta(self._last_run_key)
        cursor = self._repo.get_meta(self._cursor_key)
        return {
            "version": COLLECTOR_VERSION,
            "chain": self._chain,
            "last_block_scanned": int(cursor) if cursor else None,
            "last_run": json.loads(raw) if raw else None,
            "coverage_gaps": json.loads(self._repo.get_meta(self._gaps_key) or "[]"),
            "limits": {
                "blocks_per_run": self._cfg.blocks_per_run,
                "max_lag_blocks": self._cfg.max_lag_blocks,
                "min_native_value_eth": self._cfg.min_native_value_eth,
                "max_receipts_per_run": self._cfg.max_receipts_per_run,
                "max_rpc_calls_per_run": self._cfg.max_rpc_calls_per_run,
                "run_deadline_s": self._cfg.run_deadline_s,
                "max_pools_per_run": self._cfg.max_pools_per_run,
                "max_new_tokens_per_run": self._cfg.max_new_tokens_per_run,
                "max_token_transfers_per_run": self._cfg.max_token_transfers_per_run,
                "max_reserve_updates_per_run": self._cfg.max_reserve_updates_per_run,
            },
            "not_covered": list(NOT_COVERED),
        }

    def run(self) -> dict[str, Any]:
        """Scan the next finalized blocks once; always returns a manifest, never raises."""
        cfg = self._cfg
        budget = CallBudget.create(cfg.max_rpc_calls_per_run, cfg.run_deadline_s)
        adapter = EthereumAdapter(self._router, budget=budget, chain=self._chain)  # no raw sink: disk constraint
        min_wei = cfg.min_native_value_eth * 10**18
        relevance_idx = RelevanceIndex.load(self._repo, self._chain)
        m: dict[str, Any] = {
            "status": "succeeded",
            "started_at": utcnow().isoformat(),
            "blocks_scanned": 0,
            "transactions_seen": 0,
            "contract_creations_stored": 0,
            "large_transfers_stored": 0,
            "skipped_below_threshold": 0,
            "skipped_over_receipt_cap": 0,
            "receipt_missing": 0,
            "rejected": 0,
            "blocks_given_up": 0,
            "pool_evidence_missing": 0,
            "feed_blocks_skipped": 0,
            "evidence_fetch_failed": 0,
            "tokens_not_tracked": 0,
            "continuity_mismatches": 0,
            "pool_events_found": 0,
            "pool_events_stored": 0,
            "pool_events_over_cap": 0,
            "pool_log_splits": 0,
            "token_logs_found": 0,
            "token_log_splits": 0,
            "token_logs_undecodable": 0,
            "tokens_seen": 0,
            "new_tokens": 0,
            "new_tokens_without_evidence_tx": 0,
            "nft_transfers_skipped": 0,
            "token_transfers_stored": 0,
            "token_transfers_over_cap": 0,
            "reserve_pools_watched": 0,
            "reserve_log_splits": 0,
            "reserve_updates_found": 0,
            "reserve_updates_stored": 0,
            "reserve_updates_over_cap": 0,
            "first_block": None,
            "last_block": None,
            "finalized_head": None,
            "lag_blocks": None,
            "gap_recorded": None,
            "message": "",
            "not_covered": list(NOT_COVERED),
        }
        receipts = 0
        headers: dict[int, eth.BlockHeader] = {}
        given_up: list[int] = []
        sources: dict[int, str] = {}
        stop: str | None = None
        error_category: str | None = None
        if self._checkpoints.is_paused(self._stream, "live"):
            m["status"] = "paused"
            m["message"] = "Live collection is paused by an operator; nothing was read."
            return self._finish(m, adapter, budget)
        self._checkpoints.start_run(self._stream, "live", decoder_version=COLLECTOR_VERSION)
        try:
            fin = adapter.finalized_block()
            if fin is None:
                m["status"] = "blocked"
                m["message"] = (
                    "No provider serves the finalized tag, so nothing is read: BIP does not "
                    "collect provisional blocks."
                )
                self._mark(CheckpointStatus.BLOCKED, "no_finalized_tag", m["message"], adapter)
                return self._finish(m, adapter, budget)
            finalized = fin[0].number
            m["finalized_head"] = finalized
            raw_cursor = self._repo.get_meta(self._cursor_key)
            fresh = max(0, finalized - cfg.blocks_per_run + 1)
            if raw_cursor is None:
                start = max(0, finalized - cfg.initial_lookback_blocks + 1)
                last_hash = None
            elif finalized - int(raw_cursor) > cfg.max_lag_blocks and fresh > int(raw_cursor) + 1:
                # Too far behind: jump to live head and record the skipped blocks as a coverage gap.
                start = fresh
                reason = "lag exceeded max_lag_blocks"
                self._checkpoints.skip_to(
                    self._stream, start - 1, decoder_version=COLLECTOR_VERSION, reason=reason
                )
                self._record_gap(int(raw_cursor) + 1, start - 1, reason, CoverageStatus.SKIPPED)
                self._repo.set_meta(self._cursor_key, str(start - 1))
                self._repo.set_meta(self._hash_key, "")
                m["gap_recorded"] = {
                    "from_block": int(raw_cursor) + 1,
                    "to_block": start - 1,
                    "reason": reason,
                }
                last_hash = None
            else:
                start = int(raw_cursor) + 1
                last_hash = self._repo.get_meta(self._hash_key)
            end = min(finalized, start + cfg.blocks_per_run - 1)
            if start > end:
                m["lag_blocks"] = finalized - int(raw_cursor or end)
                m["message"] = "Up to date with the finalized head."
                return self._finish(m, adapter, budget)
            attempts: dict[str, int] = json.loads(self._repo.get_meta(self._attempts_key) or "{}")
            limit = cfg.max_rpc_calls_per_run - cfg.feed_call_reserve
            for number in range(start, end + 1):
                if budget.calls >= limit:
                    stop = "Call budget kept for the event feeds; the rest resumes next run."
                    break
                try:
                    pair = adapter.block_full(number)
                    if pair is None:
                        stop = f"Block {number} not returned by the provider; stopped there."
                        error_category = "block_not_returned"
                        break
                    header, txs, src = pair
                    sources[number] = src.provider_id
                    wanted = self._wanted(txs, min_wei, m, relevance=relevance_idx)
                    if cfg.max_receipts_per_block > 0 and len(wanted) > cfg.max_receipts_per_block:
                        wanted.sort(key=lambda item: (not item[2], 0))
                        m['skipped_over_receipt_cap'] += len(wanted) - cfg.max_receipts_per_block
                        wanted = wanted[: cfg.max_receipts_per_block]
                    room = min(cfg.max_receipts_per_run - receipts, limit - budget.calls)
                    if len(wanted) > room and (headers or receipts):
                        stop = (
                            f"Block {number} needs more receipts than are left; resumes next run."
                        )
                        break
                    if len(wanted) > room:  # first block of a run: take what fits, record the rest
                        self._record_gap(
                            number,
                            number,
                            f"{len(wanted) - max(room, 0)} qualifying transaction(s) not stored "
                            "(receipt cap or call budget)",
                        )
                        m["skipped_over_receipt_cap"] += len(wanted) - max(room, 0)
                        wanted = wanted[: max(room, 0)]
                    receipts += self._scan_block(adapter, header, src, wanted, m)
                except BudgetExhaustedError:
                    raise
                except (RpcError, ParseError) as exc:
                    n = attempts.get(str(number), 0) + 1
                    attempts[str(number)] = n
                    self._repo.set_meta(self._attempts_key, json.dumps(attempts))
                    if n < cfg.max_block_attempts:
                        stop = (
                            f"Block {number} failed ({type(exc).__name__}); retried next run "
                            f"({n}/{cfg.max_block_attempts})."
                        )
                        error_category = "read_failed"
                        break
                    self._record_gap(
                        number, number, f"given up after {n} failed reads", CoverageStatus.FAILED
                    )
                    m["blocks_given_up"] += 1
                    given_up.append(number)
                    attempts.pop(str(number), None)
                    self._repo.set_meta(self._attempts_key, json.dumps(attempts))
                    headers.pop(number, None)
                    continue
                attempts.pop(str(number), None)
                if last_hash is not None and header.parent_hash != last_hash and number == start:
                    m["continuity_mismatches"] += 1
                if (
                    prev := headers.get(number - 1)
                ) is not None and header.parent_hash != prev.hash:
                    m["continuity_mismatches"] += 1
                last_hash = header.hash
                headers[number] = header
                m["blocks_scanned"] += 1
                m["first_block"] = m["first_block"] if m["first_block"] is not None else number
                m["last_block"] = number
                m["transactions_seen"] += len(txs)
            if stop is not None:
                m["status"] = "partial"
                m["message"] = stop
            self._advance(adapter, headers, given_up, m, sources)
        except BudgetExhaustedError as exc:
            m["status"] = "partial"
            m["message"] = f"Stopped early: {exc}. The unfinished range is retried next run."
            self._advance_after_failure(adapter, headers, given_up, m, sources)
        except NoEligibleProviderError as exc:
            m["status"] = "blocked"
            m["message"] = redact_text(f"No eligible provider: {exc}")[:300]
            error_category = "no_eligible_provider"
            self._advance_after_failure(adapter, headers, given_up, m, sources)
        except (RoutingFailedError, RpcError, TransportError, ParseError) as exc:
            m["status"] = "partial" if m["blocks_scanned"] else "failed"
            m["message"] = redact_text(f"{type(exc).__name__}: {exc}")[:300]
            error_category = "provider_unavailable"
            self._advance_after_failure(adapter, headers, given_up, m, sources)
        except Exception as exc:  # the manifest must always be written
            log.exception("collector run failed unexpectedly")
            m["status"] = "failed"
            m["message"] = f"unexpected {type(exc).__name__}"
            error_category = "internal_error"
        if error_category is not None:
            self._mark(
                CheckpointStatus.BLOCKED
                if error_category == "no_eligible_provider"
                else CheckpointStatus.STALLED,
                error_category,
                m["message"],
                adapter,
            )
        if not m["message"]:
            m["message"] = (
                f"Scanned {m['blocks_scanned']} finalized block(s): "
                f"{m['contract_creations_stored']} creation(s), "
                f"{m['large_transfers_stored']} large transfer(s), "
                f"{m['pool_events_stored']} new pool(s), {m['new_tokens']} new token(s), "
                f"{m['reserve_updates_stored']} reserve update(s)."
            )
        return self._finish(m, adapter, budget)

    def _finish(
        self, m: dict[str, Any], adapter: EthereumAdapter, budget: CallBudget
    ) -> dict[str, Any]:
        cur_after = self._repo.get_meta(self._cursor_key)
        if m.get("finalized_head") is not None and cur_after is not None:
            m["lag_blocks"] = max(0, int(m["finalized_head"]) - int(cur_after))
        m["rpc_calls"] = budget.calls
        m["providers"] = sorted(adapter.providers_used)
        m["finished_at"] = utcnow().isoformat()
        self._repo.set_meta(self._last_run_key, json.dumps(m))
        try:
            self._checkpoints.finish_run(self._stream, "live", head_seen=m.get("finalized_head"))
        except DatabaseError:
            log.warning("could not finish the collector checkpoint run")
        return m

    # ------------------------------------------------------------------------------ helpers

    def _mark(
        self, status: CheckpointStatus, category: str, detail: str, adapter: EthereumAdapter
    ) -> None:
        """Record a failed or blocked run on the live checkpoint; the cursor is not touched."""
        try:
            self._checkpoints.mark(
                self._stream,
                "live",
                status,
                decoder_version=COLLECTOR_VERSION,
                error_category=category,
                detail=detail,
                providers=adapter.providers_used,
            )
        except DatabaseError:
            log.warning("could not record the collector checkpoint status")

    def _record_gap(
        self,
        first: int,
        last: int,
        reason: str,
        status: CoverageStatus = CoverageStatus.INCOMPLETE,
    ) -> None:
        """Persist a range BIP knowingly did not store, so the manifest of a later run cannot
        make it look covered. ``failed`` means given up after repeated reads; ``incomplete``
        means read but not everything was stored (a cap or an oversized response)."""
        self._checkpoints.record_range(
            self._stream, first, last, status, decoder_version=COLLECTOR_VERSION, reason=reason
        )
        gaps: list[Any] = json.loads(self._repo.get_meta(self._gaps_key) or "[]")
        gaps.append(
            {"from_block": first, "to_block": last, "reason": reason, "at": utcnow().isoformat()}
        )
        self._repo.set_meta(self._gaps_key, json.dumps(gaps[-MAX_GAPS_KEPT:]))

    def _advance(
        self,
        adapter: EthereumAdapter,
        headers: dict[int, eth.BlockHeader],
        given_up: list[int],
        m: dict[str, Any],
        sources: dict[int, str] | None = None,
    ) -> None:
        """Run the event feeds over the blocks completed so far, then move the cursor.

        The cursor goes to the last block that was completed or given up (and recorded as a gap),
        never past a block that is still being retried.
        """
        if not headers and not given_up:
            return
        if headers:
            self._feeds.run(adapter, min(headers), max(headers), headers, m)
        new_cursor = max([*headers, *given_up])
        # BIP-owned checkpoint and coverage (v16): written only after the blocks' data and feeds
        # are committed, so a range is never recorded as processed before it is stored. They are
        # written before the legacy app_metadata cursor: a crash in between means a rescan (which
        # is idempotent), never a checkpoint that lags behind what was skipped.
        src = sources or {}
        with self._repo.transaction() as conn:
            for number in sorted(headers):
                self._checkpoints.record_range(
                    self._stream,
                    number,
                    number,
                    CoverageStatus.PROCESSED,
                    decoder_version=COLLECTOR_VERSION,
                    provider_id=src.get(number),
                    conn=conn,
                )
            self._checkpoints.commit_batch(
                self._stream,
                "live",
                from_pos=min([*headers, *given_up]),
                to_pos=new_cursor,
                decoder_version=COLLECTOR_VERSION,
                cursor_hash=headers[new_cursor].hash if new_cursor in headers else None,
                providers=adapter.providers_used,
                conn=conn,
            )
        self._repo.set_meta(self._cursor_key, str(new_cursor))
        if headers:
            self._repo.set_meta(self._hash_key, headers[max(headers)].hash)

    def _advance_after_failure(
        self,
        adapter: EthereumAdapter,
        headers: dict[int, eth.BlockHeader],
        given_up: list[int],
        m: dict[str, Any],
        sources: dict[int, str] | None = None,
    ) -> None:
        """A run-level failure after some blocks were stored: finish the feeds for them if the
        provider still answers; otherwise leave the cursor alone (a rescan is idempotent)."""
        try:
            self._advance(adapter, headers, given_up, m, sources)
        except (BudgetExhaustedError, NoEligibleProviderError, RoutingFailedError, RpcError):
            m["message"] += " Event feeds for blocks already stored did not finish; retried."
        except (TransportError, ParseError):
            m["message"] += " Event feeds for blocks already stored did not finish; retried."

    def wanted(self, txs: list[object], m: dict[str, Any]) -> list[tuple[object, str, bool]]:
        """Public for the backfill: the transactions of a block worth a receipt."""
        return self._wanted(txs, int(self._cfg.min_native_value_eth * 10**18), m, relevance=RelevanceIndex.load(self._repo, self._chain))

    def scan_block(
        self,
        adapter: EthereumAdapter,
        header: eth.BlockHeader,
        src: Any,
        wanted: list[tuple[object, str, bool]],
        m: dict[str, Any],
    ) -> int:
        """Public for the backfill: store one finalized block's wanted transactions (idempotent,
        no cursor). Returns the receipts used."""
        return self._scan_block(adapter, header, src, wanted, m)

    def _wanted(
        self,
        txs: list[object],
        min_wei: int,
        m: dict[str, Any],
        *,
        relevance: RelevanceIndex | None = None,
    ) -> list[tuple[object, str, bool]]:
        """Transactions worth a receipt: watched/relevant entities, creations, or >= threshold."""
        out: list[tuple[object, str, bool]] = []
        for raw in txs:
            try:
                t = eth.obj(raw, "tx")
                creation = t.get("to") is None
                value = eth.quantity(t.get("value"), "tx.value")
                txh = eth.hash32(t.get("hash"), "tx.hash")
            except ParseError:
                m["rejected"] += 1
                continue
            rel_reason = (
                relevance.match_reason([t.get("from"), t.get("to")])
                if relevance is not None
                else None
            )
            if rel_reason is None and not creation and value < min_wei:
                m["skipped_below_threshold"] += 1
                continue
            if rel_reason is not None and not creation and value < min_wei:
                m["relevant_entity_stored"] = int(m.get("relevant_entity_stored", 0)) + 1
            out.append((raw, txh, creation))
        return out

    def _scan_block(
        self,
        adapter: EthereumAdapter,
        header: eth.BlockHeader,
        src: Any,
        wanted: list[tuple[object, str, bool]],
        m: dict[str, Any],
    ) -> int:
        """Store one block and its wanted transactions; return receipts fetched.

        A transaction lost here (no receipt, unparseable, hash mismatch) is counted in the
        manifest and recorded as a gap for the block.
        """
        self._store.store_block(
            chain=self._chain,
            block_hash=header.hash,
            block_number=header.number,
            slot=None,
            parent_hash=header.parent_hash,
            block_time=header.timestamp,
            tx_count=header.tx_count,
            finality=Finality.FINALIZED.value,
            provenance_json=eth.to_block_contract(
                header, src, Finality.FINALIZED, chain=self._chain
            ).provenance.model_dump_json(),
        )
        lost = 0
        for raw, txh, creation in wanted:
            receipt, rsrc = adapter.receipt(txh)
            if receipt is None:
                m["receipt_missing"] += 1
                lost += 1
                continue
            try:
                parsed = eth.parse_transaction(
                    raw,
                    receipt,
                    block_time=header.timestamp,
                    src=rsrc,
                    finality=Finality.FINALIZED,
                    chain=self._chain,
                )
            except ParseError:
                m["rejected"] += 1
                lost += 1
                continue
            if parsed.tx.block_hash != header.hash:
                m["rejected"] += 1  # receipt/tx disagree with the block just read
                lost += 1
                continue
            tx = parsed.tx
            persist_transaction(self._repo, parsed)
            if creation:
                if tx.created_contract is not None and tx.status is not TxStatus.FAILED:
                    m["contract_creations_stored"] += 1
                continue
            native = eth.native_transfer(parsed)
            if native is not None and self._repo.store_transfer(
                native,
                extras={
                    "observation_kind": "native_tx_value",
                    "block_time": header.timestamp,
                    "raw_ref": None,
                },
            ):
                m["large_transfers_stored"] += 1
        if lost:
            self._record_gap(
                header.number,
                header.number,
                f"{lost} qualifying transaction(s) could not be stored",
            )
        return len(wanted)

"""Tests for Phase 0 (gap_backfill fixes), Phase 1 (v29 schema & watchlist-aware persistence),
and Phase 3 (canonical evidence dedup, TTL raw buffer, budgets, protection guards, HistoricalReader).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import insert, select

from bip.chains.common import SourceInfo
from bip.chains.ethereum import parse as eth
from bip.config.settings import HistoricalSettings, Settings
from bip.db import schema
from bip.db.checkpoints import CheckpointStore, CoverageStatus, StreamRef
from bip.db.engine import create_db_engine, migrate
from bip.db.repository import Repository
from bip.db.types import utcnow
from bip.discovery.service import DiscoveryService
from bip.ingest.collector import ChainCollector
from bip.ingest.gap_backfill import GapRange, load_recorded_gaps, save_recorded_gaps
from bip.ingest.historical_reader import HistoricalReader
from bip.storage.historical_store import (
    EvidenceStore,
    RawResponseBuffer,
    RelevanceIndex,
    StorageBudgetManager,
    canonical_sha256,
)


def _make_repo(tmp_path: Path, **hist_overrides: Any) -> tuple[Settings, Repository]:
    cfg = Settings(
        data_root=tmp_path / "data",
        historical=HistoricalSettings(**hist_overrides),
    )
    eng = create_db_engine(cfg)
    assert migrate(eng) == schema.SCHEMA_VERSION  # was pinned to 29; follows additive migrations
    return cfg, Repository(eng)


def test_gap_backfill_loads_collector_keys_and_checkpoint_ranges(tmp_path: Path) -> None:
    _cfg, repo = _make_repo(tmp_path)
    # Collector writes from_block/to_block; legacy writes first/last; Solana writes from_slot/to_slot
    repo.set_meta(
        "collector:ethereum:gaps",
        json.dumps(
            [
                {"from_block": 100, "to_block": 105, "reason": "lag"},
                {"first": 106, "last": 110, "reason": "lag"},
            ]
        ),
    )
    store = CheckpointStore(repo)
    store.record_range(
        StreamRef("ethereum", "collector"),
        200,
        210,
        CoverageStatus.SKIPPED,
        decoder_version="3",
        reason="checkpoint gap",
    )
    gaps = load_recorded_gaps(repo, "ethereum")
    assert gaps == [GapRange(100, 110, "lag"), GapRange(200, 210, "checkpoint gap")]


def test_watchlist_aware_eth_collector_retains_small_watched_tx(tmp_path: Path) -> None:
    cfg, repo = _make_repo(tmp_path)
    watched_addr = "0x1111111111111111111111111111111111111111"
    other_a = "0x2222222222222222222222222222222222222222"
    other_b = "0x3333333333333333333333333333333333333333"

    wl_id = repo.create_watchlist("watched-test", "test").id
    repo.add_watchlist_entry(wl_id, "ethereum", watched_addr, note="VIP")

    header = eth.BlockHeader(
        number=500,
        hash="0x" + "aa" * 32,
        parent_hash="0x" + "bb" * 32,
        timestamp=datetime(2026, 12, 24, 12, 0, tzinfo=UTC),
        tx_count=2,
    )
    src = SourceInfo("ankr-eth", "eth_getBlockByNumber", utcnow(), None)
    tx_watched = {
        "hash": "0x" + "11" * 32,
        "blockHash": header.hash,
        "blockNumber": hex(500),
        "from": watched_addr,
        "to": other_a,
        "value": hex(10**15),  # 0.001 ETH — well below 10 ETH threshold!
        "gas": hex(21000),
        "gasPrice": hex(10**9),
        "nonce": hex(1),
        "input": "0x",
    }
    tx_noise = {
        "hash": "0x" + "22" * 32,
        "blockHash": header.hash,
        "blockNumber": hex(500),
        "from": other_a,
        "to": other_b,
        "value": hex(10**15),
        "gas": hex(21000),
        "gasPrice": hex(10**9),
        "nonce": hex(2),
        "input": "0x",
    }

    collector = ChainCollector(None, repo, cfg, chain="ethereum")  # type: ignore[arg-type]
    res = collector.ingest_single_block(header, [tx_watched, tx_noise], src)
    assert res["transactions_seen"] == 2
    assert res["stored"] == 1
    assert res["discarded"] == 1
    with repo.transaction() as conn:
        tx_ids = [r[0] for r in conn.execute(select(schema.transactions.c.tx_id)).fetchall()]
    assert tx_ids == ["0x" + "11" * 32]


def test_canonical_evidence_dedup_across_providers(tmp_path: Path) -> None:
    _cfg, repo = _make_repo(tmp_path)
    ev = EvidenceStore(repo)
    p1 = {"jsonrpc": "2.0", "id": 1, "provider_id": "ankr-eth", "result": {"b": 2, "a": 1}}
    p2 = {"jsonrpc": "2.0", "id": 99, "provider_id": "alchemy-eth", "result": {"a": 1, "b": 2}}
    sha1, created1 = ev.put_evidence("ethereum", "tx", p1)
    sha2, created2 = ev.put_evidence("ethereum", "tx", p2, protected=True, protection_reason="watched_entity")
    assert sha1 == sha2
    assert created1 is True
    assert created2 is False
    assert ev.get_evidence(sha1) == {"a": 1, "b": 2}
    assert ev.is_protected("evidence_blobs", sha1) is True


def test_storage_budget_eviction_and_hard_protection_guard(tmp_path: Path) -> None:
    # Very small evidence budget (100 bytes) to trigger protection pause
    cfg, repo = _make_repo(tmp_path, evidence_budget_bytes=100, raw_buffer_budget_bytes=200)
    ev = EvidenceStore(repo)
    buf = RawResponseBuffer(repo, cfg)
    mgr = StorageBudgetManager(repo, cfg)

    # Put an expired raw_buffer entry and a protected large evidence blob
    big_payload = {"data": "x" * 1000, "extra": list(range(50))}
    sha, _ = ev.put_evidence(
        "ethereum", "tx_evidence", big_payload, protected=True, protection_reason="watched_entity"
    )
    buf_id = buf.put_raw("ethereum", "ankr-eth", "eth_getBlockByNumber", {"blk": 1}, ttl_hours=1)
    # Force expiry on raw_buffer row
    with repo.transaction() as conn:
        conn.execute(
            schema.raw_response_buffer.update()
            .where(schema.raw_response_buffer.c.id == buf_id)
            .values(expires_at=utcnow() - timedelta(hours=2))
        )

    res = mgr.enforce_budgets()
    # Expired raw buffer was evicted, but protected evidence was NOT deleted -> paused + alert!
    assert res.evicted_raw_buffer == 1
    assert res.evicted_evidence == 0
    assert res.paused is True
    assert res.alert is not None
    assert ev.get_evidence(sha) == big_payload


def test_historical_reader_caches_and_promotes(tmp_path: Path) -> None:
    cfg, repo = _make_repo(tmp_path)
    calls: list[str] = []

    class _FakeSpec:
        id = "ankr-eth"
        archive = "yes"

    class _FakeOutcome:
        provider_id = "ankr-eth"
        result = {"hash": "0xabc", "number": "0x10"}

    class _FakeRouter:
        def eligible(self, chain: str, method: str) -> list[Any]:
            return [_FakeSpec()]

        def call(self, chain: str, method: str, params: list[Any], **kw: Any) -> Any:
            calls.append(method)
            return _FakeOutcome()

    reader = HistoricalReader(_FakeRouter(), repo, cfg)  # type: ignore[arg-type]
    r1 = reader.fetch_block("ethereum", 16)
    assert r1.from_cache is False
    assert len(calls) == 1

    r2 = reader.fetch_block("ethereum", 16)
    assert r2.from_cache is True
    assert len(calls) == 1  # served from on_demand_cache

    sha = reader.promote_if_relevant(r2, kind="block", protected=True, protection_reason="confirmed_finding")
    assert sha is not None
    assert EvidenceStore(repo).get_evidence(sha) == {"hash": "0xabc", "number": "0x10"}


def test_signal_prune_keeps_watched_and_protected_prunes_unprotected(tmp_path: Path) -> None:
    cfg, repo = _make_repo(tmp_path)
    watched_addr = "0xaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
    unwatched_addr = "0xbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
    audit_addr = "0xcccccccccccccccccccccccccccccccccccccccc"

    wl_id = repo.create_watchlist("w1", "test").id
    repo.add_watchlist_entry(wl_id, "ethereum", watched_addr, note="Protected")

    old_ts = utcnow() - timedelta(days=120)
    with repo.transaction() as conn:
        for key, ref in [
            ("sig-watched", watched_addr),
            ("sig-unwatched", unwatched_addr),
            ("sig-audit", audit_addr),
        ]:
            conn.execute(
                insert(schema.signals).values(
                    signal_key=key,
                    detector_id="det1",
                    detector_version="1",
                    family="flow",
                    chain="ethereum",
                    subject_kind="wallet",
                    subject_ref=ref,
                    title=key,
                    severity="medium",
                    confidence=0.8,
                    score=0.8,
                    status="dismissed",
                    explanation_json="{}",
                    evidence_json="{}",
                    coverage_json="{}",
                    observed_at=old_ts,
                    first_seen_at=old_ts,
                    last_seen_at=old_ts,
                    occurrences=1,
                )
            )

    EvidenceStore(repo).protect_record("signals", "sig-audit", "audit_record", detail="required audit")
    disc = DiscoveryService(repo, cfg)
    res = disc.prune(older_than_days=90)
    assert res["signals_deleted"] == 1
    assert res["signals_protected"] == 2
    with repo.transaction() as conn:
        remaining = {r[0] for r in conn.execute(select(schema.signals.c.signal_key)).fetchall()}
    assert remaining == {"sig-watched", "sig-audit"}


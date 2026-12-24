"""Comprehensive unit & integration tests for the Men/BIP upgrade package (Pillars 1-4)."""

from __future__ import annotations

import json
import struct
import threading
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from bip.api.app import create_app
from bip.chains.identity import identity_matches
from bip.chains.solana import parse as sol_parse
from bip.chains.solana import programs as sol_programs
from bip.config.settings import Settings
_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
def b58encode(data: bytes) -> str:
    n = int.from_bytes(data, "big")
    out = []
    while n:
        n, r = divmod(n, 58)
        out.append(_B58[r])
    for b in data:
        if b == 0: out.append("1")
        else: break
    return "".join(reversed(out))
from bip.contracts.transfers import TokenStandard
from bip.db.checkpoints import CheckpointStore, CoverageStatus, StreamRef
from bip.db.engine import create_db_engine, migrate
from bip.db.repository import Repository
from bip.discovery.notify import AlertMessage, DeliveryOutcome
from bip.discovery.outbound_hooks import EmailAlertChannel, ProactiveAlertRouter, WebhookChannel
from bip.ingest.gap_backfill import (
    GapRange,
    LowPriorityGapBackfill,
    load_recorded_gaps,
    save_recorded_gaps,
    subtract_block,
)
from bip.intel.dataset import TransferRow, TxRow, WalletDataset
from bip.ml.live_classifier import (
    EXTENDED_FEATURE_NAMES,
    KNOWN_BRIDGE_TARGETS,
    KNOWN_DEX_TARGETS,
    KNOWN_GOVERNANCE_TARGETS,
    KNOWN_STABLECOIN_ASSETS,
    UNKNOWN_CATEGORY,
    LiveRetrainingPipeline,
    TrainingFeedback,
    ValidationGateConfig,
    extract_extended_features,
)
from bip.ops.jobs import build_jobs
from bip.providers.registry import default_registry
from bip.research.catalyst_brief import (
    CatalystBriefPipeline,
    CatalystEvent,
    OnChainSignalRef,
)
from bip.research.llm import LLMError, LLMStatus
from bip.rpc.free_pool import FreeRpcPool, FreeRpcPoolError, RateLimitOrBudgetError
from bip.sources.free_data import FreeDataHub


# ===================================================================== Pillar 1: /healthz & Gap Backfill


def test_healthz_is_unauthenticated_while_system_health_requires_auth(tmp_path: Path) -> None:
    cfg = Settings(
        data_root=tmp_path,
        auth={"mode": "required"},
    )
    app = create_app(cfg)
    with TestClient(app) as client:
        r = client.get("/healthz")
        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "ok"
        assert body["service"] == "bip-api"
        assert "uptime_seconds" in body
        r_sys = client.get("/api/v1/system/health")
        assert r_sys.status_code == 401


def test_gap_range_subtraction_and_coalescing(tmp_path: Path) -> None:
    cfg = Settings(data_root=tmp_path / "gap")
    eng = create_db_engine(cfg)
    migrate(eng)
    repo = Repository(eng)
    save_recorded_gaps(repo, [GapRange(100, 105, "lag"), GapRange(106, 110, "lag")])
    gaps = load_recorded_gaps(repo)
    assert gaps == [GapRange(100, 110, 'lag')]
    split = subtract_block(gaps, 105)
    assert split == [GapRange(100, 104, 'lag'), GapRange(106, 110, 'lag')]


def test_low_priority_gap_backfill_defers_when_live_running_or_low_budget(tmp_path: Path) -> None:
    cfg = Settings(data_root=tmp_path / "gb")
    eng = create_db_engine(cfg)
    migrate(eng)
    repo = Repository(eng)
    save_recorded_gaps(repo, [GapRange(500, 502, "jump")])
    
    class _FakeSpec:
        id = "fake-eth"
        daily_call_limit = 100

    class _FakeRouter:
        def __init__(self, used: int) -> None:
            self._used = used
        def eligible(self, chain: str, method: str) -> list[Any]:
            return [_FakeSpec()]
        def view(self, pid: str) -> dict[str, Any]:
            return {"calls_today": self._used}

    # 1. Defers when live collector is running
    cp_store = CheckpointStore(repo)
    cp_store.start_run(StreamRef("ethereum", "collector"), "live", decoder_version="3")
    worker = LowPriorityGapBackfill(_FakeRouter(10), repo, cfg)  # type: ignore[arg-type]
    res_live = worker.run()
    assert res_live.status == "deferred_live_running"

    # 2. Defers when spare budget ratio < 0.25 (90/100 used => 0.10 spare)
    cp_store.finish_run(StreamRef("ethereum", "collector"), "live", head_seen=600)
    worker_low = LowPriorityGapBackfill(_FakeRouter(90), repo, cfg, min_spare_budget_ratio=0.25)  # type: ignore[arg-type]
    res_low = worker_low.run()
    assert res_low.status == "deferred_low_budget"
    assert res_low.spare_budget_ratio == pytest.approx(0.1)


# ===================================================================== Pillar 2: Free RPC Pool, Free Data Hub, Token-2022


def test_free_rpc_pool_failover_circuit_breaker_cache_and_coalescing() -> None:
    calls: list[str] = []
    tripped: list[tuple[str, str]] = []
    now = [100.0]

    def transport(url: str, payload: dict[str, Any], timeout_s: float) -> dict[str, Any]:
        calls.append(url)
        if "bad" in url:
            raise RateLimitOrBudgetError("HTTP 429")
        return {"jsonrpc": "2.0", "id": payload["id"], "result": "0x1"}

    pool = FreeRpcPool(
        {"ethereum": (("bad-rpc", "https://bad.local", 4.0), ("good-rpc", "https://good.local", 4.0))},
        transport=transport,
        failure_threshold=1,
        circuit_cooldown_s=30.0,
        clock=lambda: now[0],
        on_circuit_open=lambda chain, pid, err: tripped.append((chain, pid)),
    )
    res1, pid1 = pool.call("ethereum", "eth_chainId", [])
    assert res1 == "0x1"
    assert pid1 == "good-rpc"
    assert ("ethereum", "bad-rpc") in tripped

    # Second call hits TTL cache (zero extra transport calls)
    before = len(calls)
    res2, pid2 = pool.call("ethereum", "eth_chainId", [])
    assert res2 == "0x1" and pid2 == "good-rpc"
    assert len(calls) == before
    assert pool.health_snapshot("ethereum")["cache_hits"] == 1

    # Coalescing concurrent identical uncached calls
    gate = threading.Event()
    slow_calls = [0]
    def slow_transport(url: str, payload: dict[str, Any], timeout_s: float) -> dict[str, Any]:
        slow_calls[0] += 1
        gate.wait(timeout=2.0)
        return {"jsonrpc": "2.0", "id": payload["id"], "result": "0x123"}

    pool2 = FreeRpcPool(
        {"base": (("base-1", "https://base.local", 4.0),)},
        transport=slow_transport,
        cache_ttls={},
    )
    out: list[str] = []
    def worker() -> None:
        v, _ = pool2.call("base", "eth_blockNumber", [])
        out.append(v)
    t1, t2 = threading.Thread(target=worker), threading.Thread(target=worker)
    t1.start(); t2.start()
    time.sleep(0.05)
    gate.set()
    t1.join(); t2.join()
    assert out == ["0x123", "0x123"]
    assert slow_calls[0] == 1
    assert pool2.health_snapshot("base")["coalesced_hits"] == 1


def test_free_data_hub_adapters_and_caching() -> None:
    hits: list[str] = []
    atom_xml = '''<?xml version="1.0" encoding="UTF-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <title>Releases</title>
      <entry>
        <id>tag:github.com,2008:Repository/1/v2.1.0</id>
        <title>v2.1.0 Security &amp; Gas Upgrade</title>
        <link href="https://github.com/org/repo/releases/tag/v2.1.0"/>
        <updated>2026-12-23T12:00:00Z</updated>
      </entry>
    </feed>'''

    def mock_fetch(method: str, url: str, body: dict[str, Any] | None, timeout_s: float) -> tuple[int, str, dict[str, str]]:
        hits.append(url)
        if "api.llama.fi/protocols" in url:
            return 200, json.dumps([{"name": "Aave", "slug": "aave", "tvl": 12000000000, "chains": ["Ethereum", "Base"]}]), {}
        if "coins.llama.fi/prices/current" in url:
            return 200, json.dumps({"coins": {"coingecko:ethereum": {"price": 3500.0, "symbol": "ETH"}}}), {}
        if "yields.llama.fi/pools" in url:
            return 200, json.dumps({"data": [{"pool": "p1", "project": "aave-v3", "chain": "Base", "symbol": "USDC", "tvlUsd": 5e7, "apy": 4.2}]}), {}
        if "stablecoins.llama.fi/stablecoins" in url:
            return 200, json.dumps({"peggedAssets": [{"name": "USD Coin", "symbol": "USDC", "pegType": "peggedUSD", "price": 1.0, "circulating": {"peggedUSD": 4e10}}]}), {}
        if "api.dexscreener.com" in url:
            return 200, json.dumps({"pairs": [{"chainId": "base", "dexId": "uniswap", "pairAddress": "0xpair", "baseToken": {"symbol": "WETH"}, "quoteToken": {"symbol": "USDC"}, "priceUsd": "3500", "liquidity": {"usd": 9e6}, "volume": {"h24": 2e7}}]}), {}
        if "api.geckoterminal.com" in url:
            return 200, json.dumps({"data": [{"id": "eth_0x1", "attributes": {"name": "WETH/USDC", "address": "0x1", "reserve_in_usd": "5000000", "volume_usd": {"h24": "1200000"}}}]}), {}
        if "api.alternative.me/fng" in url:
            return 200, json.dumps({"data": [{"value": "68", "value_classification": "Greed", "timestamp": "1766448000"}]}), {}
        if "hub.snapshot.org/graphql" in url:
            return 200, json.dumps({"data": {"proposals": [{"id": "prop1", "title": "Enable Base Gauge", "state": "active", "votes": 142, "scores_total": 50000, "space": {"id": "aave.eth", "name": "Aave"}}]}}), {}
        if "releases.atom" in url:
            return 200, atom_xml, {}
        return 404, "not found", {}

    hub = FreeDataHub(fetcher=mock_fetch)
    assert hub.get_defillama_protocols(limit=5)[0]["name"] == "Aave"
    assert hub.get_defillama_prices(["coingecko:ethereum"])["coingecko:ethereum"]["price"] == 3500.0
    assert hub.get_defillama_yields(chain="base")[0]["project"] == "aave-v3"
    assert hub.get_defillama_stablecoins()[0]["symbol"] == "USDC"
    assert hub.get_dexscreener_token("0xabc")[0]["dex_id"] == "uniswap"
    assert hub.get_geckoterminal_trending("eth")[0]["name"] == "WETH/USDC"
    assert hub.get_fear_greed(limit=1)[0]["classification"] == "Greed"
    assert hub.get_snapshot_proposals(["aave.eth"])[0]["title"] == "Enable Base Gauge"
    assert "v2.1.0" in hub.get_github_releases("org", "repo")[0]["title"]

    # Verify TTL cache serves second Fear & Greed request without refetch
    before = len(hits)
    hub.get_fear_greed(limit=1)
    assert len(hits) == before
    assert hub.stats()["cache_hits"] >= 1


def test_solana_classic_spl_and_canonical_token_2022_supported() -> None:
    assert sol_programs.TOKEN_PROGRAM == "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
    assert sol_programs.TOKEN_2022_PROGRAM == "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
    assert sol_parse.TOKEN_2022_PROGRAM == "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"
    assert sol_parse._TOKEN_PROGRAMS[sol_parse.TOKEN_PROGRAM] is TokenStandard.SPL_TOKEN
    assert sol_parse._TOKEN_PROGRAMS[sol_parse.TOKEN_2022_PROGRAM] is TokenStandard.SPL_TOKEN_2022

    mint = b58encode(bytes([7] * 32))
    data = b58encode(bytes([20, 6]) + bytes([1] * 32))
    tx_t22 = {
        "transaction": {
            "message": {
                "accountKeys": [mint, sol_programs.TOKEN_2022_PROGRAM],
                "instructions": [{"programIdIndex": 1, "accounts": [0], "data": data}],
            }
        },
        "meta": {"err": None, "innerInstructions": []},
    }
    found = sol_programs.decode_discoveries(tx_t22)
    assert len(found) == 1
    assert found[0].kind == "mint" and found[0].ref == mint
    assert found[0].detail["token_program"] == "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"


# ===================================================================== Pillar 3: Multi-Chain, Ollama Catalyst Briefs & Proactive Alerts


def test_multichain_evm_identity_and_registry() -> None:
    assert identity_matches("ethereum", "0x1")
    assert identity_matches("base", "0x2105")
    assert identity_matches("arbitrum", "0xa4b1")
    assert identity_matches("bnb", "0x38")
    assert not identity_matches("base", "0x1")
    reg = default_registry()
    for chain in ("ethereum", "base", "arbitrum", "bnb"):
        assert len(reg.rpc_providers(chain)) >= 2


def test_catalyst_brief_with_ollama_and_fallback() -> None:
    class _FakeLLM:
        def __init__(self, fail: bool = False) -> None:
            self._fail = fail
        def status(self) -> LLMStatus:
            return LLMStatus(provider="ollama", model="qwen2.5:7b", available=True, reason="ok")
        def generate(self, system: str, prompt: str) -> str:
            if self._fail:
                raise LLMError("ollama busy")
            return "Ollama brief: Aave Base liquidity surge aligns with Enable Base Gauge proposal."

    hub = FreeDataHub(fetcher=lambda m, u, b, t: (404, '{}', {}))
    signals = [
        OnChainSignalRef(signal_id=42, chain="base", title="Aave Base liquidity anomaly", score=0.91, confidence=0.85, subject_ref="0xpool")
    ]
    catalysts = [
        CatalystEvent(source="snapshot_governance", title="Enable Aave Base Gauge", subject="Aave")
    ]

    pipe_ok = CatalystBriefPipeline(hub, _FakeLLM(fail=False))
    brief_ok = pipe_ok.generate_brief(signals, extra_catalysts=catalysts)
    assert not brief_ok.used_fallback
    assert brief_ok.model_used == "qwen2.5:7b"
    assert len(brief_ok.correlated_leads) == 1
    assert "Ollama brief" in brief_ok.summary

    pipe_fb = CatalystBriefPipeline(hub, _FakeLLM(fail=True))
    brief_fb = pipe_fb.generate_brief(signals, extra_catalysts=catalysts)
    assert brief_fb.used_fallback
    assert brief_fb.model_used == "deterministic-template"
    assert "Signal #42" in brief_fb.summary


def test_proactive_alert_hooks_dedupe_and_rate_limit() -> None:
    sent_webhooks: list[dict[str, Any]] = []
    wh = WebhookChannel(
        "https://hooks.example.test/bip",
        poster=lambda url, payload, headers, timeout: (sent_webhooks.append(payload) or (200, 'ok')),
    )
    now = [1000.0]
    router = ProactiveAlertRouter([wh], dedupe_ttl_s=300.0, max_per_minute=2, clock=lambda: now[0])
    r1 = router.notify_provider_circuit_break(chain="ethereum", provider_id="llamarpc-eth", reason="HTTP 429")
    assert not r1.deduplicated and r1.outcomes["webhook"] == "delivered"
    # Duplicate within TTL is suppressed
    r2 = router.notify_provider_circuit_break(chain="ethereum", provider_id="llamarpc-eth", reason="HTTP 429")
    assert r2.deduplicated
    # Second distinct alert delivers; third within 60s hits per-minute rate limit
    r3 = router.notify_watched_wallet_move(chain="base", address="0x1234567890abcdef", summary="moved 500 ETH")
    assert r3.outcomes["webhook"] == "delivered"
    r4 = router.notify_high_confidence_alert(alert_key="alert:9", signal_id=99, severity="high", title="Whale spike")
    assert "webhook" in r4.rate_limited_channels
    assert len(sent_webhooks) == 2

    # SMTP channel mock verification
    sent_emails: list[Any] = []
    class _FakeSMTP:
        def __enter__(self) -> _FakeSMTP: return self
        def __exit__(self, *a: Any) -> None: pass
        def starttls(self) -> None: pass
        def send_message(self, msg: Any) -> None: sent_emails.append(msg)
    em = EmailAlertChannel(
        smtp_host="smtp.local", sender="bip@local", recipient="ops@local",
        smtp_factory=lambda h, p, t: _FakeSMTP(),
    )
    out = em.send(AlertMessage(alert_key="alert:1", signal_id=2, severity="high", title="Test"))
    assert out == DeliveryOutcome("delivered") and len(sent_emails) == 1


# ===================================================================== Pillar 4: ML Extended Features, Explanations, Live Retraining & Rollback


def test_ml_extended_features_extraction() -> None:
    now = datetime(2026, 12, 23, 12, 0, tzinfo=UTC)
    dex = next(iter(KNOWN_DEX_TARGETS))
    bridge = next(iter(KNOWN_BRIDGE_TARGETS))
    gov = next(iter(KNOWN_GOVERNANCE_TARGETS))
    usdc = next(iter(KNOWN_STABLECOIN_ASSETS))
    txs = [
        TxRow(tx_id="0x1", block_number=1, slot=None, block_hash="0xb1", block_time=now - timedelta(days=10), from_address="0xme", to_address=dex, status="succeeded", parse_status="complete", finality="finalized", program_ids=(), provider="p", verification="verified", value_raw=0, fee_raw=0, created_contract=None, instruction_count=1, unknown_instruction_count=0),
        TxRow(tx_id="0x2", block_number=2, slot=None, block_hash="0xb2", block_time=now - timedelta(days=5), from_address="0xme", to_address=bridge, status="succeeded", parse_status="complete", finality="finalized", program_ids=(), provider="p", verification="verified", value_raw=0, fee_raw=0, created_contract=None, instruction_count=1, unknown_instruction_count=0),
        TxRow(tx_id="0x3", block_number=3, slot=None, block_hash="0xb3", block_time=now - timedelta(days=1), from_address="0xme", to_address=gov, status="succeeded", parse_status="complete", finality="finalized", program_ids=(), provider="p", verification="verified", value_raw=0, fee_raw=0, created_contract=None, instruction_count=1, unknown_instruction_count=0),
    ]
    trs = [
        TransferRow(tx_id="0x1", event_key="e1", kind="token", standard="erc20", asset=usdc, from_address="0xcp1", to_address="0xme", amount_raw=1000, decimals=6, block_time=now - timedelta(days=10), position=1, direction="in", counterparty="0xcp1", verification="verified", provider="p", counterparty_owner=None),
        TransferRow(tx_id="0x2", event_key="e2", kind="token", standard="erc20", asset=usdc, from_address="0xcp2", to_address="0xme", amount_raw=2000, decimals=6, block_time=now - timedelta(days=5), position=2, direction="in", counterparty="0xcp2", verification="verified", provider="p", counterparty_owner=None),
        TransferRow(tx_id="0x3", event_key="e3", kind="native", standard="native", asset="ETH", from_address="0xme", to_address="0xcp3", amount_raw=500, decimals=18, block_time=now - timedelta(days=1), position=3, direction="out", counterparty="0xcp3", verification="verified", provider="p", counterparty_owner=None),
    ]
    ds = WalletDataset(chain="ethereum", address="0xme", owned_accounts=frozenset({"0xme"}), transactions=txs, transfers=trs, balance_changes=[], truncated=False, runs=1, last_run_at=now, cursor=None)
    fv = extract_extended_features(ds, now, multi_chain_count=3)
    assert set(EXTENDED_FEATURE_NAMES).issubset(set(fv.keys()))
    assert fv["dex_interaction_ratio"] == pytest.approx(1 / 3, abs=1e-4)
    assert fv["bridge_interaction_ratio"] == pytest.approx(1 / 3, abs=1e-4)
    assert fv["governance_interaction_ratio"] == pytest.approx(1 / 3, abs=1e-4)
    assert fv["stablecoin_interaction_ratio"] == pytest.approx(2 / 3, abs=1e-4)
    assert fv["inflow_outflow_asymmetry"] == pytest.approx(1 / 3, abs=1e-4)
    assert fv["multi_chain_footprint"] == 3.0


def _make_profile(category: str, seed: int) -> dict[str, float | None]:
    base = {k: 0.0 for k in EXTENDED_FEATURE_NAMES}
    jitter = (seed % 5) * 0.02
    if category == "automated_bot":
        base.update({"tx_count": 500 + seed * 10, "tx_per_active_day": 80 + seed, "tx_cadence_burstiness": 0.75 + jitter, "inter_tx_cv": 0.08 + jitter, "dex_interaction_ratio": 0.85})
    elif category == "treasury":
        base.update({"tx_count": 20 + seed, "holding_duration_days": 300 + seed * 5, "balance_retention_ratio": 0.85 + jitter, "inflow_outflow_asymmetry": 0.7 + jitter, "governance_interaction_ratio": 0.5, "stablecoin_interaction_ratio": 0.8})
    elif category == "whale":
        base.update({"tx_count": 40 + seed * 2, "holding_duration_days": 180 + seed * 4, "multi_chain_footprint": 4.0, "bridge_interaction_ratio": 0.45 + jitter, "balance_retention_ratio": 0.65})
    else:
        base.update({"tx_count": 8 + (seed % 4), "tx_per_active_day": 1.2 + jitter, "inter_tx_cv": 1.8 + jitter, "counterparty_diversity_ratio": 0.25, "multi_chain_footprint": 1.0})
    return base


def test_ml_live_retrain_validation_gate_explanations_abstention_and_rollback(tmp_path: Path) -> None:
    pipe = LiveRetrainingPipeline(
        tmp_path / "live_ml",
        gate=ValidationGateConfig(min_examples=20, val_fraction=0.25, min_macro_f1=0.75, min_accuracy=0.75, abstention_threshold=0.55),
    )
    # Record clean labeled operator feedback across 4 categories
    cats = ("automated_bot", "treasury", "whale", "retail")
    for idx in range(32):
        cat = cats[idx % 4]
        pipe.record_feedback(TrainingFeedback(chain="ethereum", address=f"0x{idx:040x}", category=cat, features=_make_profile(cat, idx)))

    res1 = pipe.retrain()
    assert res1.promoted and res1.version is not None
    assert res1.metrics["macro_f1"] >= 0.75
    v1 = res1.version

    # Confident classification with top per-wallet feature explanations
    pred_bot = pipe.classify("ethereum", "0xbot", _make_profile("automated_bot", 99))
    assert not pred_bot.abstained and pred_bot.category == "automated_bot"
    assert pred_bot.confidence >= 0.55
    assert len(pred_bot.top_explanations) >= 3
    assert all(e.reason and e.direction in ("supports", "opposes") for e in pred_bot.top_explanations)

    # Sparse activity triggers unknown abstention
    sparse = {k: 0.0 for k in EXTENDED_FEATURE_NAMES}; sparse["tx_count"] = 1.0
    pred_sparse = pipe.classify("ethereum", "0xnew", sparse)
    assert pred_sparse.abstained and pred_sparse.category == UNKNOWN_CATEGORY

    # Noisy/corrupted candidate batch is REJECTED by validation gate (champion v1 remains active)
    noisy = [
        TrainingFeedback(chain="ethereum", address=f"0x{i:040x}", category=cats[i % 4], features={k: 1.0 for k in EXTENDED_FEATURE_NAMES})
        for i in range(32)
    ]
    # Override feedback with contradictory noisy labels
    noisy_res = pipe.retrain(extra_examples=noisy)
    assert not noisy_res.promoted
    assert noisy_res.active_version == v1

    # Promote a clean v2 and verify atomic rollback to v1
    extra_clean = [
        TrainingFeedback(chain="base", address=f"0x9{i:039x}", category=cats[i % 4], features=_make_profile(cats[i % 4], i + 50))
        for i in range(8)
    ]
    res2 = pipe.retrain(extra_examples=extra_clean)
    assert res2.promoted and res2.version is not None and res2.version != v1
    rb = pipe.rollback()
    assert rb["rolled_back"] is True and rb["active_version"] == v1

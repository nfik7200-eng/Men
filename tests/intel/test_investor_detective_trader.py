"""Comprehensive tests for Detective, Investor, Trader, and Software Engineer intel suite."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from bip.api.access import required_role
from bip.api.app import create_app
from bip.config import Settings, load_settings
from bip.db.engine import create_db_engine
from bip.discovery.outbound_hooks import (
    ProactiveAlertRouter,
    WebhookChannel,
    dispatch_intel_alert,
)
from bip.intel.forensics import (
    RugRiskSnapshot,
    SwapEvent,
    TransferEvent,
    detect_wash_trading,
    score_rug_risk,
    trace_funding_clusters,
)
from bip.intel.investor import ThesisJournal, TokenomicsSnapshot, analyze_tokenomics
from bip.intel.trader import (
    SmartMoneyEvent,
    TradeSetupTracker,
    analyze_smart_money_flow,
    calculate_position_size,
    estimate_slippage_bps,
)
from tests.api.conftest import roomy_guard

API = "/api/v1"


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return load_settings(data_root=tmp_path / "data", env="test")


@pytest.fixture
def engine(settings: Settings) -> Iterator[Engine]:
    e = create_db_engine(settings)
    try:
        yield e
    finally:
        e.dispose()


@pytest.fixture
def client(settings: Settings, engine: Engine, tmp_path: Path) -> Iterator[TestClient]:
    app = create_app(settings, engine=engine, disk_guard=roomy_guard(tmp_path))
    with TestClient(app) as c:
        yield c


# ------------------------------------------------------------------ 1. Detective Lens


def test_trace_funding_clusters_sync_launch_and_peel_chain() -> None:
    transfers = [
        # Synchronized launch: 4 wallets funded within 120s
        TransferEvent("t1", "0xFunderA", "0xFresh1", 2.0, 1000.0),
        TransferEvent("t2", "0xFunderA", "0xFresh2", 2.0, 1030.0),
        TransferEvent("t3", "0xFunderA", "0xFresh3", 2.0, 1060.0),
        TransferEvent("t4", "0xFunderA", "0xFresh4", 2.0, 1120.0),
        # 3-hop peel chain: P0 -> P1 -> P2 -> P3
        TransferEvent("p1", "0xPeel0", "0xPeel1", 100.0, 2000.0),
        TransferEvent("p2", "0xPeel1", "0xPeel2", 85.0, 2100.0),
        TransferEvent("p3", "0xPeel2", "0xPeel3", 70.0, 2200.0),
    ]
    clusters = trace_funding_clusters(transfers, min_cluster_size=3, sync_window_s=600.0)
    kinds = {c.kind for c in clusters}
    assert "synchronized_launch" in kinds
    assert "peel_chain" in kinds

    sync = next(c for c in clusters if c.kind == "synchronized_launch")
    assert sync.root_address == "0xfundera"
    assert len(sync.members) == 4
    assert sync.severity == "HIGH"

    peel = next(c for c in clusters if c.kind == "peel_chain")
    assert peel.root_address == "0xpeel0"
    assert len(peel.members) == 4


def test_detect_wash_trading_round_trip_and_circular_loop() -> None:
    swaps = [
        # Same-wallet A -> B -> A round-trip
        SwapEvent("s1", "0xWash1", "USDC", "MEME", 10_000.0, 100.0),
        SwapEvent("s2", "0xWash1", "MEME", "USDC", 9_800.0, 240.0),
        # Circular counterparty loop W2 <-> W3
        SwapEvent("s3", "0xWash2", "USDC", "MEME", 5_000.0, 300.0, counterparty="0xWash3"),
        SwapEvent("s4", "0xWash3", "MEME", "USDC", 5_000.0, 420.0, counterparty="0xWash2"),
        # Organic trade
        SwapEvent("s5", "0xOrganic", "USDC", "MEME", 10_000.0, 500.0),
    ]
    report = detect_wash_trading(swaps, window_s=1800.0)
    assert report.total_volume_usd == pytest.approx(39_800.0)
    assert report.wash_volume_usd == pytest.approx(29_800.0)
    assert report.wash_volume_ratio == pytest.approx(29_800.0 / 39_800.0, rel=1e-4)
    assert len(report.suspect_loops) == 2
    assert {"0xwash1", "0xwash2", "0xwash3"}.issubset(set(report.suspect_wallets))


def test_score_rug_risk_tiers_and_evidence() -> None:
    clean = score_rug_risk(
        RugRiskSnapshot(
            mint_authority_active=False,
            freeze_authority_active=False,
            top10_holder_pct=15.0,
            lp_locked_or_burned_pct=95.0,
            liquidity_drain_velocity_pct_per_hr=0.0,
            wash_trade_ratio=0.02,
            insider_cluster_count=0,
        )
    )
    assert clean.tier == "LOW"
    assert clean.score == 0.0
    assert clean.evidence_flags == ()

    critical = score_rug_risk(
        RugRiskSnapshot(
            mint_authority_active=True,
            freeze_authority_active=True,
            top10_holder_pct=85.0,
            lp_locked_or_burned_pct=5.0,
            liquidity_drain_velocity_pct_per_hr=40.0,
            wash_trade_ratio=0.65,
            insider_cluster_count=4,
            sell_tax_pct=30.0,
        )
    )
    assert critical.tier == "CRITICAL"
    assert critical.score == 100.0
    assert len(critical.evidence_flags) >= 7


# ------------------------------------------------------------------ 2. Investor Lens


def test_analyze_tokenomics_asymmetric_vs_dilutive_trap() -> None:
    asymmetric = analyze_tokenomics(
        TokenomicsSnapshot(
            symbol="GOOD",
            circulating_supply=80_000_000,
            total_supply=100_000_000,
            price_usd=1.0,
            unlock_12m_tokens=2_000_000,
            tvl_usd=150_000_000,
            annualized_revenue_usd=12_000_000,
            treasury_runway_months=36,
        )
    )
    assert asymmetric.valuation_stance == "ASYMMETRIC"
    assert asymmetric.fundamental_quality_score >= 70.0
    assert asymmetric.circulating_float_pct == pytest.approx(80.0)
    assert asymmetric.dilution_overhang_12m_pct == pytest.approx(2.5)
    assert len(asymmetric.thesis_factors) >= 3

    trap = analyze_tokenomics(
        TokenomicsSnapshot(
            symbol="TRAP",
            circulating_supply=10_000_000,
            total_supply=100_000_000,
            price_usd=5.0,
            unlock_12m_tokens=15_000_000,
            tvl_usd=5_000_000,
            annualized_revenue_usd=0.0,
        )
    )
    assert trap.valuation_stance == "DILUTIVE_TRAP"
    assert trap.fdv_to_mcap_ratio == pytest.approx(10.0)
    assert trap.dilution_overhang_12m_pct == pytest.approx(150.0)
    assert len(trap.risk_factors) >= 3

    with pytest.raises(ValueError):
        analyze_tokenomics(
            TokenomicsSnapshot(
                symbol="BAD",
                circulating_supply=200,
                total_supply=100,
                price_usd=1.0,
            )
        )


def test_thesis_journal_crud_and_summary_stats(tmp_path: Path) -> None:
    journal = ThesisJournal(tmp_path / "intel.sqlite3")
    t1 = journal.create(
        asset_symbol="ETH",
        chain="ethereum",
        entry_thesis="L2 blob fee burn acceleration",
        invalidation_criteria="Blob utilization drops below 20% for 30 days",
        catalyst_timeline="Q2 upgrade",
        conviction=5,
    )
    t2 = journal.create(
        asset_symbol="SOL",
        chain="solana",
        entry_thesis="DEX volume share expansion",
        invalidation_criteria="Sustained network outage > 24h",
        conviction=4,
    )
    assert len(journal.list()) == 2
    assert len(journal.list(asset_symbol="ETH")) == 1

    journal.close(t1["id"], status="VALIDATED", outcome_notes="Hit catalyst target")
    journal.close(t2["id"], status="INVALIDATED", outcome_notes="Invalidated on metrics")

    stats = journal.summary_stats()
    assert stats["total"] == 2
    assert stats["validated"] == 1
    assert stats["invalidated"] == 1
    assert stats["win_rate"] == pytest.approx(0.5)
    assert stats["by_conviction"]["5"]["accuracy"] == pytest.approx(1.0)
    assert stats["by_conviction"]["4"]["accuracy"] == pytest.approx(0.0)


# ------------------------------------------------------------------ 3. Trader Lens


def test_smart_money_flow_and_slippage() -> None:
    assert estimate_slippage_bps(0.0, 1_000_000.0) == 0.0
    assert estimate_slippage_bps(10_000.0, 0.0) == 10_000.0
    # 50/50 pool of 1M has 500k per side; 5k order -> 5k / 505k ~= 99.01 bps
    assert estimate_slippage_bps(5_000.0, 1_000_000.0) == pytest.approx(99.0099, rel=1e-3)

    trap = analyze_smart_money_flow(
        [
            SmartMoneyEvent("0xSm1", "SELL", 80_000, is_smart_money=True),
            SmartMoneyEvent("0xSm2", "BUY", 10_000, is_smart_money=True),
            SmartMoneyEvent("0xRet1", "BUY", 50_000, is_smart_money=False),
        ],
        pool_liquidity_usd=500_000.0,
        order_size_usd=25_000.0,
    )
    assert trap.regime == "EXIT_LIQUIDITY_TRAP"
    assert trap.whale_divergence < 0

    accum = analyze_smart_money_flow(
        [
            SmartMoneyEvent("0xSm1", "BUY", 90_000, is_smart_money=True),
            SmartMoneyEvent("0xSm2", "SELL", 10_000, is_smart_money=True),
            SmartMoneyEvent("0xRet1", "SELL", 30_000, is_smart_money=False),
        ],
        pool_liquidity_usd=2_000_000.0,
        order_size_usd=5_000.0,
    )
    assert accum.regime == "ACCUMULATION"
    assert accum.whale_divergence > 0


def test_calculate_position_size_kelly_risk_and_liquidity_caps() -> None:
    res = calculate_position_size(
        equity_usd=100_000.0,
        entry_price=100.0,
        stop_price=95.0,  # 5% stop
        win_rate=0.55,
        avg_rr=2.0,
        max_risk_pct=0.02,
        kelly_fraction=0.25,
    )
    # Full Kelly = 0.55 - 0.45/2 = 0.325; quarter Kelly = 0.08125 -> capped at max_risk_pct 0.02
    assert res.risk_usd == pytest.approx(2_000.0)
    assert res.position_usd == pytest.approx(40_000.0)
    assert res.units == pytest.approx(400.0)
    assert res.expected_value_r > 0

    # Liquidity cap forces smaller position when pool is shallow
    capped = calculate_position_size(
        equity_usd=100_000.0,
        entry_price=100.0,
        stop_price=95.0,
        win_rate=0.55,
        avg_rr=2.0,
        max_risk_pct=0.02,
        kelly_fraction=0.25,
        pool_liquidity_usd=200_000.0,
        max_slippage_bps=100.0,
    )
    assert capped.position_usd < res.position_usd
    assert capped.estimated_slippage_bps is not None
    assert capped.estimated_slippage_bps <= 100.01

    # Negative edge -> 0 size
    neg = calculate_position_size(
        equity_usd=50_000.0,
        entry_price=10.0,
        stop_price=9.0,
        win_rate=0.20,
        avg_rr=1.5,
    )
    assert neg.position_usd == 0.0
    assert neg.warnings


def test_trade_setup_tracker_metrics(tmp_path: Path) -> None:
    tracker = TradeSetupTracker(tmp_path / "intel.sqlite3")
    s1 = tracker.create(
        symbol="ETH",
        chain="ethereum",
        direction="LONG",
        entry_price=3000.0,
        stop_price=2850.0,
        target_price=3450.0,
    )
    assert s1["planned_rr"] == pytest.approx(3.0)
    tracker.update(s1["id"], status="CLOSED_WIN", realized_r=3.0)

    s2 = tracker.create(
        symbol="ARB",
        chain="arbitrum",
        direction="LONG",
        entry_price=1.0,
        stop_price=0.9,
        target_price=1.3,
        status="CLOSED_LOSS",
        realized_r=-1.0,
    )
    s3 = tracker.create(
        symbol="SOL",
        chain="solana",
        direction="SHORT",
        entry_price=200.0,
        stop_price=210.0,
        target_price=170.0,
        status="CLOSED_LOSS",
        realized_r=-1.0,
    )
    assert s2["id"] != s3["id"]

    m = tracker.performance_metrics()
    assert m["closed_trades"] == 3
    assert m["wins"] == 1
    assert m["losses"] == 2
    assert m["total_r"] == pytest.approx(1.0)
    assert m["expectancy_r"] == pytest.approx(1.0 / 3.0, rel=1e-3)
    assert m["profit_factor"] == pytest.approx(1.5)
    assert m["max_drawdown_r"] == pytest.approx(2.0)


# ------------------------------------------------------------------ 4. Software Engineer Lens


def test_intel_rbac_policy() -> None:
    assert required_role("POST", "/intel/forensics/rug-risk") == "viewer"
    assert required_role("POST", "/intel/forensics/clusters") == "viewer"
    assert required_role("POST", "/intel/investor/tokenomics") == "viewer"
    assert required_role("GET", "/intel/investor/theses") == "viewer"
    assert required_role("POST", "/intel/investor/theses") == "analyst"
    assert required_role("PATCH", "/intel/investor/theses/1") == "analyst"
    assert required_role("POST", "/intel/trader/position-size") == "viewer"
    assert required_role("POST", "/intel/trader/flow") == "viewer"
    assert required_role("GET", "/intel/trader/setups") == "viewer"
    assert required_role("POST", "/intel/trader/setups") == "analyst"
    assert required_role("PATCH", "/intel/trader/setups/1") == "analyst"
    # Unknown route under /intel still fails closed to admin
    assert required_role("POST", "/intel/unknown-action") == "admin"


def test_dispatch_intel_alert_noop_and_opt_in(settings: Settings) -> None:
    # Default settings have webhook_url=None and smtp_host=None -> silent no-op
    assert (
        dispatch_intel_alert(
            settings.alerts,
            alert_key="rug:eth:SCAM",
            severity="critical",
            title="CRITICAL rug risk",
        )
        is None
    )

    sent: list[dict[str, Any]] = []

    def fake_poster(
        url: str, payload: dict[str, Any], headers: dict[str, str], timeout_s: float
    ) -> tuple[int, str]:
        sent.append({"url": url, "payload": payload})
        return 200, "ok"

    router = ProactiveAlertRouter(
        [WebhookChannel("https://hooks.example.test/bip", poster=fake_poster)],
        dedupe_ttl_s=300.0,
    )
    r1 = dispatch_intel_alert(
        settings.alerts,
        alert_key="rug:eth:SCAM",
        severity="critical",
        title="CRITICAL rug risk",
        router=router,
    )
    assert r1 is not None
    assert r1.deduplicated is False
    assert r1.outcomes == {"webhook": "delivered"}
    assert len(sent) == 1

    # Second identical alert within TTL is deduplicated
    r2 = dispatch_intel_alert(
        settings.alerts,
        alert_key="rug:eth:SCAM",
        severity="critical",
        title="CRITICAL rug risk",
        router=router,
    )
    assert r2 is not None
    assert r2.deduplicated is True
    assert len(sent) == 1


def test_intel_api_endpoints_end_to_end(client: TestClient) -> None:
    # 1. Forensics rug-risk
    r = client.post(
        f"{API}/intel/forensics/rug-risk",
        json={
            "symbol": "RUGX",
            "chain": "solana",
            "mint_authority_active": True,
            "freeze_authority_active": True,
            "top10_holder_pct": 85.0,
            "lp_locked_or_burned_pct": 10.0,
            "liquidity_drain_velocity_pct_per_hr": 35.0,
            "wash_trade_ratio": 0.55,
            "insider_cluster_count": 3,
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body["tier"] == "CRITICAL"
    assert body["score"] == 100.0
    assert body["alert_dispatched"] is False  # outbound hooks off by default

    # 2. Forensics clusters + wash trading
    r = client.post(
        f"{API}/intel/forensics/clusters",
        json={
            "transfers": [
                {"tx_hash": "1", "from_address": "0xSrc", "to_address": "0xA", "amount": 1.0, "timestamp_s": 10},
                {"tx_hash": "2", "from_address": "0xSrc", "to_address": "0xB", "amount": 1.0, "timestamp_s": 20},
                {"tx_hash": "3", "from_address": "0xSrc", "to_address": "0xC", "amount": 1.0, "timestamp_s": 30},
            ],
            "swaps": [
                {"tx_hash": "w1", "trader": "0xA", "token_in": "USDC", "token_out": "TOK", "amount_usd": 1000, "timestamp_s": 40},
                {"tx_hash": "w2", "trader": "0xA", "token_in": "TOK", "token_out": "USDC", "amount_usd": 990, "timestamp_s": 60},
            ],
        },
    )
    assert r.status_code == 200
    assert r.json()["cluster_count"] == 1
    assert r.json()["wash_trading"]["wash_volume_ratio"] == pytest.approx(1.0)

    # 3. Investor tokenomics
    r = client.post(
        f"{API}/intel/investor/tokenomics",
        json={
            "symbol": "BASE1",
            "circulating_supply": 75_000_000,
            "total_supply": 100_000_000,
            "price_usd": 2.0,
            "unlock_12m_tokens": 3_000_000,
            "tvl_usd": 250_000_000,
            "annualized_revenue_usd": 20_000_000,
        },
    )
    assert r.status_code == 200
    assert r.json()["valuation_stance"] == "ASYMMETRIC"

    # 4. Investor theses CRUD
    r = client.post(
        f"{API}/intel/investor/theses",
        json={
            "asset_symbol": "ETH",
            "chain": "ethereum",
            "entry_thesis": "Fee growth and institutional staking inflows",
            "invalidation_criteria": "Sustained decline in active L2 settlement revenue",
            "conviction": 5,
        },
    )
    assert r.status_code == 201
    thesis_id = r.json()["id"]

    r = client.patch(
        f"{API}/intel/investor/theses/{thesis_id}",
        json={"status": "VALIDATED", "outcome_notes": "Thesis played out"},
    )
    assert r.status_code == 200
    assert r.json()["status"] == "VALIDATED"

    r = client.get(f"{API}/intel/investor/theses")
    assert r.status_code == 200
    assert r.json()["summary"]["win_rate"] == pytest.approx(1.0)

    assert client.patch(f"{API}/intel/investor/theses/99999", json={"status": "CLOSED"}).status_code == 404

    # 5. Trader position-size & flow
    r = client.post(
        f"{API}/intel/trader/position-size",
        json={
            "equity_usd": 50_000,
            "entry_price": 100,
            "stop_price": 95,
            "win_rate": 0.55,
            "avg_rr": 2.5,
            "pool_liquidity_usd": 1_000_000,
        },
    )
    assert r.status_code == 200
    assert r.json()["position_usd"] > 0

    r = client.post(
        f"{API}/intel/trader/flow",
        json={
            "events": [
                {"wallet": "0xSm1", "side": "BUY", "amount_usd": 50_000, "is_smart_money": True},
                {"wallet": "0xRet1", "side": "SELL", "amount_usd": 20_000, "is_smart_money": False},
            ],
            "pool_liquidity_usd": 1_000_000,
            "order_size_usd": 5_000,
        },
    )
    assert r.status_code == 200
    assert r.json()["regime"] == "ACCUMULATION"

    # 6. Trader setups CRUD
    r = client.post(
        f"{API}/intel/trader/setups",
        json={
            "symbol": "ETH",
            "chain": "ethereum",
            "direction": "LONG",
            "entry_price": 3000,
            "stop_price": 2900,
            "target_price": 3300,
        },
    )
    assert r.status_code == 201
    setup_id = r.json()["id"]

    r = client.patch(
        f"{API}/intel/trader/setups/{setup_id}",
        json={"status": "CLOSED_WIN", "realized_r": 2.5},
    )
    assert r.status_code == 200
    assert r.json()["realized_r"] == pytest.approx(2.5)

    r = client.get(f"{API}/intel/trader/setups")
    assert r.status_code == 200
    assert r.json()["metrics"]["total_r"] == pytest.approx(2.5)

    assert client.patch(f"{API}/intel/trader/setups/99999", json={"status": "CANCELLED"}).status_code == 404

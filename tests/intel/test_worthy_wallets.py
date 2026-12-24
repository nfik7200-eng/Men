"""Unit & API tests for the Worthy Wallet Discovery & Qualification Engine."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from bip.discovery.worthy_wallets import (
    WalletCandidateProfile,
    WalletTrade,
    discover_from_free_feeds,
    is_known_noise_address,
    qualify_wallet_candidates,
)
from bip.intel.forensics import RugRiskSnapshot, SwapEvent, TransferEvent
from bip.ops.autonomy import run_auto_promote
from bip.sources.free_data import FreeDataError, FreeDataHub
from tests.ops.test_autonomy import _insert_signal
from tests.security.helpers import Rig


def test_excludes_cex_dex_routers_contracts_and_repeat_deployers() -> None:
    candidates = [
        # Gate.io hot wallet
        WalletCandidateProfile(
            chain="ethereum",
            address="0x0d0707963952f2fba59dd06f2b425ace40b492fe",
            trades=[WalletTrade(token="T1", side="buy", amount_usd=5000, timestamp=1000, is_win=True, pnl_usd=2000)],
            total_tx_count=10,
            distinct_counterparties=8,
        ),
        # Uniswap v4 PoolManager
        WalletCandidateProfile(
            chain="ethereum",
            address="0x000000000004444c5dc75cb358380d2e3de08a90",
            trades=[WalletTrade(token="T1", side="buy", amount_usd=5000, timestamp=1000, is_win=True, pnl_usd=2000)],
            total_tx_count=10,
            distinct_counterparties=8,
        ),
        # Solana Jupiter v6 router
        WalletCandidateProfile(
            chain="solana",
            address="JUP6LkbZbjS1jKKwapdHNy74zcZ3tLUZoi5QNyVTaV4",
            trades=[WalletTrade(token="SOL1", side="buy", amount_usd=5000, timestamp=1000)],
            total_tx_count=10,
        ),
        # Labeled smart contract
        WalletCandidateProfile(
            chain="ethereum",
            address="0xaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
            trades=[WalletTrade(token="T1", side="buy", amount_usd=5000, timestamp=1000)],
            total_tx_count=6,
            is_smart_contract=True,
        ),
        # Repeat contract deployer (18 creations out of 20 txs)
        WalletCandidateProfile(
            chain="ethereum",
            address="0xbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
            trades=[],
            total_tx_count=20,
            contract_creations=18,
        ),
    ]

    rep = qualify_wallet_candidates(candidates)
    assert rep["stats"]["excluded_count"] == 5
    assert rep["stats"]["qualified_count"] == 0
    assert rep["excluded_summary"]["known_noise"] == 3
    assert rep["excluded_summary"]["smart_contract"] == 1
    assert rep["excluded_summary"]["repeat_contract_deployer"] == 1
    assert is_known_noise_address("ethereum", "0xf89d7b9c864f589bbf53a82105107622b35eaa40") == "cex_bybit_hot"


def test_excludes_mev_bots_wash_traders_and_rug_deployers() -> None:
    mev_bot = WalletCandidateProfile(
        chain="ethereum",
        address="0x1111111111111111111111111111111111111111",
        trades=[
            WalletTrade(token="TOK_A", side="buy", amount_usd=10000, timestamp=1000, hold_seconds=6.0, pnl_usd=500, is_win=True),
            WalletTrade(token="TOK_B", side="buy", amount_usd=10000, timestamp=1020, hold_seconds=12.0, pnl_usd=400, is_win=True),
            WalletTrade(token="TOK_C", side="buy", amount_usd=10000, timestamp=1040, hold_seconds=8.0, pnl_usd=300, is_win=True),
        ],
        total_tx_count=6,
        distinct_counterparties=4,
    )

    wash_wallet = WalletCandidateProfile(
        chain="ethereum",
        address="0x2222222222222222222222222222222222222222",
        trades=[
            WalletTrade(token="TOK_W", side="buy", amount_usd=10000, timestamp=1000, hold_seconds=600.0, pnl_usd=500, is_win=True),
            WalletTrade(token="TOK_X", side="buy", amount_usd=10000, timestamp=2000, hold_seconds=600.0, pnl_usd=500, is_win=True),
        ],
        total_tx_count=6,
        distinct_counterparties=4,
        swap_events=[
            SwapEvent(
                tx_hash="0xwash1",
                trader="0x2222222222222222222222222222222222222222",
                token_in="USDC",
                token_out="TOK_W",
                amount_usd=10000.0,
                timestamp_s=1000,
                counterparty="0x2222222222222222222222222222222222222222",
            ),
            SwapEvent(
                tx_hash="0xwash2",
                trader="0x2222222222222222222222222222222222222222",
                token_in="TOK_W",
                token_out="USDC",
                amount_usd=10000.0,
                timestamp_s=1030,
                counterparty="0x2222222222222222222222222222222222222222",
            ),
        ],
    )

    rug_wallet = WalletCandidateProfile(
        chain="ethereum",
        address="0x3333333333333333333333333333333333333333",
        trades=[
            WalletTrade(token="RUG1", side="buy", amount_usd=5000, timestamp=1000, hold_seconds=3600.0, pnl_usd=9000, is_win=True),
        ],
        total_tx_count=4,
        distinct_counterparties=4,
        rug_risk_snapshots=[
            RugRiskSnapshot(
                mint_authority_active=True,
                freeze_authority_active=True,
                top10_holder_pct=92.0,
                lp_locked_or_burned_pct=0.0,
                liquidity_drain_velocity_pct_per_hr=60.0,
                wash_trade_ratio=0.5,
                insider_cluster_count=4,
                contract_unverified=True,
                sell_tax_pct=25.0,
            )
        ],
    )

    rep = qualify_wallet_candidates([mev_bot, wash_wallet, rug_wallet])
    assert rep["stats"]["excluded_count"] == 3
    assert rep["excluded_summary"]["mev_sandwich_bot"] == 1
    assert rep["excluded_summary"]["wash_trading"] == 1
    assert rep["excluded_summary"]["rug_deployer"] == 1


def test_ranks_consistent_smart_money_above_one_hit_gambler_and_strips_sybil_cooccurrence() -> None:
    base_ts = 1_700_000_000.0
    # Independent elite smart-money wallet A (3 winning tokens, early entry, multi-hour hold)
    smart_a = WalletCandidateProfile(
        chain="ethereum",
        address="0x4444444444444444444444444444444444444444",
        trades=[
            WalletTrade(token="ALPHA", side="buy", amount_usd=5000, timestamp=base_ts + 600, token_first_seen_ts=base_ts, pnl_usd=6000, is_win=True, hold_seconds=7200),
            WalletTrade(token="BETA", side="buy", amount_usd=4000, timestamp=base_ts + 900, token_first_seen_ts=base_ts, pnl_usd=5000, is_win=True, hold_seconds=10800),
            WalletTrade(token="GAMMA", side="buy", amount_usd=3000, timestamp=base_ts + 1200, token_first_seen_ts=base_ts, pnl_usd=3500, is_win=True, hold_seconds=14400),
        ],
        total_tx_count=12,
        distinct_counterparties=8,
    )
    # Independent smart-money wallet B (overlaps on ALPHA & BETA)
    smart_b = WalletCandidateProfile(
        chain="ethereum",
        address="0x5555555555555555555555555555555555555555",
        trades=[
            WalletTrade(token="ALPHA", side="buy", amount_usd=4000, timestamp=base_ts + 800, token_first_seen_ts=base_ts, pnl_usd=4500, is_win=True, hold_seconds=7200),
            WalletTrade(token="BETA", side="buy", amount_usd=3000, timestamp=base_ts + 1000, token_first_seen_ts=base_ts, pnl_usd=3200, is_win=True, hold_seconds=7200),
            WalletTrade(token="DELTA", side="buy", amount_usd=2000, timestamp=base_ts + 1100, token_first_seen_ts=base_ts, pnl_usd=2100, is_win=True, hold_seconds=7200),
        ],
        total_tx_count=10,
        distinct_counterparties=7,
    )
    # One-hit lucky gambler (only 1 token)
    one_hit = WalletCandidateProfile(
        chain="ethereum",
        address="0x6666666666666666666666666666666666666666",
        trades=[
            WalletTrade(token="LUCK", side="buy", amount_usd=1000, timestamp=base_ts + 50000, token_first_seen_ts=base_ts, pnl_usd=9000, is_win=True, hold_seconds=3600),
        ],
        total_tx_count=2,
        distinct_counterparties=2,
    )
    # Two Sybil wallets funded by the same root trading only SYB_TOK
    syb_1 = WalletCandidateProfile(
        chain="ethereum",
        address="0x7777777777777777777777777777777777777771",
        trades=[
            WalletTrade(token="SYB_TOK", side="buy", amount_usd=2000, timestamp=base_ts + 500, token_first_seen_ts=base_ts, pnl_usd=1000, is_win=True, hold_seconds=3600),
            WalletTrade(token="SYB_TOK2", side="buy", amount_usd=2000, timestamp=base_ts + 500, token_first_seen_ts=base_ts, pnl_usd=1000, is_win=True, hold_seconds=3600),
        ],
        total_tx_count=4,
        distinct_counterparties=4,
    )
    syb_2 = WalletCandidateProfile(
        chain="ethereum",
        address="0x7777777777777777777777777777777777777772",
        trades=[
            WalletTrade(token="SYB_TOK", side="buy", amount_usd=2000, timestamp=base_ts + 550, token_first_seen_ts=base_ts, pnl_usd=1000, is_win=True, hold_seconds=3600),
            WalletTrade(token="SYB_TOK2", side="buy", amount_usd=2000, timestamp=base_ts + 550, token_first_seen_ts=base_ts, pnl_usd=1000, is_win=True, hold_seconds=3600),
        ],
        total_tx_count=4,
        distinct_counterparties=4,
    )
    funding = [
        TransferEvent(tx_hash="0xf1", from_address="0x9999999999999999999999999999999999999999", to_address=syb_1.address, amount=1.0, timestamp_s=int(base_ts), asset="ETH"),
        TransferEvent(tx_hash="0xf2", from_address="0x9999999999999999999999999999999999999999", to_address=syb_2.address, amount=1.0, timestamp_s=int(base_ts) + 30, asset="ETH"),
    ]

    rep = qualify_wallet_candidates([smart_a, smart_b, one_hit, syb_1, syb_2], funding_transfers=funding)
    by_addr = {w["address"]: w for w in rep["wallets"]}

    assert by_addr[smart_a.address]["tier"] == "ELITE"
    assert by_addr[smart_a.address]["score"] > by_addr[one_hit.address]["score"] + 20
    # Independent smart_a and smart_b get co-occurrence credit
    assert by_addr[smart_a.address]["metrics"]["cooccurrence_peers"] >= 1
    assert by_addr[smart_a.address]["score_breakdown"]["smart_money_cooccurrence"] > 0
    # Sybil mates syb_1 and syb_2 must NOT get co-occurrence credit from each other!
    assert by_addr[syb_1.address]["metrics"]["cooccurrence_peers"] == 0
    assert by_addr[syb_1.address]["score_breakdown"]["smart_money_cooccurrence"] == 0.0


def test_free_feeds_discovery_and_graceful_offline_fallback() -> None:
    import json as _json

    def fake_fetch(method: str, url: str, json_body, timeout_s: float):
        if "trending_pools" in url:
            return 200, _json.dumps({"data": [{"attributes": {"address": "0xpool1", "name": "PEPE/WETH"}}]}), {}
        if "/trades" in url:
            return 200, _json.dumps({"data": [{"attributes": {"tx_hash": "0xtx1", "tx_from_address": "0x8888888888888888888888888888888888888888", "kind": "buy", "volume_in_usd": "4200.5", "block_timestamp": "2026-12-24T01:00:00Z"}}]}), {}
        return 200, "{}", {}

    hub = FreeDataHub(fetcher=fake_fetch)
    cands, meta = discover_from_free_feeds(hub, chain="ethereum", max_pools=2)
    assert meta["pools_scanned"] == 1
    assert meta["trades_seen"] == 1
    assert len(cands) == 1
    assert cands[0].address == "0x8888888888888888888888888888888888888888"

    # Graceful offline fallback
    def failing_fetch(*args, **kwargs):
        raise FreeDataError("offline")

    offline_hub = FreeDataHub(fetcher=failing_fetch)
    cands2, meta2 = discover_from_free_feeds(offline_hub, chain="ethereum")
    assert cands2 == []
    assert len(meta2["errors"]) == 1


def test_auto_promote_skips_contracts_and_known_noise_and_api_endpoints_work(tmp_path: Path) -> None:
    rig = Rig(tmp_path, mode="disabled")
    try:
        with TestClient(rig.app) as client:
            ctx = rig.app.state.bip
            # Contract signal should NOT be promoted
            _insert_signal(
                ctx,
                key="sig-contract",
                subject_kind="contract",
                subject_ref="0x1234567890abcdef1234567890abcdef12345678",
                score=100.0,
                confidence=0.9,
            )
            # Known CEX hot wallet signal should NOT be promoted
            _insert_signal(
                ctx,
                key="sig-cex",
                subject_kind="wallet",
                subject_ref="0x0d0707963952f2fba59dd06f2b425ace40b492fe",
                score=99.0,
                confidence=0.9,
            )
            # Legitimate EOA wallet signal SHOULD be promoted
            good_wallet = "0x1234123412341234123412341234123412341234"
            _insert_signal(
                ctx,
                key="sig-good-wallet",
                subject_kind="wallet",
                subject_ref=good_wallet,
                score=85.0,
                confidence=0.8,
            )

            res = run_auto_promote(ctx)
            assert res["promoted"] == 1
            wl = ctx.repo.get_watchlist(res["watchlist_id"])
            assert [e.address.lower() for e in wl.entries] == [good_wallet]

            # API endpoints work and return structured response
            r_get = client.get("/api/v1/intel/wallets/worthy")
            assert r_get.status_code == 200
            body = r_get.json()
            assert "wallets" in body and "excluded_summary" in body and "tier_counts" in body

            r_post = client.post(
                "/api/v1/intel/wallets/worthy/qualify",
                json={
                    "candidates": [
                        {
                            "chain": "ethereum",
                            "address": "0x0d0707963952f2fba59dd06f2b425ace40b492fe",
                            "total_tx_count": 5,
                        },
                        {
                            "chain": "ethereum",
                            "address": good_wallet,
                            "total_tx_count": 8,
                            "distinct_counterparties": 6,
                            "trades": [
                                {"token": "A", "side": "buy", "amount_usd": 1000, "timestamp": 1000, "pnl_usd": 1200, "is_win": True, "hold_seconds": 3600},
                                {"token": "B", "side": "buy", "amount_usd": 1000, "timestamp": 1100, "pnl_usd": 1500, "is_win": True, "hold_seconds": 7200},
                            ],
                        },
                    ]
                },
            )
            assert r_post.status_code == 200
            pbody = r_post.json()
            assert pbody["stats"]["excluded_count"] == 1
            assert pbody["wallets"][0]["address"] == good_wallet
    finally:
        pass


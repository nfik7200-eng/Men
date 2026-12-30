"""Comprehensive tests for BIP's Blockchain & Wallet Detective suite."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import insert

from bip.api.app import create_app
from bip.config.settings import Settings
from bip.db import schema
from bip.db.engine import create_db_engine
from bip.db.repository import Repository
from bip.intel.detective import WalletDetective

T0 = datetime(2026, 12, 30, 10, 0, 0, tzinfo=timezone.utc)
WEI = 10**18

# Valid 40-hex EVM addresses
FUNDER = "0x1111111111111111111111111111111111111111"
SUBJECT = "0x2222222222222222222222222222222222222222"
HOP1 = "0x3333333333333333333333333333333333333333"
HOP2 = "0x4444444444444444444444444444444444444444"
PEEL1 = "0x5555555555555555555555555555555555555555"
PEEL2 = "0x6666666666666666666666666666666666666666"
SIBLING = "0x7777777777777777777777777777777777777777"
CLEAN = "0x8888888888888888888888888888888888888888"
TORNADO = "0x910cbd523d972eb0a6f4cae4618ad62622b39dbf"  # Known Tornado Cash 10 ETH
BINANCE = "0x28c6c06298d514db089934071355e5743bf21d60"  # Known Binance 14


def _add_tx(
    repo: Repository,
    tx_id: str,
    from_addr: str,
    to_addr: str | None,
    eth_amount: float,
    dt: datetime,
    *,
    created_contract: str | None = None,
    block_number: int = 20_000_000,
) -> None:
    with repo.transaction() as conn:
        conn.execute(
            insert(schema.transactions).values(
                chain="ethereum",
                tx_id=tx_id,
                block_number=block_number,
                block_time=dt,
                from_address=from_addr,
                to_address=to_addr,
                status="confirmed",
                provenance_json="{}",
                stored_at=dt,
                value_raw=str(int(eth_amount * WEI)),
                created_contract=created_contract,
            )
        )


def _add_transfer(
    repo: Repository,
    tx_id: str,
    event_key: str,
    from_addr: str,
    to_addr: str,
    token: str,
    amount: float,
    dt: datetime,
    *,
    decimals: int = 18,
) -> None:
    with repo.transaction() as conn:
        conn.execute(
            insert(schema.transfers).values(
                chain="ethereum",
                tx_id=tx_id,
                event_key=event_key,
                block_number=20_000_001,
                block_time=dt,
                standard="erc20",
                token=token,
                from_address=from_addr,
                to_address=to_addr,
                amount_raw=str(int(amount * (10**decimals))),
                decimals=decimals,
                classification="transfer",
                provenance_json="{}",
                stored_at=dt,
            )
        )


def test_multihop_trace_peel_chain_mixer_and_cluster(tmp_path: Path) -> None:
    cfg = Settings(data_root=tmp_path)
    repo = Repository(create_db_engine(cfg))

    # Funding: FUNDER -> SUBJECT (100 ETH) and FUNDER -> SIBLING (50 ETH) => shared_funder cluster
    _add_tx(repo, "0x" + "a1" * 32, FUNDER, SUBJECT, 100.0, T0)
    _add_tx(repo, "0x" + "a2" * 32, FUNDER, SIBLING, 50.0, T0 + timedelta(minutes=2))

    # Peel chain outbound:
    # SUBJECT -> HOP1 (80 ETH) + SUBJECT -> PEEL1 (15 ETH)  (forward ratio 80/95 = 0.842)
    _add_tx(repo, "0x" + "b1" * 32, SUBJECT, HOP1, 80.0, T0 + timedelta(minutes=10))
    _add_tx(repo, "0x" + "b2" * 32, SUBJECT, PEEL1, 15.0, T0 + timedelta(minutes=11))
    # HOP1 -> HOP2 (65 ETH) + HOP1 -> PEEL2 (12 ETH)  (forward ratio 65/77 = 0.844)
    _add_tx(repo, "0x" + "c1" * 32, HOP1, HOP2, 65.0, T0 + timedelta(minutes=20))
    _add_tx(repo, "0x" + "c2" * 32, HOP1, PEEL2, 12.0, T0 + timedelta(minutes=21))
    # HOP2 -> TORNADO (10 ETH) and HOP2 -> BINANCE (50 ETH)
    _add_tx(repo, "0x" + "d1" * 32, HOP2, TORNADO, 10.0, T0 + timedelta(minutes=30))
    _add_tx(repo, "0x" + "d2" * 32, HOP2, BINANCE, 50.0, T0 + timedelta(minutes=35))

    det = WalletDetective(repo)
    cf = det.build_case_file("ethereum", SUBJECT, max_hops=3)

    # Funding & cash-out paths
    assert any(p["source"] == FUNDER for p in cf["funding_and_cashout"]["funding_sources"])
    assert any(p["destination"] == BINANCE and p["is_cashout_endpoint"] for p in cf["funding_and_cashout"]["cashout_destinations"])
    assert any(p["destination"] == TORNADO and p["is_cashout_endpoint"] for p in cf["funding_and_cashout"]["cashout_destinations"])

    # Cluster links SIBLING via shared_funder
    linked_map = {w["address"]: w for w in cf["linked_wallets"]}
    assert SIBLING in linked_map
    assert "shared_funder" in linked_map[SIBLING]["reasons"]

    # Patterns: peel_chain + mixer_interaction both detected
    pats = {p["pattern"]: p for p in cf["suspicious_patterns"]}
    assert "peel_chain" in pats
    assert "mixer_interaction" in pats
    assert cf["risk_assessment"]["risk_score"] >= 50
    assert cf["risk_assessment"]["risk_level"] in ("high", "critical")


def test_wash_trading_sudden_drain_fanout_and_deployer(tmp_path: Path) -> None:
    cfg = Settings(data_root=tmp_path)
    repo = Repository(create_db_engine(cfg))
    token = "0x9999999999999999999999999999999999999999"

    # Wash trading loop on token: SUBJECT <-> HOP1
    _add_transfer(repo, "0x" + "e1" * 32, "k1", SUBJECT, HOP1, token, 500.0, T0)
    _add_transfer(repo, "0x" + "e2" * 32, "k2", HOP1, SUBJECT, token, 490.0, T0 + timedelta(minutes=15))

    # Sudden drain on ETH: FUNDER -> SUBJECT (20 ETH), then SUBJECT -> HOP2 (19.5 ETH)
    _add_tx(repo, "0x" + "f1" * 32, FUNDER, SUBJECT, 20.0, T0)
    _add_tx(repo, "0x" + "f2" * 32, SUBJECT, HOP2, 19.5, T0 + timedelta(minutes=5))

    # Serial deployer: 3 contracts deployed
    for idx in range(3):
        caddr = f"0x{idx + 1:040x}"
        _add_tx(repo, f"0x{idx + 10:064x}", SUBJECT, None, 0.0, T0 + timedelta(minutes=idx), created_contract=caddr)

    # Rapid fan-out to 5 recipients within 10 minutes
    for idx in range(5):
        recip = f"0x{idx + 200:040x}"
        _add_transfer(repo, f"0x{idx + 300:064x}", f"fo{idx}", SUBJECT, recip, token, 10.0, T0 + timedelta(minutes=2 + idx))

    det = WalletDetective(repo)
    cf = det.build_case_file("ethereum", SUBJECT, max_hops=2)
    pats = {p["pattern"] for p in cf["suspicious_patterns"]}
    assert "wash_trading" in pats
    assert "sudden_drain" in pats
    assert "rug_pull_deployer" in pats
    assert "rapid_fan_out" in pats
    assert "deployer" in cf["subject"]["roles"]


def test_clean_wallet_and_api_routes(tmp_path: Path) -> None:
    cfg = Settings(data_root=tmp_path)
    app = create_app(cfg)
    with TestClient(app, base_url="http://127.0.0.1", headers={"X-BIP-Client": "web"}) as client:
        r = client.get(f"/api/v1/detective/wallets/ethereum/{CLEAN}/case-file")
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["risk_assessment"]["risk_score"] == 0
        assert data["risk_assessment"]["risk_level"] == "low"
        assert data["suspicious_patterns"] == []

        r2 = client.get(f"/api/v1/detective/wallets/ethereum/{CLEAN}/trace?max_hops=2")
        assert r2.status_code == 200

        r3 = client.get(f"/api/v1/detective/wallets/ethereum/{CLEAN}/patterns")
        assert r3.status_code == 200

        r4 = client.get(f"/api/v1/detective/wallets/ethereum/{CLEAN}/cluster")
        assert r4.status_code == 200

        r5 = client.get("/api/v1/detective/suspects?limit=5")
        assert r5.status_code == 200

        r6 = client.post(
            f"/api/v1/detective/wallets/ethereum/{CLEAN}/open-case",
            json={"title": "Clean check case", "max_hops": 2},
        )
        assert r6.status_code == 201, r6.text
        assert r6.json()["investigation_id"] > 0

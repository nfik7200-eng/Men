"""Tests for the new memecoin tracker and the per-wallet PnL engine."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from bip.api.app import create_app
from bip.config import Settings, load_settings
from bip.db.engine import create_db_engine
from bip.intel import memecoin_tracker as mt
from bip.intel import wallet_pnl as wp
from tests.api.conftest import roomy_guard

API = "/api/v1"
NOW = datetime.now(UTC)


def _gecko(chain_prefix: str, pool: str, token: str, name: str, **over: Any) -> dict[str, Any]:
    attrs = {
        "address": pool,
        "name": name,
        "pool_created_at": (NOW - timedelta(minutes=30)).isoformat(),
        "base_token_price_usd": "0.001",
        "reserve_in_usd": "50000",
        "volume_usd": {"h24": "120000"},
        "fdv_usd": "900000",
        "price_change_percentage": {"h1": "12", "h24": "40"},
        "transactions": {"h24": {"buys": 300, "sells": 120}},
    }
    attrs.update(over)
    return {
        "id": f"{chain_prefix}_{pool}",
        "attributes": attrs,
        "relationships": {
            "base_token": {"data": {"id": f"{chain_prefix}_{token}"}},
            "dex": {"data": {"id": "raydium"}},
        },
    }


def _fill_required(c: sqlite3.Connection, table: str, row: dict[str, Any], seq: int) -> None:
    """Insert a row, filling NOT NULL columns without defaults with neutral values."""
    data = dict(row)
    for col in c.execute(f"PRAGMA table_info({table})"):
        name, ctype, notnull, default, pk = col[1], (col[2] or "").upper(), col[3], col[4], col[5]
        if name in ("block_number", "slot") and name not in data:
            if (name == "block_number") == (data.get("chain") != "solana"):
                data[name] = 1000 + seq
            continue
        if name in data or not notnull or default is not None or pk:
            continue
        if False:
            want_block = data.get("chain") != "solana"
            if (name == "block_number") == want_block:
                data[name] = 1000 + seq
            continue
        if "INT" in ctype:
            data[name] = seq
        elif "json" in name:
            data[name] = "{}"
        elif name.endswith("_at") or name.endswith("_time"):
            data[name] = "2026-12-01T00:00:00+00:00"
        else:
            data[name] = f"{name}-{seq}"
    cols = ", ".join(data)
    marks = ", ".join("?" * len(data))
    c.execute(
        f"INSERT INTO {table} ({cols}) VALUES ({marks})",  # noqa: S608
        tuple(data.values()),
    )


SOL_A = "MemeA1111111111111111111111111111111111111"
SOL_DUST = "Dust11111111111111111111111111111111111111"
ETH_A = "0x1111111111111111111111111111111111111111"
ETH_PROFILE = "0x2222222222222222222222222222222222222222"


def fake_fetch(url: str) -> Any:
    if "networks/solana/new_pools" in url:
        return {
            "data": [
                _gecko("solana", "poolA", SOL_A, "MEMA / SOL"),
                _gecko(
                    "solana",
                    "poolD",
                    SOL_DUST,
                    "DUST / SOL",
                    reserve_in_usd="0",
                    volume_usd={"h24": "0"},
                ),
            ]
        }
    if "networks/solana/trending_pools" in url:
        return {"data": [_gecko("solana", "poolA2", SOL_A, "MEMA / SOL", reserve_in_usd="60000")]}
    if "networks/eth/new_pools" in url:
        return {
            "data": [
                _gecko(
                    "eth",
                    "0xpool",
                    ETH_A,
                    "ETHM / WETH",
                    reserve_in_usd="3000",
                    transactions={"h24": {"buys": 10, "sells": 60}},
                )
            ]
        }
    if "networks/eth/trending_pools" in url:
        return {"data": []}
    if "token-profiles/latest" in url:
        return [
            {"chainId": "ethereum", "tokenAddress": "0x2222222222222222222222222222222222222222"},
            {"chainId": "bsc", "tokenAddress": "0x3333333333333333333333333333333333333333"},
        ]
    if "token-boosts/latest" in url:
        return []
    if "latest/dex/tokens/" in url:
        if ETH_PROFILE in url:
            return {
                "pairs": [
                    {
                        "chainId": "ethereum",
                        "dexId": "uniswap",
                        "pairAddress": "0xpair",
                        "baseToken": {
                            "address": "0x2222222222222222222222222222222222222222",
                            "symbol": "PROF",
                            "name": "Profile",
                        },
                        "priceUsd": "0.5",
                        "liquidity": {"usd": 80000},
                        "volume": {"h24": 10000},
                        "fdv": 500000,
                        "priceChange": {"h1": -2, "h24": 5},
                        "txns": {"h24": {"buys": 40, "sells": 30}},
                        "pairCreatedAt": int((NOW - timedelta(days=2)).timestamp() * 1000),
                    }
                ]
            }
        return {"pairs": []}
    raise AssertionError(f"unexpected url {url}")


def _make_bip_db(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(path)
    c.executescript(
        """
        CREATE TABLE wallets (id INTEGER PRIMARY KEY, chain TEXT, address TEXT);
        CREATE TABLE transactions (id INTEGER PRIMARY KEY, chain TEXT, tx_id TEXT,
            from_address TEXT, to_address TEXT, status TEXT, value_raw TEXT, block_time TEXT);
        CREATE TABLE transfers (id INTEGER PRIMARY KEY, chain TEXT, tx_id TEXT, standard TEXT,
            token TEXT, from_address TEXT, to_address TEXT, amount_raw TEXT, decimals INTEGER,
            block_time TEXT);
        CREATE TABLE token_stats (id INTEGER PRIMARY KEY, chain TEXT, token TEXT);
        CREATE TABLE solana_discoveries (id INTEGER PRIMARY KEY, kind TEXT, ref TEXT);
        CREATE TABLE token_prices (id INTEGER PRIMARY KEY, chain TEXT, asset TEXT, currency TEXT,
            price TEXT, fetched_at TEXT);
        """
    )
    c.commit()
    c.close()


@pytest.fixture
def env(tmp_path: Path) -> tuple[Path, Path]:
    root = tmp_path / "data"
    bip = root / "operational" / "bip.sqlite3"
    _make_bip_db(bip)
    return root, bip


# ------------------------------------------------------------------ memecoins


def test_memecoin_refresh_ingestion_scoring_and_dust_filter(env: tuple[Path, Path]) -> None:
    root, bip = env
    c = sqlite3.connect(bip)
    _fill_required(c, "wallets", {"chain": "solana", "address": "Buyer111"}, 1)
    _fill_required(
        c,
        "transfers",
        {
            "chain": "solana",
            "tx_id": "s1",
            "standard": "spl_token",
            "token": SOL_A,
            "from_address": "PoolX",
            "to_address": "Buyer111",
            "amount_raw": "5",
        },
        101,
    )
    c.commit()
    c.close()
    tracker = mt.MemecoinTracker(root, bip, fetcher=fake_fetch)
    res = tracker.refresh()
    assert res["status"] == "ok"
    assert res["skipped_dead_dust"] == 1
    assert res["sources"]["errors"] == []
    listed = tracker.list_memecoins(limit=50)
    tokens = {(i["chain"], i["token_address"]): i for i in listed["items"]}
    assert ("solana", SOL_DUST) not in tokens
    a = tokens[("solana", SOL_A)]
    assert a["liquidity_usd"] == 60000  # deeper pool wins
    assert a["early_buyers_tracked"] == 1
    assert a["seen_in_bip"] is True
    assert set(a["sources"]) == {"geckoterminal_new_pools", "geckoterminal_trending_pools"}
    e = tokens[("ethereum", ETH_A)]
    assert "very_low_liquidity" in e["risk_flags"]
    assert "extreme_sell_pressure" in e["risk_flags"]
    assert e["risk_score"] > a["risk_score"]
    assert ("ethereum", ETH_PROFILE) in tokens
    assert all(
        0 <= i["momentum_score"] <= 100 and 0 <= i["risk_score"] <= 100 for i in listed["items"]
    )
    # No raw payload columns.
    conn = sqlite3.connect(mt.intel_db_path(root))
    cols = {r[1] for r in conn.execute("PRAGMA table_info(intel_memecoins)")}
    conn.close()
    assert not any("payload" in c or "raw" in c for c in cols)


def test_memecoin_filters_and_sorting(env: tuple[Path, Path]) -> None:
    root, bip = env
    tracker = mt.MemecoinTracker(root, bip, fetcher=fake_fetch)
    tracker.refresh()
    eth = tracker.list_memecoins(chain="ethereum")
    assert eth["count"] == 2
    assert all(i["chain"] == "ethereum" for i in eth["items"])
    liq = tracker.list_memecoins(min_liquidity_usd=55000)
    assert all((i["liquidity_usd"] or 0) >= 55000 for i in liq["items"])
    risky = tracker.list_memecoins(sort_by="risk_score")["items"]
    assert [i["risk_score"] for i in risky] == sorted(i["risk_score"] for i in risky)


def test_risk_flags_tiny_age_high_fdv() -> None:
    row = {
        "liquidity_usd": 30000,
        "volume_24h_usd": 1000,
        "fdv_usd": 5_000_000,
        "buys_24h": 10,
        "sells_24h": 8,
        "pair_created_at": (NOW - timedelta(minutes=10)).isoformat(),
    }
    risk, flags, mom = mt.score_memecoin(row, NOW)
    assert "tiny_age_high_fdv" in flags
    assert "very_new_pair" in flags
    assert 0 <= risk <= 100
    assert 0 <= mom <= 100


def test_memecoin_bounded_pruning(env: tuple[Path, Path]) -> None:
    root, bip = env
    tracker = mt.MemecoinTracker(root, bip, fetcher=fake_fetch)
    tracker.refresh()
    conn = mt.connect_intel(mt.intel_db_path(root))
    old = (NOW - timedelta(days=20)).isoformat()
    recent = NOW.isoformat()
    with conn:
        conn.execute(
            "INSERT INTO intel_memecoins (chain, token_address, first_seen_at, last_seen_at) "
            "VALUES ('solana', 'stale', ?, ?)",
            (old, old),
        )
        for i in range(mt.MAX_MEMECOINS + 25):
            conn.execute(
                "INSERT INTO intel_memecoins (chain, token_address, first_seen_at, last_seen_at, "
                "momentum_score) "
                "VALUES ('solana', ?, ?, ?, ?)",
                (f"bulk{i}", recent, recent, i % 100),
            )
        pruned = mt.prune_memecoins(conn, NOW)
        n = conn.execute("SELECT COUNT(*) FROM intel_memecoins").fetchone()[0]
        stale = conn.execute(
            "SELECT COUNT(*) FROM intel_memecoins WHERE token_address='stale'"
        ).fetchone()[0]
    conn.close()
    assert pruned["stale"] == 1
    assert stale == 0
    assert n == mt.MAX_MEMECOINS
    assert pruned["over_cap"] > 0


def test_source_errors_are_reported_not_fatal(env: tuple[Path, Path]) -> None:
    root, bip = env

    def flaky(url: str) -> Any:
        if "geckoterminal" in url:
            raise OSError("down")
        return fake_fetch(url)

    res = mt.MemecoinTracker(root, bip, fetcher=flaky).refresh()
    assert res["status"] == "ok"
    assert len(res["sources"]["errors"]) == 4


# ------------------------------------------------------------------ PnL

TOK = "0xaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
UNK = "0xbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
W = "0xcccccccccccccccccccccccccccccccccccccccc"
H0 = datetime(2026, 12, 1, 10, 5, tzinfo=UTC)


def _seed_pnl(bip: Path) -> None:
    c = sqlite3.connect(bip)
    for n, addr in enumerate((W, "0xdddddddddddddddddddddddddddddddddddddddd")):
        _fill_required(c, "wallets", {"chain": "ethereum", "address": addr}, n)
    rows = [
        # buy 100 TOK at hour 0, buy 100 TOK at hour 1, sell 150 TOK at hour 2
        ("t1", "erc20", TOK, "0xpool", W, "100000000000000000000", None, H0),
        ("t2", "erc20", TOK, "0xpool", W, "100000000000000000000", None, H0 + timedelta(hours=1)),
        ("t3", "erc20", TOK, W, "0xpool", "150000000000000000000", None, H0 + timedelta(hours=2)),
        # unknown token with no price anywhere
        ("t4", "erc20", UNK, "0xpool", W, "777", None, H0),
        # failed tx transfer must be ignored
        ("tfail", "erc20", TOK, "0xpool", W, "999000000000000000000", None, H0),
        # native ETH in
        ("t5", "native", None, "0xother", W, "2000000000000000000", 18, H0),
    ]
    for tx, std, tok, frm, to, amt, dec, t in rows:
        _fill_required(
            c,
            "transfers",
            {
                "chain": "ethereum",
                "tx_id": tx,
                "standard": std,
                "token": tok,
                "from_address": frm,
                "to_address": to,
                "amount_raw": amt,
                "decimals": dec,
                "block_time": t.isoformat(),
            },
            102,
        )
    _fill_required(
        c,
        "transactions",
        {
            "chain": "ethereum",
            "tx_id": "tfail",
            "from_address": "0xpool",
            "to_address": W,
            "status": "failed",
        },
        99,
    )
    # second wallet: loses money
    _fill_required(
        c,
        "transfers",
        {
            "chain": "ethereum",
            "tx_id": "u1",
            "standard": "erc20",
            "token": TOK,
            "from_address": "0xpool",
            "to_address": "0xdddddddddddddddddddddddddddddddddddddddd",
            "amount_raw": "10000000000000000000",
            "decimals": None,
            "block_time": (H0 + timedelta(hours=2)).isoformat(),
        },
        103,
    )
    _fill_required(
        c,
        "transfers",
        {
            "chain": "ethereum",
            "tx_id": "u2",
            "standard": "erc20",
            "token": TOK,
            "from_address": "0xdddddddddddddddddddddddddddddddddddddddd",
            "to_address": "0xpool",
            "amount_raw": "10000000000000000000",
            "decimals": None,
            "block_time": (H0 + timedelta(hours=3)).isoformat(),
        },
        104,
    )
    c.commit()
    c.close()


TOK_PRICES = {0: 1.0, 1: 2.0, 2: 3.0, 3: 1.0}


def price_fetch(url: str) -> Any:
    if "prices/historical/" in url:
        hour = int(url.split("/historical/")[1].split("/")[0])
        idx = int((hour - wp._hour(H0)) // 3600)
        coins: dict[str, Any] = {}
        if f"ethereum:{TOK}" in url and idx in TOK_PRICES:
            coins[f"ethereum:{TOK}"] = {
                "price": TOK_PRICES[idx],
                "decimals": 18,
                "symbol": "TOK",
                "timestamp": hour,
            }
        if "coingecko:ethereum" in url:
            coins["coingecko:ethereum"] = {"price": 1500.0, "symbol": "ETH", "timestamp": hour}
        return {"coins": coins}
    if "tokens/multi/" in url:
        data = []
        if TOK in url:
            data.append(
                {"attributes": {"address": TOK, "decimals": 18, "symbol": "TOK", "price_usd": "4"}}
            )
        return {"data": data}
    if "prices/current/" in url:
        coins = {}
        if "coingecko:ethereum" in url:
            coins["coingecko:ethereum"] = {"price": 1600.0, "symbol": "ETH"}
        return {"coins": coins}
    raise AssertionError(url)


def test_wallet_pnl_fifo_realized_unrealized_and_unpriced(env: tuple[Path, Path]) -> None:
    root, bip = env
    _seed_pnl(bip)
    eng = wp.WalletPnlEngine(root, bip, fetcher=price_fetch)
    r = eng.compute_wallet("ethereum", W.upper().replace("0X", "0x"))
    pos = {p["token"]: p for p in r["positions"]}
    tok = pos[TOK]
    # FIFO: sell 150 = 100 @ cost 1 + 50 @ cost 2, proceeds 150 * 3 = 450; cost 200 -> realized 250
    assert tok["realized_pnl_usd"] == pytest.approx(250.0)
    # remaining 50 bought @ 2, now 4 -> unrealized 100
    assert tok["unrealized_pnl_usd"] == pytest.approx(100.0)
    assert tok["qty_held"] == pytest.approx(50.0)
    assert pos[UNK]["status"] == "unpriced"
    assert pos[UNK]["realized_pnl_usd"] is None
    eth = pos["native"]
    assert eth["unrealized_pnl_usd"] == pytest.approx(2 * (1600.0 - 1500.0))
    assert r["unpriced_tokens_count"] == 1
    assert UNK in r["unpriced_tokens"]
    assert r["priced_tokens_count"] == 2
    assert r["realized_pnl_usd"] == pytest.approx(250.0)
    assert r["unrealized_pnl_usd"] == pytest.approx(300.0)
    assert r["total_pnl_usd"] == pytest.approx(550.0)
    assert r["total_cost_basis_usd"] == pytest.approx(100 * 1 + 100 * 2 + 2 * 1500)
    assert r["roi_pct"] == pytest.approx(550.0 / 3300.0 * 100, rel=1e-3)
    assert r["win_rate_pct"] == 100.0
    assert r["total_trades"] == 5  # failed tx excluded
    assert r["top_winners"][0]["token"] == TOK


def test_unpriced_tokens_are_never_valued(env: tuple[Path, Path]) -> None:
    root, bip = env
    _seed_pnl(bip)

    def no_prices(url: str) -> Any:
        if "tokens/multi/" in url:
            return {"data": []}
        return {"coins": {}}

    r = wp.WalletPnlEngine(root, bip, fetcher=no_prices).compute_wallet("ethereum", W)
    assert r["priced_tokens_count"] == 0
    assert r["unpriced_tokens_count"] == 3
    assert r["total_pnl_usd"] == 0
    assert all(p["status"] == "unpriced" for p in r["positions"])
    assert r["win_rate_pct"] is None


def test_memecoin_pnl_attribution(env: tuple[Path, Path]) -> None:
    root, bip = env
    _seed_pnl(bip)
    conn = mt.connect_intel(mt.intel_db_path(root))
    with conn:
        conn.execute(
            "INSERT INTO intel_memecoins (chain, token_address, first_seen_at, last_seen_at) "
            "VALUES ('ethereum', ?, ?, ?)",
            (TOK, NOW.isoformat(), NOW.isoformat()),
        )
    conn.close()
    r = wp.WalletPnlEngine(root, bip, fetcher=price_fetch).compute_wallet("ethereum", W)
    assert r["memecoin_pnl_usd"] == pytest.approx(350.0)


def test_leaderboard_ranking_and_snapshot_cap(env: tuple[Path, Path]) -> None:
    root, bip = env
    _seed_pnl(bip)
    eng = wp.WalletPnlEngine(root, bip, fetcher=price_fetch)
    res = eng.refresh_leaderboard()
    assert res["status"] == "ok"
    assert res["wallets_computed"] == 2
    top = eng.leaderboard(limit=10)
    assert top["items"][0]["address"] == W
    worst = eng.leaderboard(limit=10, order="worst")
    assert worst["items"][0]["address"] == "0xdddddddddddddddddddddddddddddddddddddddd"
    assert worst["items"][0]["total_pnl_usd"] == pytest.approx(-20.0)
    assert eng.leaderboard(chain="solana")["count"] == 0
    assert eng.leaderboard(min_trades=4)["count"] == 1
    conn = wp._connect(mt.intel_db_path(root))
    with conn:
        for i in range(wp.MAX_SNAPSHOTS + 5):
            conn.execute(
                "INSERT INTO intel_wallet_pnl (chain, address, computed_at) VALUES ('ethereum', ?, "
                "?)",
                (f"0x{i:040x}", datetime.now(UTC).isoformat()),
            )
        wp.WalletPnlEngine._prune_snapshots(conn)
        n = conn.execute("SELECT COUNT(*) FROM intel_wallet_pnl").fetchone()[0]
    conn.close()
    assert n == wp.MAX_SNAPSHOTS


# ------------------------------------------------------------------ API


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


def test_intel_memecoin_and_pnl_endpoints(
    client: TestClient, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    def combined(url: str) -> Any:
        if "dexscreener" in url or (
            "geckoterminal.com/api/v2/networks/" in url and "tokens/multi" not in url
        ):
            return fake_fetch(url)
        return price_fetch(url)

    monkeypatch.setattr(mt, "fetch_json", combined)
    monkeypatch.setattr(wp, "fetch_json", combined)
    root = settings.resolved_data_root
    bip = root / "operational" / settings.database.filename
    _seed_pnl(bip)

    r = client.post(f"{API}/intel/memecoins/refresh")
    assert r.status_code == 200, r.text
    assert r.json()["stored"] >= 3
    r = client.get(f"{API}/intel/memecoins", params={"chain": "solana", "sort_by": "liquidity_usd"})
    assert r.status_code == 200
    assert r.json()["count"] >= 1
    assert client.get(f"{API}/intel/memecoins", params={"chain": "bsc"}).status_code == 422

    r = client.get(f"{API}/intel/wallets/ethereum/{W}/pnl")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["realized_pnl_usd"] == pytest.approx(250.0)
    assert body["unpriced_tokens_count"] == 1
    assert (
        client.get(
            f"{API}/intel/wallets/ethereum/0x9999999999999999999999999999999999999999/pnl"
        ).status_code
        == 404
    )
    assert client.get(f"{API}/intel/wallets/bitcoin/abc/pnl").status_code == 422

    r = client.get(f"{API}/intel/leaderboard/pnl", params={"refresh": "true", "order": "top"})
    assert r.status_code == 200, r.text
    lb = r.json()
    assert lb["refresh"]["wallets_computed"] == 2
    assert lb["items"][0]["address"] == W
    r = client.get(f"{API}/intel/leaderboard/pnl", params={"order": "worst", "min_trades": 1})
    assert r.json()["items"][0]["total_pnl_usd"] == pytest.approx(-20.0)

"""Tests for wallet activity, PnL one-time filter, memecoin history, market overview,
whales, events, burns, and upcoming-ecosystem search."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from bip.api.app import create_app
from bip.config import Settings, load_settings
from bip.db.engine import create_db_engine
from bip.intel import memecoin_tracker as mt
from bip.intel import wallet_pnl as pnl_mod
from bip.intel.burn_tracker import BurnTracker
from bip.intel.ecosystem_search import EcosystemSearch
from bip.intel.event_tracker import EventTracker, classify_claim_kind
from bip.intel.market_overview import MarketOverview
from bip.intel.wallet_activity import WalletActivity
from bip.intel.wallet_pnl import WalletPnlEngine
from bip.intel.whale_positions import WhalePositions
from tests.api.conftest import roomy_guard

API = "/api/v1"
NOW = datetime(2026, 12, 25, 6, 0, tzinfo=UTC)

ONE = "0x" + "1" * 40  # one-time wallet
REP = "0x" + "2" * 40  # repeat wallet
OTHER = "0x" + "3" * 40
POOL = "0x" + "4" * 40
TOK = "0x" + "a" * 40
LP = "0x" + "b" * 40
ZERO = "0x" + "0" * 40
DEAD = "0x" + "0" * 36 + "dead"
DEPLOYER = "0x" + "d" * 40


def _db(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(path)
    c.executescript(
        """
        CREATE TABLE IF NOT EXISTS wallets (id INTEGER PRIMARY KEY, chain TEXT, address TEXT,
            first_observed_at TEXT, last_observed_at TEXT);
        CREATE TABLE IF NOT EXISTS transactions (id INTEGER PRIMARY KEY, chain TEXT, tx_id TEXT,
            from_address TEXT, to_address TEXT, status TEXT, value_raw TEXT, block_time TEXT,
            created_contract TEXT);
        CREATE TABLE IF NOT EXISTS transfers (id INTEGER PRIMARY KEY, chain TEXT, tx_id TEXT,
            standard TEXT, token TEXT, from_address TEXT, to_address TEXT, amount_raw TEXT,
            decimals INTEGER, block_time TEXT, classification TEXT);
        CREATE TABLE IF NOT EXISTS balance_changes (id INTEGER PRIMARY KEY, chain TEXT,
            tx_id TEXT, account TEXT, owner TEXT, block_time TEXT);
        CREATE TABLE IF NOT EXISTS wallet_activity (chain TEXT, address TEXT, tx_id TEXT);
        CREATE TABLE IF NOT EXISTS token_stats (id INTEGER PRIMARY KEY, chain TEXT, token TEXT,
            first_seen_at TEXT);
        CREATE TABLE IF NOT EXISTS pool_events (id INTEGER PRIMARY KEY, chain TEXT, pool TEXT,
            token0 TEXT, token1 TEXT, tx_id TEXT, block_time TEXT, protocol TEXT);
        CREATE TABLE IF NOT EXISTS solana_discoveries (id INTEGER PRIMARY KEY, kind TEXT,
            ref TEXT);
        CREATE TABLE IF NOT EXISTS token_prices (id INTEGER PRIMARY KEY, chain TEXT, asset TEXT,
            currency TEXT, price TEXT, fetched_at TEXT);
        CREATE TABLE IF NOT EXISTS signals (id INTEGER PRIMARY KEY, detector_id TEXT, chain TEXT,
            subject_kind TEXT, subject_ref TEXT, title TEXT, observed_at TEXT,
            explanation_json TEXT, evidence_json TEXT);
        CREATE TABLE IF NOT EXISTS external_intel_snapshots (id INTEGER PRIMARY KEY,
            provider TEXT, kind TEXT, chain TEXT, subject TEXT, payload_json TEXT,
            fetched_at TEXT);
        CREATE TABLE IF NOT EXISTS web_intel_documents (id INTEGER PRIMARY KEY, url TEXT,
            title TEXT, description TEXT, published_at TEXT, first_seen_at TEXT);
        """
    )
    return c


def _wallet(c: sqlite3.Connection, addr: str, chain: str = "ethereum") -> None:
    c.execute("INSERT INTO wallets (chain, address) VALUES (?, ?)", (chain, addr))


def _transfer(
    c: sqlite3.Connection,
    tx: str,
    frm: str,
    to: str | None,
    when: datetime | None,
    *,
    token: str = TOK,
    amount: str = "1000000000000000000",
    decimals: int | None = 18,
    classification: str = "unclassified",
    chain: str = "ethereum",
) -> None:
    c.execute(
        "INSERT INTO transfers (chain, tx_id, standard, token, from_address, to_address, "
        "amount_raw, decimals, block_time, classification) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (
            chain,
            tx,
            "erc20",
            token,
            frm,
            to,
            amount,
            decimals,
            None if when is None else when.isoformat(),
            classification,
        ),
    )


@pytest.fixture
def env(tmp_path: Path) -> tuple[Path, Path]:
    root = tmp_path / "data"
    bip = root / "operational" / "bip.sqlite3"
    _db(bip).close()
    return root, bip


def _seed_activity(bip: Path) -> None:
    c = sqlite3.connect(bip)
    for a in (ONE, REP, OTHER):
        _wallet(c, a)
    t0 = NOW - timedelta(days=10)
    # ONE appears in one transfer only, and the wallets row has no observed time (log discovery).
    _transfer(c, "tx-one", OTHER, ONE, t0)
    # REP appears in three distinct transactions. One transfer lacks block_time and borrows
    # the transaction's block time.
    _transfer(c, "tx-r1", OTHER, REP, NOW - timedelta(days=5))
    _transfer(c, "tx-r2", REP, OTHER, None)
    c.execute(
        "INSERT INTO transactions (chain, tx_id, from_address, to_address, status, block_time) "
        "VALUES ('ethereum', 'tx-r2', ?, ?, 'success', ?)",
        (REP, OTHER, (NOW - timedelta(days=3)).isoformat()),
    )
    c.execute(
        "INSERT INTO transactions (chain, tx_id, from_address, to_address, status, block_time) "
        "VALUES ('ethereum', 'tx-r3', ?, ?, 'success', ?)",
        (REP, OTHER, (NOW - timedelta(days=1)).isoformat()),
    )
    c.commit()
    c.close()


# ------------------------------------------------------------------ wallet activity


def test_activity_counts_uses_and_fills_times_from_block_times(env: tuple[Path, Path]) -> None:
    root, bip = env
    _seed_activity(bip)
    wa = WalletActivity(root, bip)
    one = wa.summary("ethereum", ONE.upper().replace("0X", "0x"), now=NOW)
    assert one["observed_uses"] == 1
    assert one["use_class"] == "one_time"
    assert one["last_used_at"] == (NOW - timedelta(days=10)).isoformat()
    assert one["days_since_last_use"] == pytest.approx(10.0)

    rep = wa.summary("ethereum", REP, now=NOW)
    assert rep["observed_uses"] == 3
    assert rep["use_class"] == "repeat"
    assert rep["first_used_at"] == (NOW - timedelta(days=5)).isoformat()
    assert rep["last_used_at"] == (NOW - timedelta(days=1)).isoformat()
    assert rep["seconds_since_last_use"] == 86400
    assert rep["uses_without_block_time"] == 0


def test_transfer_without_transaction_row_still_counts_as_a_use(env: tuple[Path, Path]) -> None:
    root, bip = env
    c = sqlite3.connect(bip)
    _wallet(c, REP)
    _transfer(c, "log-1", OTHER, REP, NOW - timedelta(days=2))
    _transfer(c, "log-2", REP, OTHER, NOW - timedelta(days=1))
    c.commit()
    c.close()
    s = WalletActivity(root, bip).summary("ethereum", REP, now=NOW)
    assert s["observed_uses"] == 2
    assert s["use_class"] == "repeat"


def test_one_time_hidden_by_default_and_promoted_by_second_use(env: tuple[Path, Path]) -> None:
    root, bip = env
    _seed_activity(bip)
    wa = WalletActivity(root, bip)
    listed = wa.list_activity(chain="ethereum", now=NOW)
    addrs = {i["address"] for i in listed["items"]}
    assert ONE not in addrs
    assert REP in addrs
    assert listed["one_time_wallets_hidden"] >= 1

    shown = wa.list_activity(chain="ethereum", include_one_time=True, now=NOW)
    assert ONE in {i["address"] for i in shown["items"]}

    # The one-time wallet stays stored, and a second transaction promotes it.
    c = sqlite3.connect(bip)
    assert c.execute("SELECT COUNT(*) FROM wallets WHERE address=?", (ONE,)).fetchone()[0] == 1
    _transfer(c, "tx-one-second", ONE, OTHER, NOW - timedelta(hours=2))
    c.commit()
    c.close()
    promoted = WalletActivity(root, bip).list_activity(chain="ethereum", now=NOW)
    assert ONE in {i["address"] for i in promoted["items"]}
    assert WalletActivity(root, bip).summary("ethereum", ONE)["use_class"] == "repeat"


def test_max_days_since_last_use_filter(env: tuple[Path, Path]) -> None:
    root, bip = env
    _seed_activity(bip)
    c = sqlite3.connect(bip)
    old = "0x" + "5" * 40
    _wallet(c, old)
    _transfer(c, "old-1", OTHER, old, NOW - timedelta(days=60))
    _transfer(c, "old-2", old, OTHER, NOW - timedelta(days=50))
    c.commit()
    c.close()
    out = WalletActivity(root, bip).list_activity(
        chain="ethereum", max_days_since_last_use=7, now=NOW
    )
    addrs = {i["address"] for i in out["items"]}
    assert REP in addrs
    assert old not in addrs


# ------------------------------------------------------------------ PnL


def _seed_pnl(bip: Path) -> None:
    c = sqlite3.connect(bip)
    _wallet(c, REP)
    _wallet(c, ONE)
    h = NOW - timedelta(days=2)
    _transfer(c, "p1", POOL, REP, h, amount=str(100 * 10**18))
    _transfer(c, "p2", REP, POOL, h + timedelta(hours=1), amount=str(40 * 10**18))
    _transfer(c, "p3", POOL, ONE, h, amount=str(10 * 10**18))
    c.commit()
    c.close()
    intel = pnl_mod._connect(mt.intel_db_path(bip.parent.parent))
    with intel:
        intel.execute(
            "INSERT INTO intel_token_meta (chain, token, decimals, symbol, price_usd, "
            "price_source, fetched_at) VALUES ('ethereum', ?, 18, 'TOK', 2.0, 'test', ?)",
            (TOK, datetime.now(UTC).isoformat()),
        )
        for hours, price in ((0, 1.0), (1, 1.5)):
            intel.execute(
                "INSERT INTO intel_price_history (chain, token, hour_ts, price_usd, decimals, "
                "symbol, source, fetched_at) VALUES ('ethereum', ?, ?, ?, 18, 'TOK', 'test', ?)",
                (
                    TOK,
                    int((h + timedelta(hours=hours)).timestamp() // 3600 * 3600),
                    price,
                    datetime.now(UTC).isoformat(),
                ),
            )
    intel.close()


def test_pnl_includes_activity_and_leaderboard_hides_one_time(env: tuple[Path, Path]) -> None:
    root, bip = env
    _seed_pnl(bip)
    engine = WalletPnlEngine(root, bip, allow_network=False)
    single = engine.compute_wallet("ethereum", ONE)
    assert single["activity"]["use_class"] == "one_time"
    assert single["evidence_class"] == "bip_derived"
    engine.compute_wallet("ethereum", REP)
    lb = engine.leaderboard(limit=10)
    assert REP in {i["address"] for i in lb["items"]}
    assert ONE not in {i["address"] for i in lb["items"]}
    assert all("activity" in i for i in lb["items"])
    lb_all = engine.leaderboard(limit=10, include_one_time=True)
    assert ONE in {i["address"] for i in lb_all["items"]}


# ------------------------------------------------------------------ memecoins


def test_memecoin_history_and_repeat_early_buyers(env: tuple[Path, Path]) -> None:
    root, bip = env
    _seed_activity(bip)
    tracker = mt.MemecoinTracker(root, bip, fetcher=lambda url: {})
    conn = mt.connect_intel(mt.intel_db_path(root))
    with conn:
        conn.execute(
            "INSERT INTO intel_memecoins (chain, token_address, symbol, first_seen_at, "
            "last_seen_at, price_usd, momentum_score, early_buyers_tracked, seen_in_bip) "
            "VALUES ('ethereum', ?, 'MEME', ?, ?, 1.0, 50, 3, 1)",
            (TOK, NOW.isoformat(), NOW.isoformat()),
        )
        for i, price in enumerate((1.0, 1.5)):
            conn.execute(
                "INSERT INTO intel_memecoin_history (chain, token_address, observed_at, "
                "price_usd, momentum_score) VALUES ('ethereum', ?, ?, ?, 50)",
                (TOK, (NOW + timedelta(hours=i)).isoformat(), price),
            )
    conn.close()
    hist = tracker.history("ethereum", TOK)
    assert hist["count"] == 2
    assert hist["price_change_pct_over_history"] == pytest.approx(50.0)
    item = tracker.list_memecoins(chain="ethereum")["items"][0]
    assert item["market_feed"]["evidence_class"] == "external_claim"
    assert item["market_feed"]["price_usd"] == 1.0
    # Buyers among tracked wallets: OTHER (sender twice? count distinct), ONE, REP.
    onchain = item["onchain"]
    assert onchain["early_buyers_repeat"] + onchain["early_buyers_one_time_left_out"] >= 2
    assert onchain["early_buyers_one_time_left_out"] >= 1  # ONE is one-time
    assert item["early_buyers_tracked"] == 3  # existing field unchanged


# ------------------------------------------------------------------ market overview


def test_market_overview_fear_is_external_and_shifts_are_explained(
    env: tuple[Path, Path],
) -> None:
    root, bip = env
    _seed_activity(bip)
    c = sqlite3.connect(bip)
    payload = (
        '[{"value": 13, "classification": "Extreme Fear", "timestamp": "1798070400"},'
        '{"value": 40, "classification": "Fear", "timestamp": "1797552000"}]'
    )
    c.execute(
        "INSERT INTO external_intel_snapshots (provider, kind, payload_json, fetched_at) "
        "VALUES ('alternative_me', 'fear_greed', ?, ?)",
        (payload, NOW.isoformat()),
    )
    c.commit()
    c.close()
    out = MarketOverview(root, bip).overview(now=NOW)
    assert out["fear"]["value"] == 13
    assert out["fear"]["evidence_class"] == "external_claim"
    assert "outside" in out["fear"]["source"].lower()
    fear_flag = next(f for f in out["market_shifts"] if f["rule"] == "fear_change_7d")
    assert fear_flag["flagged"] is True
    assert fear_flag["inputs"]["change_points"] == -27
    assert "ethereum" in out["trends"]
    assert len(out["history"]) == 1


# ------------------------------------------------------------------ whales


def test_whale_threshold_snapshots_and_labels(env: tuple[Path, Path]) -> None:
    root, bip = env
    c = sqlite3.connect(bip)
    _wallet(c, REP)
    _wallet(c, ONE)
    _transfer(c, "w1", POOL, REP, NOW - timedelta(days=2), amount=str(1000 * 10**18))
    _transfer(c, "w2", POOL, REP, NOW - timedelta(days=1), amount=str(10 * 10**18))
    _transfer(c, "w3", POOL, ONE, NOW - timedelta(days=1), amount=str(5000 * 10**18))
    c.commit()
    c.close()
    intel = pnl_mod._connect(mt.intel_db_path(bip.parent.parent))
    with intel:
        intel.execute(
            "INSERT INTO intel_token_meta (chain, token, decimals, symbol, price_usd, "
            "price_source, fetched_at) VALUES ('ethereum', ?, 18, 'TOK', 100.0, 'test', ?)",
            (TOK, datetime.now(UTC).isoformat()),
        )
    intel.close()
    wp = WhalePositions(root, bip)
    wp.snapshot(min_value_usd=50_000)
    high = wp.list_whales(min_value_usd=1_000_000, refresh=True)
    assert high["total_matching"] == 0
    low = wp.list_whales(min_value_usd=50_000, refresh=True)
    assert low["min_value_usd"] == 50_000
    addrs = {i["address"] for i in low["items"]}
    assert REP in addrs
    assert ONE not in addrs  # one-time wallet excluded even with large holdings
    whale = next(i for i in low["items"] if i["address"] == REP)
    assert whale["holdings_value_usd"] == pytest.approx(101_000.0)
    assert whale["positions"][0]["holdings_evidence"] == "bip_derived"
    assert whale["positions"][0]["checked_on_chain"] is False
    assert low["previous_snapshot_at"] is not None


# ------------------------------------------------------------------ events, IPO, burns


def test_claim_kinds_separate_company_ipo_from_token_offering() -> None:
    assert classify_claim_kind("Acme files for an IPO on the Nasdaq") == "company_ipo"
    assert classify_claim_kind("New token IDO on launchpad next week") == "token_offering"
    assert classify_claim_kind("Project IPO public sale") == "token_offering"
    assert classify_claim_kind("Token unlock scheduled") == "unlock"
    assert classify_claim_kind("Exchange listing announced") == "listing"


def test_event_lanes_keep_past_launches_out_of_upcoming(env: tuple[Path, Path]) -> None:
    root, bip = env
    c = sqlite3.connect(bip)
    c.execute(
        "INSERT INTO pool_events (chain, pool, token0, token1, tx_id, block_time, protocol) "
        "VALUES ('ethereum', ?, ?, ?, 'pool-tx', ?, 'v2_like')",
        (LP, TOK, OTHER, (NOW - timedelta(days=1)).isoformat()),
    )
    c.commit()
    c.close()
    et = EventTracker(root, bip)
    et.record_claim(
        title="Launchpad IDO for NEW token",
        source="snapshot_or_web",
        source_ref="https://example.test/ido",
        scheduled_at=(NOW + timedelta(days=3)).isoformat(),
        published_at=NOW.isoformat(),
    )
    et.record_claim(
        title="Old token sale",
        source="web",
        scheduled_at=(NOW - timedelta(days=3)).isoformat(),
    )
    et.record_onchain_scheduled(
        chain="ethereum",
        event_kind="unlock",
        subject=TOK,
        scheduled_at=(NOW + timedelta(days=9)).isoformat(),
        source="timelock_state",
    )
    out = et.events(now=NOW)
    lanes = out["lanes"]
    assert lanes["onchain_scheduled"]["upcoming_count"] == 1
    claims = lanes["announced_claims"]["items"]
    assert all(e["evidence_class"] == "external_claim" for e in claims)
    future = next(e for e in claims if e["title"].startswith("Launchpad"))
    past = next(e for e in claims if e["title"].startswith("Old"))
    assert future["upcoming"] is True
    assert future["event_kind"] == "token_offering"
    assert past["upcoming"] is False
    recent = lanes["recent_chain_events"]["items"]
    launch = next(e for e in recent if e["subject"] == LP)
    assert launch["event_kind"] == "token_launch"
    assert launch["upcoming"] is False
    assert lanes["recent_chain_events"]["upcoming_count"] == 0


def test_burns_separate_lp_and_do_not_claim_value_increase(env: tuple[Path, Path]) -> None:
    root, bip = env
    c = sqlite3.connect(bip)
    t = NOW - timedelta(days=1)
    _transfer(c, "b1", REP, ZERO, t, amount=str(100 * 10**18), classification="burn")
    _transfer(c, "b2", ONE, DEAD, t + timedelta(hours=1), amount=str(50 * 10**18))
    _transfer(c, "b3", REP, None, t + timedelta(hours=2), amount=str(25 * 10**18))
    _transfer(c, "lp1", REP, DEAD, t, token=LP, amount=str(5 * 10**18))
    c.execute(
        "INSERT INTO pool_events (chain, pool, token0, token1, tx_id, block_time, protocol) "
        "VALUES ('ethereum', ?, ?, ?, 'pool-tx', ?, 'v2_like')",
        (LP, TOK, OTHER, t.isoformat()),
    )
    c.commit()
    c.close()
    intel = pnl_mod._connect(mt.intel_db_path(bip.parent.parent))
    hour = int(t.timestamp() // 3600 * 3600)
    with intel:
        for offset, price in ((-2, 1.0), (3, 2.0)):
            intel.execute(
                "INSERT INTO intel_price_history (chain, token, hour_ts, price_usd, source, "
                "fetched_at) VALUES ('ethereum', ?, ?, ?, 'test', ?)",
                (TOK, hour + offset * 3600, price, NOW.isoformat()),
            )
    intel.close()
    out = BurnTracker(root, bip).burns(supply_by_token={("ethereum", TOK): 1000.0})
    supply = out["token_supply_burns"]["items"]
    lp = out["lp_token_burns"]["items"]
    assert len(supply) == 1
    assert supply[0]["token"] == TOK
    assert supply[0]["burn_count"] == 3
    assert supply[0]["amount_burned"] == pytest.approx(175.0)
    assert supply[0]["share_of_supply_pct"] == pytest.approx(17.5)
    assert supply[0]["burn_sender_count"] == 2
    assert supply[0]["value_effect"] == "unproven"
    obs = [b["price_observation"] for b in supply[0]["burns"] if b["price_observation"]]
    assert obs
    assert all(o["link_to_price"] == "unproven" for o in obs)
    assert len(lp) == 1
    assert lp[0]["token"] == LP
    assert lp[0]["burn_kind"] == "lp_token_burn"
    assert any("does not claim" in n for n in out["notes"])


# ------------------------------------------------------------------ ecosystems


def test_upcoming_ecosystem_search_two_lanes(env: tuple[Path, Path]) -> None:
    root, bip = env
    c = sqlite3.connect(bip)
    c.execute(
        "INSERT INTO web_intel_documents (url, title, description, published_at) VALUES "
        "('https://example.test/a', 'Upcoming mainnet launch and ecosystem grants', '', ?)",
        (NOW.isoformat(),),
    )
    c.execute(
        "INSERT INTO web_intel_documents (url, title, description, published_at) VALUES "
        "('https://example.test/b', 'Unrelated security article', 'ecosystem grant', ?)",
        (NOW.isoformat(),),
    )
    for i in range(3):
        c.execute(
            "INSERT INTO signals (detector_id, chain, subject_kind, subject_ref, title, "
            "observed_at, explanation_json) VALUES ('new_contract_deployment', 'ethereum', "
            "'contract', ?, 'New contract deployed', ?, ?)",
            (
                "0x" + f"{i + 6}" * 40,
                (NOW - timedelta(days=1)).isoformat(),
                '{"observed": {"deployer": "' + DEPLOYER + '"}}',
            ),
        )
    c.commit()
    c.close()
    out = EcosystemSearch(root, bip).search(days=14, now=NOW)
    claims = out["lanes"]["outside_claims"]["items"]
    assert len(claims) == 1
    assert claims[0]["evidence_class"] == "external_claim"
    assert claims[0]["source_ref"] == "https://example.test/a"
    signs = out["lanes"]["onchain_early_signs"]["items"]
    assert signs[0]["deployer"] == DEPLOYER
    assert signs[0]["new_contracts"] == 3
    assert signs[0]["interpretation"] == "early_activity_sign"
    assert out["model_predictions_included"] is False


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


def test_tracking_endpoints(client: TestClient, settings: Settings) -> None:
    root = settings.resolved_data_root
    bip = root / "operational" / settings.database.filename
    c = sqlite3.connect(bip)
    for a in (ONE, REP, OTHER):
        c.execute(
            "INSERT INTO wallets (chain, address, first_provenance_json, created_at) "
            "VALUES ('ethereum', ?, '{}', ?)",
            (a, NOW.isoformat()),
        )
    t0 = NOW - timedelta(days=10)
    rows = [
        ("tx-one", OTHER, ONE, t0),
        ("tx-r1", OTHER, REP, NOW - timedelta(days=5)),
        ("tx-r2", REP, OTHER, NOW - timedelta(days=3)),
        ("tx-r3", REP, OTHER, NOW - timedelta(days=1)),
    ]
    for tx, frm, to, when in rows:
        c.execute(
            "INSERT INTO transfers (chain, tx_id, event_key, block_number, standard, token, "
            "from_address, to_address, amount_raw, decimals, classification, provenance_json, "
            "stored_at, block_time) VALUES ('ethereum', ?, ?, 1, 'erc20', ?, ?, ?, '1', 18, "
            "'unclassified', '{}', ?, ?)",
            (tx, tx, TOK, frm, to, NOW.isoformat(), when.isoformat()),
        )
    c.commit()
    c.close()
    r = client.get(f"{API}/intel/wallets/ethereum/{REP}/activity-summary")
    assert r.status_code == 200, r.text
    assert r.json()["use_class"] == "repeat"
    r = client.get(f"{API}/intel/wallets/activity", params={"chain": "ethereum"})
    assert r.status_code == 200, r.text
    assert ONE not in {i["address"] for i in r.json()["items"]}
    assert (
        client.get(f"{API}/intel/wallets/ethereum/{'0x' + '9' * 40}/activity-summary").status_code
        == 404
    )
    for path in (
        "/intel/market/overview?record=false",
        "/intel/whales",
        "/intel/events",
        "/intel/burns",
        "/intel/ecosystems/upcoming",
        f"/intel/memecoins/ethereum/{TOK}/history",
    ):
        r = client.get(f"{API}{path}")
        assert r.status_code == 200, (path, r.text)
    assert client.get(f"{API}/intel/events", params={"lane": "future"}).status_code == 422
    r = client.get(f"{API}/intel/events")
    assert set(r.json()["lanes"]) == {
        "onchain_scheduled",
        "announced_claims",
        "recent_chain_events",
    }


def test_existing_wallet_listing_unchanged_shape(client: TestClient) -> None:
    r = client.get(f"{API}/wallets")
    assert r.status_code == 200

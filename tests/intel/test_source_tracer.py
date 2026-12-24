"""Unit and integration tests for bot-vs-exchange classification, multi-hop source tracing, and PublicNode Solana wiring."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select

from bip.config.settings import Settings
from bip.db import schema
from bip.db.engine import create_db_engine, migrate
from bip.db.repository import Repository
from bip.intel.source_tracer import (
    KNOWN_BRIDGES_RELAYERS_ETH,
    KNOWN_DEX_ROUTERS_ETH,
    ObservedTx,
    SourceWalletTracer,
    WalletObservation,
    classify_high_volume_wallet,
)
from bip.providers.registry import load_registry, resolve_endpoint


def _make_repo(tmp_path: Path) -> tuple[Repository, Settings]:
    settings = Settings(data_root=tmp_path)
    engine = create_db_engine(settings)
    migrate(engine)
    return Repository(engine), settings


def test_classify_exchange_hot_wallet() -> None:
    out_txs = tuple(
        ObservedTx(
            tx_hash=f"0xout{i}",
            from_address="0x1111111111111111111111111111111111111111",
            to_address=f"0x22222222222222222222222222222222222222{i:02x}",
            value_native=10.0,
            timestamp_s=1700000000 + i * 120,
            has_calldata=False,
        )
        for i in range(12)
    )
    obs = WalletObservation(
        chain="ethereum",
        address="0x1111111111111111111111111111111111111111",
        tx_count=500_000,
        native_balance=4_200.0,
        token_holdings_count=60,
        outgoing_txs=out_txs,
    )
    res = classify_high_volume_wallet(obs)
    assert res.role == "exchange_hot_wallet"
    assert res.confidence >= 0.70
    assert "exchange_hot_wallet" in res.taxonomy_labels


def test_classify_exchange_sweeper() -> None:
    in_txs = tuple(
        ObservedTx(
            tx_hash=f"0xin{i}",
            from_address=f"0x33333333333333333333333333333333333333{i:02x}",
            to_address="0x4444444444444444444444444444444444444444",
            value_native=1.25,
            timestamp_s=1700000000 + i * 30,
        )
        for i in range(10)
    )
    out_txs = (
        ObservedTx(
            tx_hash="0xsweep1",
            from_address="0x4444444444444444444444444444444444444444",
            to_address="0x5555555555555555555555555555555555555555",
            value_native=12.4,
            timestamp_s=1700000400,
        ),
    )
    obs = WalletObservation(
        chain="ethereum",
        address="0x4444444444444444444444444444444444444444",
        tx_count=45_000,
        native_balance=0.15,
        incoming_txs=in_txs,
        outgoing_txs=out_txs,
    )
    res = classify_high_volume_wallet(obs)
    assert res.role == "exchange_sweeper"
    assert res.confidence >= 0.60


def test_classify_mev_arb_bot() -> None:
    router = next(iter(KNOWN_DEX_ROUTERS_ETH))
    out_txs = tuple(
        ObservedTx(
            tx_hash=f"0xarb{i}",
            from_address="0x6666666666666666666666666666666666666666",
            to_address=router,
            value_native=0.0,
            timestamp_s=1700000000 + i * 12,
            has_calldata=True,
        )
        for i in range(10)
    )
    obs = WalletObservation(
        chain="ethereum",
        address="0x6666666666666666666666666666666666666666",
        tx_count=220_000,
        native_balance=3.5,
        outgoing_txs=out_txs,
    )
    res = classify_high_volume_wallet(obs)
    assert res.role == "mev_arb_bot"
    assert res.confidence >= 0.70
    assert "automated_bot" in res.taxonomy_labels


def test_classify_bridge_or_relayer() -> None:
    bridge = next(iter(KNOWN_BRIDGES_RELAYERS_ETH))
    out_txs = tuple(
        ObservedTx(
            tx_hash=f"0xbr{i}",
            from_address="0x7777777777777777777777777777777777777777",
            to_address=bridge,
            value_native=0.01,
            timestamp_s=1700000000 + i * 90,
            has_calldata=True,
        )
        for i in range(6)
    )
    obs = WalletObservation(
        chain="ethereum",
        address="0x7777777777777777777777777777777777777777",
        tx_count=85_000,
        native_balance=4.2,
        outgoing_txs=out_txs,
    )
    res = classify_high_volume_wallet(obs)
    assert res.role == "bridge_or_relayer"
    assert res.confidence >= 0.45


def test_classify_unknown_when_no_evidence() -> None:
    obs = WalletObservation(
        chain="ethereum",
        address="0x8888888888888888888888888888888888888888",
        tx_count=150_000,
        native_balance=1.0,
    )
    res = classify_high_volume_wallet(obs)
    assert res.role == "unknown_high_volume"
    assert res.confidence < 0.35


def test_multihop_trace_cycle_protection_clustering_and_persistence(tmp_path: Path) -> None:
    repo, settings = _make_repo(tmp_path)
    w1 = "0x1000000000000000000000000000000000000001"
    w2 = "0x1000000000000000000000000000000000000002"
    mid = "0x2000000000000000000000000000000000000001"
    root = "0x9000000000000000000000000000000000000009"
    cyc_a = "0x300000000000000000000000000000000000000a"
    cyc_b = "0x300000000000000000000000000000000000000b"

    # Seed watchlist + transfers in SQLite
    wl = repo.create_watchlist("default", "test watchlist")
    repo.add_watchlist_entry(wl.id, "ethereum", w1, note="high-vol-1")
    repo.add_watchlist_entry(wl.id, "ethereum", w2, note="high-vol-2")
    repo.add_watchlist_entry(wl.id, "ethereum", cyc_a, note="cycle-wallet")

    tr = schema.transfers
    with repo.transaction() as conn:
        rows = [
            # root -> mid -> w1 and root -> w2 (shared source wallet!)
            dict(chain="ethereum", tx_id="0xt1", event_key="e1", block_number=20_000_000, standard="native", token="ETH", from_address=root, to_address=mid, amount_raw=str(500 * 10**18), decimals=18, classification="native_transfer", provenance_json="{}", stored_at=datetime.now(timezone.utc)),
            dict(chain="ethereum", tx_id="0xt2", event_key="e2", block_number=20_000_000, standard="native", token="ETH", from_address=mid, to_address=w1, amount_raw=str(200 * 10**18), decimals=18, classification="native_transfer", provenance_json="{}", stored_at=datetime.now(timezone.utc)),
            dict(chain="ethereum", tx_id="0xt3", event_key="e3", block_number=20_000_000, standard="native", token="ETH", from_address=root, to_address=w2, amount_raw=str(300 * 10**18), decimals=18, classification="native_transfer", provenance_json="{}", stored_at=datetime.now(timezone.utc)),
            # cycle: cyc_a <-> cyc_b
            dict(chain="ethereum", tx_id="0xt4", event_key="e4", block_number=20_000_000, standard="native", token="ETH", from_address=cyc_b, to_address=cyc_a, amount_raw=str(5 * 10**18), decimals=18, classification="native_transfer", provenance_json="{}", stored_at=datetime.now(timezone.utc)),
            dict(chain="ethereum", tx_id="0xt5", event_key="e5", block_number=20_000_000, standard="native", token="ETH", from_address=cyc_a, to_address=cyc_b, amount_raw=str(5 * 10**18), decimals=18, classification="native_transfer", provenance_json="{}", stored_at=datetime.now(timezone.utc)),
        ]
        for r in rows:
            conn.execute(tr.insert().values(**r))

    fake_states = {
        w1: (250_000, 900.0, False),
        w2: (240_000, 850.0, False),
        mid: (40_000, 120.0, False),
        root: (1_200, 85_000.0, False),  # cold_wallet_or_treasury!
        cyc_a: (120_000, 5.0, False),
        cyc_b: (110_000, 5.0, False),
    }

    class _NoopHub:
        def get_ethplorer_address_transactions(self, address: str, *, limit: int = 50, ttl_s: float = 300.0):
            return []

    tracer = SourceWalletTracer(
        repo,
        settings,
        hub=_NoopHub(),  # type: ignore[arg-type]
        rpc_batch_fn=lambda addrs: {a: fake_states[a] for a in addrs if a in fake_states},
        ethplorer_pace_s=0.0,
    )
    batch = tracer.trace_watchlist_high_volume(
        chain="ethereum", min_tx_count=100_000, max_wallets=10, max_hops=4, persist=True, use_external=True
    )
    assert batch["high_volume_traced"] == 3

    # Verify w1 and w2 consolidated into the same source-wallet cluster rooted at `root`
    root_clusters = [c for c in batch["clusters"] if c["source_wallet"] == root]
    assert len(root_clusters) == 1
    assert set(root_clusters[0]["traced_watchlist_wallets"]) == {w1, w2}

    # Verify watchlist entries were NOT removed
    with repo.transaction() as conn:
        wl_count = conn.execute(select(schema.watchlist_entries.c.id)).all()
        assert len(wl_count) == 3
        # Verify inferred labels & observed funded_by edges & snapshots persisted
        labels = conn.execute(
            select(schema.wallet_labels.c.status).where(schema.wallet_labels.c.source == "bip:source_tracer")
        ).all()
        assert labels and all(r[0] == 'inferred' for r in labels)
        edges = conn.execute(
            select(schema.entity_relationships.c.target_ref).where(schema.entity_relationships.c.kind == "funded_by")
        ).all()
        assert any(r[0] == root for r in edges)

    persisted = tracer.list_persisted_traces(chain='ethereum')
    assert persisted["count"] == 3


def test_publicnode_solana_endpoint_resolves_with_and_without_env() -> None:
    reg = load_registry()
    spec = reg.get("publicnode-sol")
    assert spec is not None
    # Built-in fallback works even when .env is not loaded
    res_default = resolve_endpoint(spec, {})
    assert res_default.endpoint is not None
    assert res_default.endpoint.host == "solana-rpc.publicnode.com"
    assert res_default.configuration == "not_required"
    # Explicit env var still overrides cleanly
    res_env = resolve_endpoint(spec, {"BIP_PROVIDER_PUBLICNODE_SOL_URL": "https://solana-rpc.publicnode.com"})
    assert res_env.endpoint is not None
    assert res_env.configuration == "configured"

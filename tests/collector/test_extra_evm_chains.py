"""Base, Arbitrum One and BNB Smart Chain through the EVM path.

All chain data here is SYNTHETIC: fake nodes serve invented blocks and transactions.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from bip.chains.common import SourceInfo
from bip.chains.ethereum import parse as eth
from bip.chains.identity import EXPECTED_IDENTITY
from bip.contracts.blockchain import EVM_CHAINS, KNOWN_CHAINS, is_evm_chain
from bip.contracts.provenance import Finality
from bip.discovery.detectors import DETECTORS
from bip.ingest.backfill import VERSIONS
from bip.ingest.collector import ChainCollector
from bip.ml import taxonomy
from bip.providers.state import ProviderStateStore
from tests.security.helpers import API, Rig
from tests.stage2.fakes import FakeEthNode, addr, h32

EXTRA = {
    "base": ("0x2105", ("base-mainnet-public", "publicnode-base")),
    "arbitrum": ("0xa4b1", ("arbitrum-one-public", "publicnode-arb")),
    "bnb": ("0x38", ("bnb-public", "publicnode-bnb")),
}
HOSTS = {
    "base-mainnet-public": "mainnet.base.org",
    "publicnode-base": "base-rpc.publicnode.com",
    "arbitrum-one-public": "arb1.arbitrum.io",
    "publicnode-arb": "arbitrum-one-rpc.publicnode.com",
    "bnb-public": "bsc-dataseed.binance.org",
    "publicnode-bnb": "bsc-rpc.publicnode.com",
}
ETH = 10**18
NODES: dict[int, FakeEthNode] = {}


def test_registry_helpers_follow_known_chains() -> None:
    assert set(EVM_CHAINS) == {"ethereum", "base", "arbitrum", "bnb"}
    assert is_evm_chain("base")
    assert is_evm_chain("arbitrum")
    assert is_evm_chain("bnb")
    assert not is_evm_chain("solana")
    assert not is_evm_chain("dogecoin")
    assert {c: KNOWN_CHAINS[c].evm_chain_id for c in EXTRA} == {
        "base": 8453,
        "arbitrum": 42161,
        "bnb": 56,
    }
    for chain, (hex_id, _) in EXTRA.items():
        assert EXPECTED_IDENTITY[chain].expected == hex_id


def test_parsers_stamp_the_requested_evm_chain_and_default_to_ethereum() -> None:
    src = SourceInfo(
        "publicnode-eth", "eth_getTransactionByHash", datetime(2026, 11, 3, tzinfo=UTC), "a" * 64
    )
    tx = {
        "hash": h32(0x1),
        "blockNumber": "0x10",
        "blockHash": h32(0x2),
        "transactionIndex": "0x0",
        "from": addr(0xA),
        "to": addr(0xB),
        "value": hex(5 * ETH),
        "nonce": "0x1",
    }
    assert (
        eth.parse_transaction(
            tx, None, block_time=None, src=src, finality=Finality.FINALIZED
        ).tx.chain
        == "ethereum"
    )
    for chain in EXTRA:
        parsed = eth.parse_transaction(
            tx, None, block_time=None, src=src, finality=Finality.FINALIZED, chain=chain
        )
        assert parsed.tx.chain == chain
        assert parsed.tx.provenance.chain == chain
        native = eth.native_transfer(parsed)
        assert native is not None
        assert native.chain == chain
        assert native.from_address.chain == chain


def test_backfill_versions_and_detectors_cover_every_evm_chain() -> None:
    for chain in EVM_CHAINS:
        assert chain in VERSIONS
    by_id = {d.info.id: d.info.chains for d in DETECTORS}
    for det in (
        "new_liquidity_pool",
        "new_token_activity",
        "pool_reserve_change",
        "holder_concentration",
    ):
        assert set(EVM_CHAINS) <= set(by_id[det]), det
    assert set(KNOWN_CHAINS) <= set(by_id["common_funding_source"])
    assert "solana" not in by_id["new_liquidity_pool"]
    for chain in EXTRA:
        assert taxonomy.account_types_for(chain), chain
        assert len(taxonomy.roles_for(chain)) == len(taxonomy.roles_for("ethereum")) - 1


@pytest.fixture
def rig(tmp_path: Path) -> Iterator[Rig]:
    r = Rig(
        tmp_path,
        mode="disabled",
        settings={"collector": {"initial_lookback_blocks": 5, "blocks_per_run": 5}},
    )
    yield r
    r.dispose()


def _serve(rig: Rig, chain: str) -> FakeEthNode:
    hex_id, providers = EXTRA[chain]
    node = FakeEthNode(chain_id=hex_id)
    nodes = dict(rig.transport.nodes)
    for pid in providers:
        nodes[HOSTS[pid]] = node.handle
    rig.transport.nodes = nodes
    NODES[id(rig)] = node
    state = ProviderStateStore(rig.repo)
    for pid in providers:
        state.set_enabled(pid, True, "test")
    return node


def _rows(rig: Rig, sql: str, **params: object) -> list[tuple[object, ...]]:
    with rig.engine.connect() as conn:
        return [tuple(r) for r in conn.execute(text(sql), params).all()]


@pytest.mark.parametrize("chain", sorted(EXTRA))
def test_collector_stores_extra_evm_chain_rows_under_that_chain(rig: Rig, chain: str) -> None:
    node = _serve(rig, chain)
    n = node.head - 64
    node.add_block_tx(n - 2, h32(0x501), addr(0xD1), None, 0, contract=addr(0xC1))
    node.add_block_tx(n - 1, h32(0x502), addr(0xA1), addr(0xB1), 50 * ETH)
    m = ChainCollector(_router(rig), rig.repo, rig.settings, chain=chain).run()
    assert m["status"] == "succeeded", m
    assert m["blocks_scanned"] == 5
    chains = {r[0] for r in _rows(rig, "SELECT DISTINCT chain FROM blocks")}
    assert chains == {chain}
    tx_chains = {r[0] for r in _rows(rig, "SELECT DISTINCT chain FROM transactions")}
    assert tx_chains == {chain}
    assert _rows(rig, "SELECT COUNT(*) FROM transactions WHERE chain = 'ethereum'")[0][0] == 0
    transfers = _rows(rig, "SELECT DISTINCT chain FROM transfers")
    assert transfers
    assert {r[0] for r in transfers} == {chain}
    networks = {r[0] for r in _rows(rig, "SELECT DISTINCT network FROM transactions")}
    assert networks == {KNOWN_CHAINS[chain].network}
    assert rig.repo.get_meta(f"collector:{chain}:last_block") is not None
    assert rig.repo.get_meta("collector:ethereum:last_block") is None


def _router(rig: Rig):  # type: ignore[no-untyped-def]
    from bip.providers.registry import default_registry
    from bip.router.router import ProviderRouter

    return ProviderRouter(
        default_registry(),
        rig.settings,
        rig.transport,
        ProviderStateStore(rig.repo),
        environ={},
        sleep=lambda _s: None,
    )


def test_extra_chains_stay_off_by_default_and_open_with_the_scan_flag(tmp_path: Path) -> None:
    off = Rig(tmp_path / "off", mode="disabled")
    try:
        with TestClient(off.app) as c:
            for chain in EXTRA:
                assert c.get(f"{API}/chains/{chain}/latest-block").status_code == 422
            listed = {row["chain"] for row in c.get(f"{API}/chains").json()}
            assert listed == {"ethereum", "solana"}
    finally:
        off.dispose()
    on = Rig(
        tmp_path / "on",
        mode="disabled",
        settings={"workers": {"extra_evm_scan_enabled": True}},
    )
    try:
        for chain in EXTRA:
            _serve(on, chain)
        with TestClient(on.app) as c:
            listed = {row["chain"] for row in c.get(f"{API}/chains").json()}
            assert listed == {"ethereum", "solana", "base", "arbitrum", "bnb"}
            for chain, (_hex_id, _) in EXTRA.items():
                r = c.get(f"{API}/chains/{chain}/latest-block")
                assert r.status_code == 200, r.text
                body = r.json()
                assert body["chain"] == chain
                assert body["identity"] == EXPECTED_IDENTITY[chain].label
            assert c.get(f"{API}/chains/dogecoin/latest-block").status_code == 422
            assert c.get(f"{API}/ml/models").status_code == 200
    finally:
        on.dispose()


def test_wallet_ingestion_keeps_the_requested_evm_chain(rig: Rig) -> None:
    chain = "arbitrum"
    _serve(rig, chain)
    node = NODES[id(rig)]
    from bip.ingest.wallet import WalletIngestor

    run_id = WalletIngestor(_router(rig), rig.repo, rig.settings).run(chain, node.wallet, 10)
    runs = _rows(rig, "SELECT chain, status FROM ingestion_runs WHERE id = :i", i=run_id)
    assert runs
    assert runs[0][0] == chain
    stored = {r[0] for r in _rows(rig, "SELECT DISTINCT chain FROM transactions")}
    assert "ethereum" not in stored
    if stored:
        assert stored == {chain}
    assert {r[0] for r in _rows(rig, "SELECT DISTINCT chain FROM blocks")} <= {chain}


def test_relevance_index_reads_case_subjects_without_a_cases_subject_column(rig: Rig) -> None:
    from bip.storage.historical_store import RelevanceIndex

    idx = RelevanceIndex.load(rig.repo, "base")
    assert idx.chain == "base"

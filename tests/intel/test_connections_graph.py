"""Visual connections graph API (read-only, bounded). SYNTHETIC rows only."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, insert

from bip.api.app import create_app
from bip.config import Settings, load_settings
from bip.db import schema
from bip.db.engine import create_db_engine
from bip.db.repository import Repository

API = "/api/v1"
T0 = datetime(2026, 12, 1, tzinfo=UTC)


def a(n: int) -> str:
    return "0x" + f"{n:040x}"


W1, W2, W3, FUNDER, EXCH, TOKEN, CONTRACT = (a(i) for i in range(1, 8))
SOL = "8Gj3puMfSs2ZzQDKqZea5LNjVkijFGGbLy1CwXDxyHWe"
SOL2 = "CZRFdsV2xeM1QkRx6QXyLJnTfrvJnxe66wryzgjwDhEq"


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return load_settings(data_root=tmp_path / "data", env="test")


@pytest.fixture
def engine(settings: Settings) -> Iterator[Engine]:
    e = create_db_engine(settings)
    with Repository(e).transaction() as conn:
        rows = [
            ("ethereum", W1, W2, "native", None, 10**18),
            ("ethereum", W1, W2, "native", None, 2 * 10**18),
            ("ethereum", W2, W3, "native", None, 10**18),
            ("ethereum", FUNDER, W1, "native", None, 5 * 10**18),
            ("ethereum", EXCH, W3, "native", None, 3 * 10**18),
            ("ethereum", W3, EXCH, "erc20", TOKEN, 10),
            ("solana", SOL, SOL2, "native", None, 10**9),
        ]
        for i, (chain, src, dst, std, tok, amt) in enumerate(rows):
            conn.execute(
                insert(schema.transfers).values(
                    chain=chain,
                    tx_id=("0x" + f"{i + 1:064x}") if chain == "ethereum" else f"sig{i}",
                    event_key=f"log:{i}",
                    **({"block_number": 100 + i} if chain == "ethereum" else {"slot": 100 + i}),
                    block_time=T0,
                    standard=std,
                    token=tok,
                    from_address=src,
                    to_address=dst,
                    amount_raw=str(amt),
                    decimals=18 if chain == "ethereum" else 9,
                    classification="unclassified",
                    provenance_json="{}",
                    stored_at=T0,
                )
            )
        wl = conn.execute(
            insert(schema.watchlists).values(
                name="w", description=None, created_at=T0, updated_at=T0
            )
        ).inserted_primary_key
        assert wl is not None
        conn.execute(
            insert(schema.watchlist_entries).values(
                watchlist_id=int(wl[0]), chain="ethereum", address=W1, note="seed", added_at=T0
            )
        )
        conn.execute(
            insert(schema.wallet_labels).values(
                chain="ethereum",
                address=EXCH,
                dimension="behavioural_role",
                label="exchange_hot_wallet",
                value=True,
                status="inferred",
                source="test",
                observed_at=T0,
                data_kind="real",
                created_at=T0,
            )
        )
        for kind, sk, s, tk, t, basis in [
            ("funded_by", "wallet", W2, "wallet", FUNDER, "observed"),
            ("deployed_by", "contract", CONTRACT, "wallet", W3, "observed"),
        ]:
            conn.execute(
                insert(schema.entity_relationships).values(
                    chain="ethereum",
                    kind=kind,
                    source_kind=sk,
                    source_ref=s,
                    target_kind=tk,
                    target_ref=t,
                    basis=basis,
                    confidence=0.7,
                    weight=2,
                    status="active",
                    note=None,
                    first_seen_at=T0,
                    last_seen_at=T0,
                )
            )
        for ref, kind in [(TOKEN, "token"), (CONTRACT, "contract")]:
            conn.execute(
                insert(schema.entities).values(
                    chain="ethereum", ref=ref, kind=kind, created_at=T0, updated_at=T0
                )
            )
    yield e
    e.dispose()


@pytest.fixture
def client(settings: Settings, engine: Engine) -> Iterator[TestClient]:
    with TestClient(create_app(settings)) as c:
        yield c


def get(client: TestClient, **params: object) -> dict[str, object]:
    r = client.get(f"{API}/graph/connections", params=params)
    assert r.status_code == 200, r.text
    return r.json()


def test_overview_returns_watched_network(client: TestClient) -> None:
    d = get(client)
    assert d["mode"] == "overview"
    ids = {n["id"] for n in d["nodes"]}  # type: ignore[union-attr]
    assert f"ethereum:{W1}" in ids
    assert any(n["watched"] for n in d["nodes"])  # type: ignore[union-attr]
    assert {n["chain"] for n in d["nodes"]} == {"ethereum", "solana"}  # type: ignore[union-attr]
    kinds = {e["kind"] for e in d["edges"]}  # type: ignore[union-attr]
    assert {"transfer", "funding_source", "entity_member", "token_interaction"} <= kinds
    funding = next(e for e in d["edges"] if e["kind"] == "funding_source")  # type: ignore[union-attr]
    assert funding["source"] == f"ethereum:{FUNDER}"
    assert funding["target"] == f"ethereum:{W2}"
    dep = next(e for e in d["edges"] if e["kind"] == "entity_member")  # type: ignore[union-attr]
    assert dep["source"] == f"ethereum:{W3}"
    assert dep["target"] == f"ethereum:{CONTRACT}"
    exch = next(n for n in d["nodes"] if n["address"] == EXCH)  # type: ignore[union-attr]
    assert exch["kind"] == "exchange"
    assert "exchange_hot_wallet" in exch["labels"]
    transfer = next(
        e
        for e in d["edges"]  # type: ignore[union-attr]
        if e["kind"] == "transfer"
        and e["source"] == f"ethereum:{W1}"
        and e["target"] == f"ethereum:{W2}"
    )
    assert transfer["tx_count"] == 2
    assert transfer["total_value"] == pytest.approx(3.0)


def test_focus_depth_and_chain_filter(client: TestClient) -> None:
    d1 = get(client, address=W1.upper().replace("0X", "0x"), depth=1)
    assert d1["mode"] == "focus"
    ids1 = {n["address"] for n in d1["nodes"]}  # type: ignore[union-attr]
    assert W1 in ids1
    assert W2 in ids1
    assert FUNDER in ids1
    assert W3 not in ids1  # two hops away
    d2 = get(client, address=W1, depth=2)
    ids2 = {n["address"] for n in d2["nodes"]}  # type: ignore[union-attr]
    assert W3 in ids2
    sol = get(client, chain="solana")
    assert {n["chain"] for n in sol["nodes"]} == {"solana"}  # type: ignore[union-attr]


def test_edge_type_filter_limits_and_bounds(client: TestClient) -> None:
    d = get(client, edge_types="funding")
    assert {e["kind"] for e in d["edges"]} == {"funding_source"}  # type: ignore[union-attr]
    small = get(client, limit=3, max_edges=2)
    assert len(small["nodes"]) <= 3
    assert len(small["edges"]) <= 2
    assert client.get(f"{API}/graph/connections", params={"limit": 500}).status_code == 422
    assert client.get(f"{API}/graph/connections", params={"depth": 3}).status_code == 422
    assert client.get(f"{API}/graph/connections", params={"edge_types": "bogus"}).status_code in (
        400,
        422,
    )
    assert client.get(f"{API}/graph/connections", params={"chain": "bitcoin"}).status_code == 422


def test_label_search_and_unknown_focus(client: TestClient) -> None:
    d = get(client, q="exchange")
    assert d["mode"] == "focus"
    assert d["focus"]["address"] == EXCH
    miss = get(client, q="no-such-label-xyz")
    assert miss["mode"] == "unresolved"
    assert miss["nodes"] == []
    lonely = get(client, address=a(999))
    assert lonely["mode"] == "focus"
    assert len(lonely["nodes"]) == 1


def test_read_only(client: TestClient, engine: Engine) -> None:
    from sqlalchemy import func, select

    def snapshot() -> list[int]:
        with engine.connect() as conn:
            return [
                int(conn.execute(select(func.count()).select_from(t)).scalar_one())
                for t in (schema.transfers, schema.entity_relationships, schema.wallets)
            ]

    before = snapshot()
    get(client, depth=2)
    assert snapshot() == before

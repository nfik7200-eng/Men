"""Cluster API and service over a real (temporary) database, with the golden ledger stored."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, insert

from bip.api.access import required_role
from bip.api.app import create_app
from bip.config import Settings, load_settings
from bip.db import schema
from bip.db.engine import create_db_engine
from bip.db.repository import Repository
from bip.intel.cluster_service import ClusterBusyError, ClusterService
from tests.api.conftest import roomy_guard
from tests.intel.test_clusters import A1, W1, F, R, X, ledger

API = "/api/v1"


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return load_settings(data_root=tmp_path / "data", env="test")


@pytest.fixture
def engine(settings: Settings) -> Iterator[Engine]:
    e = create_db_engine(settings)
    rows = ledger()
    with Repository(e).transaction() as conn:
        for i, x in enumerate(rows):
            conn.execute(
                insert(schema.transfers).values(
                    chain="ethereum",
                    tx_id=x.tx_id,
                    event_key=f"log:{i}",
                    block_number=x.position,
                    block_time=x.time,
                    standard="erc20" if x.asset else "native",
                    token=x.asset,
                    from_address=x.sender,
                    to_address=x.recipient,
                    amount_raw=str(x.amount),
                    decimals=x.decimals,
                    classification=x.classification,
                    provenance_json="{}",
                    stored_at=x.time,
                )
            )
        conn.execute(
            insert(schema.wallet_labels).values(
                chain="ethereum",
                address=R,
                dimension="account_type",
                label="smart_contract",
                value=1,
                status="verified",
                source="test",
                observed_at=rows[0].time,
                data_kind="real",
                created_at=rows[0].time,
            )
        )
    yield e
    e.dispose()


def test_the_service_finds_the_golden_clusters_from_stored_rows(engine: Engine) -> None:
    out = ClusterService(Repository(engine)).overview("ethereum", "probable", 50)
    sizes = sorted(c["size"] for c in out["clusters"])
    assert sizes == [2, 3, 4]
    assert out["deposit_addresses"] == 2
    assert out["coverage"]["transfers_scanned"] == len(ledger())
    assert out["class_totals"]["cex_deposit"] == 3
    assert "never a statement of who" in out["statement"]


def test_a_row_cap_marks_the_result_truncated(engine: Engine) -> None:
    out = ClusterService(Repository(engine), max_rows=10).overview("ethereum", "probable", 50)
    assert out["coverage"]["truncated"] is True


def test_expand_ingests_the_seed_then_non_hub_counterparties(engine: Engine) -> None:
    calls: list[str] = []

    def ingest(address: str) -> dict[str, Any]:
        calls.append(address)
        return {"status": "succeeded", "rpc_calls": 3}

    out = ClusterService(Repository(engine)).expand("ethereum", F, 2, ingest)
    assert calls[0] == F
    assert len(calls) == 3  # the seed and two counterparties
    assert X not in calls  # hubs are never expanded
    assert out["rpc_calls"] == 9


def test_only_one_expansion_runs_at_a_time(engine: Engine) -> None:
    svc = ClusterService(Repository(engine))
    svc._expand_lock.acquire()  # pyright: ignore[reportPrivateUsage]
    with pytest.raises(ClusterBusyError):
        svc.expand("ethereum", F, 1, lambda _a: {})


def test_api_overview_detail_and_roles(settings: Settings, engine: Engine) -> None:
    app = create_app(settings, engine=engine, disk_guard=roomy_guard(settings.resolved_data_root))
    with TestClient(app) as c:
        out = c.get(f"{API}/clusters/ethereum").json()
        assert out["data_origin"]
        assert out["level"] == "probable"
        big = max(out["clusters"], key=lambda cl: cl["size"])
        detail = c.get(f"{API}/clusters/ethereum/{big['id']}").json()
        assert {m["address"] for m in detail["members"]} >= {F, W1}
        assert all(link["evidence"] for link in detail["links"])
        strong = c.get(f"{API}/clusters/ethereum", params={"level": "strong"}).json()
        assert [cl["size"] for cl in strong["clusters"]] == [2]
        assert A1 in strong["clusters"][0]["members_preview"]
        missing = c.get(f"{API}/clusters/ethereum/c:ethereum:000000000000")
        assert missing.status_code == 404
        assert c.get(f"{API}/clusters/ethereum/not-an-id").status_code == 422
        assert c.get(f"{API}/clusters/notachain").status_code in (404, 422)
    assert required_role("GET", "/clusters/ethereum") == "viewer"
    assert required_role("POST", "/clusters/ethereum/expand") == "admin"

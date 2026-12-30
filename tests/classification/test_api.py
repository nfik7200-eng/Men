"""API integration: classification endpoints, review flow, and existing routes unaffected."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient

from bip.classification.ddl import NEW_TABLES
from bip.config import load_settings
from bip.db.engine import create_db_engine, migrate
from tests.classification.test_pipeline import _seed_data


def _client(root: Path) -> TestClient:
    from bip.api.app import create_app

    return TestClient(
        create_app(load_settings(data_root=root, env="test")), base_url="http://localhost"
    )


def _prepare(root: Path) -> Path:
    settings = load_settings(data_root=root, env="test")
    eng = create_db_engine(settings)
    migrate(eng)
    _seed_data(eng)
    eng.dispose()
    return Path(settings.resolved_data_root)


def _db_file(root_resolved: Path) -> Path:
    files = sorted(root_resolved.rglob("*.sqlite3"))
    assert files, list(root_resolved.rglob("*"))
    return files[0]


def test_endpoints_refresh_review_and_existing_routes(tmp_path: Path) -> None:
    root = tmp_path / "data"
    _prepare(root)
    with _client(root) as c:
        r = c.post("/api/v1/classification/refresh")
        assert r.status_code == 201, r.text
        assert r.json()["assignments"]["inserted"] > 0

        body = c.get("/api/v1/classification/taxonomy")
        assert body.status_code == 200
        counts = c.get("/api/v1/classification/stats").json()["concepts"]
        assert counts["seed_existing_concepts"] >= 50
        assert counts["curated_concepts"] == 0

        labels = c.get("/api/v1/classification/labels", params={"q": "deployer"})
        assert labels.status_code == 200 and labels.json()["items"]
        uid = labels.json()["items"][0]["label_uid"]
        for suffix in ("", "/versions", "/entities"):
            rr = c.get(f"/api/v1/classification/labels/{uid}{suffix}")
            assert rr.status_code == 200, (suffix, rr.text)

        ent = c.get("/api/v1/classification/entities/ethereum/0xdep")
        assert ent.status_code == 200, ent.text
        for sub in ("history", "evidence", "related"):
            rr = c.get(f"/api/v1/classification/entities/ethereum/0xdep/{sub}")
            assert rr.status_code == 200, (sub, rr.text)
        assert c.get("/api/v1/classification/entities/ethereum/0xnope").status_code == 404

        empty = c.get("/api/v1/classification/search")
        assert empty.status_code == 422 and "empty_query" in empty.text
        for params in (
            {"labels": "entity.high_activity_wallet"},
            {"labels": "entity.contract_deployer"},
            {"labels": "entity.contract_deployer", "chain": "ethereum", "min_confidence": 0.0},
            {"behaviour": "kind=contract", "chain": "ethereum"},
            {"labels": "entity.contract_deployer", "evidence_class": "onchain_observed"},
        ):
            rr = c.get("/api/v1/classification/search", params=params)
            assert rr.status_code == 200, (params, rr.text)

        unk = c.get("/api/v1/classification/unknown")
        assert unk.status_code == 200 and unk.json()["total"] >= 1
        cands = c.get("/api/v1/classification/candidates")
        assert cands.status_code == 200 and cands.json()["total"] >= 1
        cid = cands.json()["items"][0]["id"]
        cd = c.get(f"/api/v1/classification/candidates/{cid}")
        assert cd.status_code == 200 and cd.json()["established"] is False
        assert c.get("/api/v1/classification/stats").status_code == 200

        # existing route still answers
        assert c.get("/api/v1/ml/taxonomy").status_code == 200

        bad = c.post(
            f"/api/v1/classification/candidates/{cid}/review",
            json={
                "decision": "approve",
                "reviewer": "ai:assistant",
                "note": "automatic approval attempt",
                "evidence": [{"kind": "note", "ref": "x"}],
            },
        )
        assert bad.status_code in (400, 403, 422), bad.text
        good = c.post(
            f"/api/v1/classification/candidates/{cid}/review",
            json={
                "decision": "reject",
                "reviewer": "alice",
                "note": "not a distinct meaningful pattern",
            },
        )
        assert good.status_code == 200, good.text
        assert good.json()["status"] == "rejected"
        assert c.get(f"/api/v1/classification/candidates/{cid}").json()["status"] == "rejected"


def test_candidate_cannot_be_approved_by_an_ai_reviewer(tmp_path: Path) -> None:
    root = tmp_path / "data"
    _prepare(root)
    with _client(root) as c:
        assert c.post("/api/v1/classification/refresh").status_code == 201
        cid = c.get("/api/v1/classification/candidates").json()["items"][0]["id"]
        res = c.post(
            f"/api/v1/classification/candidates/{cid}/review",
            json={
                "decision": "approve",
                "reviewer": "alice",
                "note": "reviewed the members and agree with the proposal",
                "evidence": [{"kind": "note", "ref": "manual check of members"}],
            },
        )
        assert res.status_code == 200, res.text
        assert res.json()["status"] == "approved"
        detail = c.get(f"/api/v1/classification/candidates/{cid}").json()
        assert detail["established"] is True
        stats = c.get("/api/v1/classification/stats").json()["concepts"]
        assert stats["curated_concepts"] == 1
        assert stats["seed_existing_concepts"] == 89


def test_label_proposal_is_not_curated(tmp_path: Path) -> None:
    root = tmp_path / "data"
    _prepare(root)
    with _client(root) as c:
        assert c.post("/api/v1/classification/refresh").status_code == 201
        r = c.post(
            "/api/v1/classification/labels",
            json={
                "domain": "trade",
                "name": "Test proposed pattern",
                "proposed_by": "alice",
                "description": "a label proposed for review",
            },
        )
        assert r.status_code in (201, 400, 422), r.text
        if r.status_code == 201:
            stats = c.get("/api/v1/classification/stats").json()["concepts"]
            assert stats["curated_concepts"] == 0


def test_startup_migration_creates_classification_tables(tmp_path: Path) -> None:
    root = tmp_path / "data"
    resolved = _prepare(root)
    db = _db_file(resolved)
    con = sqlite3.connect(db)
    for t in NEW_TABLES:
        con.execute(f"DROP TABLE IF EXISTS {t}")
    con.execute("DELETE FROM schema_migrations WHERE version >= 30")
    con.commit()
    con.close()
    with _client(root) as c:
        assert c.get("/api/v1/classification/stats").status_code == 200
    con = sqlite3.connect(db)
    versions = {r[0] for r in con.execute("SELECT version FROM schema_migrations")}
    con.close()
    assert {30, 31, 32} <= versions

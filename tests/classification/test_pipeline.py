"""End-to-end pipeline on a small synthetic database: evidence, separation, temporality,
unknown discovery and human-only promotion."""

from __future__ import annotations

import json

import pytest
from sqlalchemy import text

from bip.classification import queries
from bip.classification.discovery import review_candidate
from bip.classification.labels import ReviewError
from bip.classification.pipeline import refresh
from tests.classification.conftest import NOW, add_entity, add_fact, add_wallet_label


def _seed_data(engine) -> dict[str, int]:  # type: ignore[no-untyped-def]
    ids: dict[str, int] = {}
    with engine.begin() as conn:
        ids["dep"] = add_entity(conn, "ethereum", "0xdep", "wallet")
        add_fact(
            conn,
            ids["dep"],
            "role:deployer",
            json.dumps({"contracts_deployed": 4, "signature": "4"}),
        )
        add_fact(
            conn,
            ids["dep"],
            "activity",
            json.dumps(
                {
                    "stored_transfers_out": 30,
                    "stored_transfers_in": 20,
                    "counterparties": 9,
                    "level": 5,
                    "signature": "5|4|3|5",
                }
            ),
        )
        add_wallet_label(conn, "ethereum", "0xdep", "externally_owned_account", True)
        add_wallet_label(conn, "ethereum", "0xdep", "smart_contract", False)
        # provider statement: external claim
        add_wallet_label(
            conn,
            "ethereum",
            "0xdep",
            "exchange_hot_wallet",
            True,
            "inferred",
            "non_rpc:ethplorer",
            "behavioural_role",
        )
        ids["w2"] = add_entity(conn, "ethereum", "0xw2", "wallet")
        add_fact(
            conn,
            ids["w2"],
            "activity",
            json.dumps(
                {
                    "stored_transfers_out": 1,
                    "stored_transfers_in": 0,
                    "counterparties": 1,
                    "level": 1,
                }
            ),
        )
        # contracts that interact with several entities but match no behavioural concept
        for i in range(6):
            cid = add_entity(conn, "ethereum", f"0xc{i}", "contract")
            add_fact(conn, cid, "kind", json.dumps({"signature": "contract"}))
            for j in range(3):
                conn.execute(
                    text(
                        "INSERT INTO entity_relationships(chain, kind, source_kind, source_ref,"
                        " target_kind, target_ref, basis, confidence, weight, status, first_seen_at,"
                        " last_seen_at) VALUES ('ethereum', 'interacted_with', 'contract', :s, 'wallet',"
                        " :t, 'observed', 0.8, 1, 'active', :n, :n)"
                    ),
                    {"s": f"0xc{i}", "t": f"0xpeer{i}_{j}", "n": NOW},
                )
            ids[f"tok{i}"] = cid
        # a token with no activity at all: identified, behaviour not observed
        ids["quiet"] = add_entity(conn, "ethereum", "0xquiet", "token")
        add_fact(conn, ids["quiet"], "kind", json.dumps({"signature": "token"}))
    return ids


def _count(engine, sql: str) -> int:  # type: ignore[no-untyped-def]
    with engine.connect() as conn:
        return int(conn.execute(text(sql)).scalar() or 0)


def _labels(dep: dict) -> list[dict]:  # type: ignore[type-arg]
    return [lb for dims in dep["dimensions"].values() for lb in dims]


def test_refresh_produces_assignments_with_provenance_and_separation(engine) -> None:  # type: ignore[no-untyped-def]
    _seed_data(engine)
    stats = refresh(engine)
    assert stats["seed"]["concepts_total"] > 50
    assert stats["assignments"]["inserted"] > 0
    with engine.connect() as conn:
        dep = queries.entity_labels(conn, "ethereum", "0xdep")
        assert dep is not None
        labels = _labels(dep)
        keys = {lb["canonical_key"] for lb in labels}
        assert "entity.contract_deployer" in keys
        assert "entity.repeat_contract_deployer" in keys
        assert "entity.high_activity_wallet" in keys
        hot = [lb for lb in labels if lb["canonical_key"] == "venue.exchange_hot_wallet"]
        assert hot, keys
        # the provider statement is an external claim, listed separately and never established
        assert hot[0]["external_claims"] and not hot[0]["verified_or_derived_evidence"]
        assert hot[0]["combined_view"]["assertion"] == "claimed_only"
        assert hot[0]["combined_view"]["established"] is False
        eoa = [lb for lb in labels if lb["canonical_key"] == "entity.externally_owned_account"]
        assert eoa[0]["combined_view"]["assertion"] == "confirmed"
        ev = queries.entity_evidence(conn, "ethereum", "0xdep")
        assert ev is not None and all(i["provenance"] for i in ev["items"])


def test_negative_labels_are_kept_as_confirmed_negatives(engine) -> None:  # type: ignore[no-untyped-def]
    _seed_data(engine)
    refresh(engine)
    n = _count(
        engine,
        "SELECT COUNT(*) FROM classification_assignments WHERE polarity=0"
        " AND evidence_class='onchain_observed'",
    )
    assert n >= 1


def test_repeated_refresh_is_idempotent_and_bounded(engine) -> None:  # type: ignore[no-untyped-def]
    _seed_data(engine)
    refresh(engine)
    a1 = _count(engine, "SELECT COUNT(*) FROM classification_assignments")
    e1 = _count(engine, "SELECT COUNT(*) FROM classification_evidence")
    s1 = _count(engine, "SELECT COUNT(*) FROM classification_assignment_sources")
    second = refresh(engine)
    assert second["assignments"]["inserted"] == 0
    assert second["assignments"]["superseded"] == 0
    assert second["seed"]["concepts_created"] == 0
    assert _count(engine, "SELECT COUNT(*) FROM classification_assignments") == a1
    assert _count(engine, "SELECT COUNT(*) FROM classification_evidence") == e1
    assert _count(engine, "SELECT COUNT(*) FROM classification_assignment_sources") == s1
    assert _count(engine, "SELECT MAX(observation_count) FROM classification_assignments") == 2


def test_removed_evidence_expires_assignment_and_keeps_history(engine) -> None:  # type: ignore[no-untyped-def]
    ids = _seed_data(engine)
    refresh(engine)
    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE entity_facts SET status='superseded' WHERE entity_id=:e"
                " AND fact_key='role:deployer'"
            ),
            {"e": ids["dep"]},
        )
    refresh(engine)
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT a.status FROM classification_assignments a"
                " JOIN taxonomy_labels l ON l.id=a.label_id"
                " WHERE l.canonical_key='entity.contract_deployer' AND a.subject_id=:e"
            ),
            {"e": ids["dep"]},
        ).all()
        hist = queries.entity_history(
            conn, "ethereum", "0xdep", label="entity.contract_deployer", limit=10
        )
    assert rows and all(r[0] == "expired" for r in rows)
    assert hist is not None and hist["items"] and hist["items"][0]["status"] == "expired"


def test_unknown_discovery_proposes_candidates_that_are_not_established(engine) -> None:  # type: ignore[no-untyped-def]
    _seed_data(engine)
    stats = refresh(engine)
    assert stats["unknown_observations"] >= 6
    with engine.connect() as conn:
        obs = conn.execute(
            text(
                "SELECT o.reason, e.ref FROM discovery_unknown_observations o JOIN entities e"
                " ON e.id=o.subject_id WHERE o.status='open'"
            )
        ).all()
        refs = {r[1] for r in obs}
        assert {f"0xc{i}" for i in range(6)} <= refs
        assert "0xquiet" not in refs  # identified token without observed behaviour is not unknown
        cands = queries.candidates(conn, status=None, limit=50, offset=0)
        assert cands["total"] >= 1
        for c in cands["items"]:
            assert c["status"] == "proposed"
            assert c["established"] is False
            assert c["generator"] == "deterministic"
            assert c["evidence"]["established"] is False
        assert (
            conn.execute(
                text("SELECT COUNT(*) FROM taxonomy_labels WHERE origin='discovered'")
            ).scalar()
            == 0
        )


def _first_candidate(engine) -> int:  # type: ignore[no-untyped-def]
    with engine.connect() as conn:
        return int(conn.execute(text("SELECT MIN(id) FROM discovery_label_candidates")).scalar())


def test_candidate_promotion_requires_a_human_note_and_evidence(engine) -> None:  # type: ignore[no-untyped-def]
    _seed_data(engine)
    refresh(engine)
    cid = _first_candidate(engine)
    ev = [{"kind": "note", "ref": "checked members manually"}]
    note = "looks like a real pattern"
    with engine.begin() as conn:
        for reviewer in ("ai:assistant", "bip:unknown_discovery"):
            with pytest.raises(ReviewError):
                review_candidate(
                    conn, cid, decision="approve", reviewer=reviewer, note=note, evidence=ev
                )
        with pytest.raises(ReviewError):
            review_candidate(
                conn, cid, decision="approve", reviewer="alice", note="short", evidence=ev
            )
        with pytest.raises(ReviewError):
            review_candidate(
                conn, cid, decision="approve", reviewer="alice", note=note, evidence=[]
            )
    with engine.begin() as conn:
        res = review_candidate(
            conn,
            cid,
            decision="approve",
            reviewer="alice",
            note="reviewed the member tokens and agree",
            evidence=ev,
        )
    assert res["status"] == "approved" and res["promoted_label_id"]
    with engine.connect() as conn:
        lab = conn.execute(
            text("SELECT origin, curation_status, lifecycle FROM taxonomy_labels WHERE id=:i"),
            {"i": res["promoted_label_id"]},
        ).one()
        view = queries.candidate(conn, cid)
    assert tuple(lab) == ("discovered", "curated", "active")
    assert view is not None and view["established"] is True and view["reviews"]
    refresh(engine)
    with engine.connect() as conn:
        status = conn.execute(
            text("SELECT status FROM discovery_label_candidates WHERE id=:i"), {"i": cid}
        ).scalar()
    assert status == "approved"


def test_rejected_candidate_is_kept_and_not_reproposed(engine) -> None:  # type: ignore[no-untyped-def]
    _seed_data(engine)
    refresh(engine)
    cid = _first_candidate(engine)
    with engine.begin() as conn:
        review_candidate(
            conn, cid, decision="reject", reviewer="alice", note="not a meaningful distinct pattern"
        )
    refresh(engine)
    with engine.connect() as conn:
        status = conn.execute(
            text("SELECT status FROM discovery_label_candidates WHERE id=:i"), {"i": cid}
        ).scalar()
        n = conn.execute(
            text(
                "SELECT COUNT(*) FROM discovery_label_candidates WHERE cluster_id="
                "(SELECT cluster_id FROM discovery_label_candidates WHERE id=:i)"
            ),
            {"i": cid},
        ).scalar()
    assert status == "rejected" and n == 1


def test_novelty_fallback_without_isolation_forest(engine) -> None:  # type: ignore[no-untyped-def]
    _seed_data(engine)
    stats = refresh(engine, use_isolation_forest=False)
    assert "isolation_forest" not in stats["novelty_model"]


def test_refresh_does_not_modify_existing_tables(engine) -> None:  # type: ignore[no-untyped-def]
    _seed_data(engine)
    tables = ["entities", "entity_facts", "wallet_labels", "signals", "wallet_classifications"]
    before = {t: _count(engine, f"SELECT COUNT(*) FROM {t}") for t in tables}  # noqa: S608 - fixed table list
    refresh(engine)
    after = {t: _count(engine, f"SELECT COUNT(*) FROM {t}") for t in tables}  # noqa: S608 - fixed table list
    assert before == after
    assert NOW

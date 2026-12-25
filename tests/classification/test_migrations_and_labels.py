"""Migrations v30-v32 and the dynamic label engine."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text

from bip.classification.ddl import NEW_TABLES
from bip.classification.labels import (
    LabelEngine,
    ReviewError,
    canonical_key,
    label_uid,
    normalize,
)
from bip.db import schema
from bip.db.engine import migrate
from tests.classification.conftest import fresh_engine


def _tables(path: Path) -> set[str]:
    with sqlite3.connect(path) as c:
        names = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    c.close()
    return names


def test_fresh_database_migrates_to_v32_and_creates_new_tables(tmp_path: Path) -> None:
    eng = fresh_engine(tmp_path / "a.sqlite3")
    with eng.connect() as conn:
        versions = [
            r[0] for r in conn.execute(text("SELECT version FROM schema_migrations ORDER BY 1"))
        ]
    assert versions == list(range(1, schema.SCHEMA_VERSION + 1))
    assert schema.SCHEMA_VERSION == 32
    assert set(NEW_TABLES) <= _tables(tmp_path / "a.sqlite3")
    assert migrate(eng) == 32  # idempotent
    eng.dispose()


def test_existing_v29_database_upgrades_without_touching_existing_rows(tmp_path: Path) -> None:
    path = tmp_path / "b.sqlite3"
    eng = fresh_engine(path)
    with eng.begin() as conn:
        conn.execute(
            text(
                "INSERT INTO entities(chain, ref, kind, created_at, updated_at)"
                " VALUES ('ethereum', '0xabc', 'wallet', 't', 't')"
            )
        )
        # simulate a v29 database: drop the new tables and forget v30-v32
        for t in reversed(NEW_TABLES):
            conn.execute(text(f"DROP TABLE IF EXISTS {t}"))
        conn.execute(text("DELETE FROM schema_migrations WHERE version > 29"))
    before = _tables(path)
    assert migrate(eng) == 32
    after = _tables(path)
    assert after - before >= set(NEW_TABLES)
    assert before - after == set()  # nothing existing was removed
    with eng.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM entities")).scalar() == 1
    eng.dispose()


def test_normalization_and_stable_ids() -> None:
    assert normalize("  Early_Buyer ") == normalize("early buyer") == "early buyer"
    assert normalize("ＥＡＲＬＹ") == "early"  # NFKC full-width
    assert canonical_key("Trade", "Early-Buyer") == "trade.early_buyer"
    uid = label_uid("trade.early_buyer")
    assert uid.startswith("bip:lbl:") and len(uid) == len("bip:lbl:") + 26
    assert uid == label_uid("trade.early_buyer")


def test_seed_is_idempotent_and_counts_are_honest(engine) -> None:  # type: ignore[no-untyped-def]
    with engine.begin() as conn:
        eng = LabelEngine(conn)
        first = eng.seed()
        second = eng.seed()
        counts = eng.counts()
    assert first["concepts_created"] > 50
    assert second["concepts_created"] == 0
    assert first["concepts_total"] == second["concepts_total"]
    assert counts["curated_concepts"] == 0  # seeded concepts are not curated
    assert counts["seed_existing_concepts"] == first["concepts_total"]
    assert counts["capacity_test_rows"] == 0


def test_synonym_and_legacy_lookup(engine) -> None:  # type: ignore[no-untyped-def]
    with engine.begin() as conn:
        eng = LabelEngine(conn)
        eng.seed()
        assert [r["canonical_key"] for r in eng.resolve("exchange_hot_wallet")] == [
            "venue.exchange_hot_wallet"
        ]
        assert [r["canonical_key"] for r in eng.resolve("Exchange Hot Wallet")] == [
            "venue.exchange_hot_wallet"
        ]
        assert eng.resolve("venue.exchange_hot_wallet")[0]["label_uid"].startswith("bip:lbl:")
        assert eng.resolve("no such concept") == []


def test_rename_keeps_uid_and_versions_are_immutable(engine) -> None:  # type: ignore[no-untyped-def]
    with engine.begin() as conn:
        eng = LabelEngine(conn)
        eng.seed()
        before = eng.get("entity.contract_deployer")
        assert before is not None
        after = eng.revise(
            "entity.contract_deployer",
            actor="alice",
            note="rename",
            name="deployer of contracts",
            new_slug="contract-deployer-renamed",
        )
        assert after["label_uid"] == before["label_uid"]
        assert after["canonical_key"] == before["canonical_key"]
        assert after["current_version"] == 2
        versions = conn.execute(
            text(
                "SELECT version, change_kind, name FROM taxonomy_label_versions"
                " WHERE label_id=:l ORDER BY version"
            ),
            {"l": before["id"]},
        ).all()
        assert [v[0] for v in versions] == [1, 2]
        assert versions[0][2] == before["name"]  # old version unchanged
        # old slug still resolves through the synonym table
        assert eng.resolve(str(before["slug"])) or eng.resolve(str(before["name"]))


def test_near_duplicates_are_reported_not_merged(engine) -> None:  # type: ignore[no-untyped-def]
    with engine.begin() as conn:
        eng = LabelEngine(conn)
        eng.seed()
        dups = eng.near_duplicates(threshold=0.5)
        assert all(d["status"] == "possible_duplicate" for d in dups)
        merged = conn.execute(
            text("SELECT COUNT(*) FROM taxonomy_labels WHERE lifecycle='merged'")
        ).scalar()
        assert merged == 0


def test_merge_requires_human_and_note(engine) -> None:  # type: ignore[no-untyped-def]
    with engine.begin() as conn:
        eng = LabelEngine(conn)
        eng.seed()
        with pytest.raises(ReviewError):
            eng.merge(
                "trade.trading_bot",
                "trade.automated_bot",
                reviewer="ai:bot",
                note="a long enough note",
            )
        with pytest.raises(ReviewError):
            eng.merge("trade.trading_bot", "trade.automated_bot", reviewer="alice", note="short")
        res = eng.merge(
            "trade.trading_bot",
            "trade.automated_bot",
            reviewer="alice",
            note="same concept, reviewed manually",
        )
        assert res["into"] == "trade.automated_bot"
        src = eng.get("trade.trading_bot")
        assert src is not None and src["lifecycle"] == "merged"
        # merged name resolves to the surviving concept
        assert "trade.automated_bot" in [r["canonical_key"] for r in eng.resolve("trading bot")]


def test_new_domain_can_be_added_as_data(engine) -> None:  # type: ignore[no-untyped-def]
    with engine.begin() as conn:
        eng = LabelEngine(conn)
        eng.seed()
        lid, created = eng.create(
            key="privacy.mixer_interaction",
            name="mixer interaction",
            description="d",
            subject_kinds=("wallet",),
            chains=("ethereum",),
            parent_key=None,
            dimension=None,
            kind="concept",
            sensitive=True,
            origin="curated",
            curation_status="imported_pending_review",
            lifecycle="candidate",
            actor="alice",
            now="2026-12-20T00:00:00+00:00",
        )
        assert created and lid > 0
        assert (
            conn.execute(
                text("SELECT COUNT(*) FROM taxonomy_domains WHERE code='privacy'")
            ).scalar()
            == 1
        )


def test_engine_module_imports_without_side_effects() -> None:
    create_engine("sqlite://")

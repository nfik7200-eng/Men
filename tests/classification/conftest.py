"""Helpers for classification tests: a fresh migrated database and small synthetic fixtures."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, create_engine, text

from bip.db.engine import migrate

NOW = "2026-12-20T00:00:00.000000+00:00"


def fresh_engine(path: Path) -> Engine:
    eng = create_engine(f"sqlite+pysqlite:///{path}")
    migrate(eng)
    return eng


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    eng = fresh_engine(tmp_path / "bip.sqlite3")
    yield eng
    eng.dispose()


def add_entity(conn: Any, chain: str, ref: str, kind: str) -> int:
    conn.execute(
        text(
            "INSERT INTO entities(chain, ref, kind, created_at, updated_at)"
            " VALUES (:c, :r, :k, :t, :t)"
        ),
        {"c": chain, "r": ref, "k": kind, "t": NOW},
    )
    return int(
        conn.execute(
            text("SELECT id FROM entities WHERE chain=:c AND ref=:r"), {"c": chain, "r": ref}
        ).scalar()
    )


def add_fact(
    conn: Any,
    entity_id: int,
    key: str,
    value_json: str,
    evidence_class: str = "observed",
    status: str = "current",
    source: str = "memory",
) -> None:
    conn.execute(
        text(
            "INSERT INTO entity_facts(entity_id, fact_key, value_json, evidence_class, change, source,"
            " observed_at, recorded_at, confirmed_at, confirmations, status)"
            " VALUES (:e, :k, :v, :ec, 'new', :s, :t, :t, :t, 1, :st)"
        ),
        {
            "e": entity_id,
            "k": key,
            "v": value_json,
            "ec": evidence_class,
            "s": source,
            "t": NOW,
            "st": status,
        },
    )


def add_wallet_label(
    conn: Any,
    chain: str,
    address: str,
    label: str,
    value: bool = True,
    status: str = "verified",
    source: str = "chain_state:eth_getCode",
    dimension: str = "account_type",
    observed_at: str = NOW,
) -> None:
    conn.execute(
        text(
            "INSERT INTO wallet_labels(chain, address, dimension, label, value, status, source,"
            " observed_at, data_kind, created_at) VALUES (:c, :a, :d, :l, :v, :s, :src, :o, 'real', :t)"
        ),
        {
            "c": chain,
            "a": address,
            "d": dimension,
            "l": label,
            "v": value,
            "s": status,
            "src": source,
            "o": observed_at,
            "t": NOW,
        },
    )

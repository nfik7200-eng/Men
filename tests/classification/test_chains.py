"""Chain-aware classification: registry-driven chains, EVM case handling, external claims."""

from __future__ import annotations

import json

from sqlalchemy import text

from bip.classification import queries
from bip.classification.chains import expand_chains, is_evm, known_chains, normalize_ref
from bip.classification.pipeline import refresh
from bip.contracts.blockchain import KNOWN_CHAINS, ChainFamily
from tests.classification.conftest import NOW, add_entity
from tests.classification.test_api import _client, _prepare

POOL_BASE = "0xAAAAaaaaAAAAaaaaAAAAaaaaAAAAaaaaAAAAaaaa"
POOL_ARB = "0xbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"


def test_chain_helpers_follow_the_registry() -> None:
    assert set(known_chains()) == set(KNOWN_CHAINS)
    evm = {c for c, s in KNOWN_CHAINS.items() if s.family is ChainFamily.EVM}
    assert set(expand_chains(("ethereum",))) == evm
    assert set(expand_chains(("ethereum", "solana"))) == set(KNOWN_CHAINS)
    assert expand_chains(("solana",)) == ("solana",)
    assert expand_chains(("base",)) == ("base",)
    assert all(is_evm(c) for c in evm)
    assert not is_evm("solana")
    assert normalize_ref("base", POOL_BASE) == POOL_BASE.lower()
    assert normalize_ref("solana", "AbC") == "AbC"


def _external_rows(engine) -> None:  # type: ignore[no-untyped-def]
    with engine.begin() as conn:
        add_entity(conn, "ethereum", "0xdep", "wallet")
        for i, (chain, pool) in enumerate((("base", POOL_BASE), ("arbitrum", POOL_ARB))):
            conn.execute(
                text(
                    "INSERT INTO external_intel_snapshots(provider, kind, chain, subject,"
                    " features_json, payload_json, content_sha256, fetched_at) VALUES"
                    " ('geckoterminal', 'pool_flow', :c, :s, :f, '{}', :h, :t)"
                ),
                {
                    "c": chain,
                    "s": pool,
                    "f": json.dumps({"liquidity_usd": 10.0}),
                    "h": f"h{i}",
                    "t": NOW,
                },
            )
        conn.execute(
            text(
                "INSERT INTO external_intel_snapshots(provider, kind, chain, subject, features_json,"
                " payload_json, content_sha256, fetched_at) VALUES ('geckoterminal',"
                " 'trending_pools', 'base', 'trending_base', '{}', :p, 'ht', :t)"
            ),
            {
                "p": json.dumps(
                    [{"address": POOL_BASE.upper().replace("0X", "0x"), "name": "A / B"}]
                ),
                "t": NOW,
            },
        )
        for chain, pool, val in (("base", POOL_BASE.lower(), 1), ("arbitrum", POOL_ARB, 0)):
            conn.execute(
                text(
                    "INSERT INTO ml_training_samples(entity_key, chain, address, entity_kind, as_of,"
                    " label_name, label_value, label_source, features_json, data_sources_json,"
                    " created_at) VALUES (:k, :c, :a, 'pool', :t, 'money_flow_breakout', :v,"
                    " 'non_rpc:geckoterminal', '{}', '[]', :t)"
                ),
                {"k": f"{chain}:{pool}", "c": chain, "a": pool, "v": val, "t": NOW},
            )


def test_seeded_concepts_cover_registered_chains(engine) -> None:  # type: ignore[no-untyped-def]
    refresh(engine)
    with engine.connect() as conn:
        rows = dict(conn.execute(text("SELECT canonical_key, chains FROM taxonomy_labels")).all())
    evm = sorted(c for c, s in KNOWN_CHAINS.items() if s.family is ChainFamily.EVM)
    assert json.loads(rows["code.smart_contract"]) == evm
    assert json.loads(rows["code.solana_program"]) == ["solana"]
    assert json.loads(rows["venue.provider_reported_pool_activity"]) == sorted(KNOWN_CHAINS)
    assert "bnb" in json.loads(rows["entity.externally_owned_account"])
    second = refresh(engine)
    assert second["seed"]["chains_updated"] == 0


def test_extra_evm_chains_get_external_claims_only(engine) -> None:  # type: ignore[no-untyped-def]
    _external_rows(engine)
    refresh(engine)
    with engine.connect() as conn:
        rows = conn.execute(
            text(
                "SELECT a.chain, s.ref, l.canonical_key, a.evidence_class FROM"
                " classification_assignments a JOIN taxonomy_labels l ON l.id=a.label_id"
                " JOIN classification_subjects s ON s.id=a.subject_id"
                " AND a.subject_table='classification_subjects' WHERE a.chain IN ('base','arbitrum')"
            )
        ).all()
        cov = queries.chain_coverage(conn)["chains"]
        base = queries.entity_labels(conn, "base", POOL_BASE)  # mixed case resolves
    got = {(r[0], r[1], r[2], r[3]) for r in rows}
    assert (
        "base",
        POOL_BASE.lower(),
        "venue.provider_reported_pool_activity",
        "external_claim",
    ) in got
    assert (
        "base",
        POOL_BASE.lower(),
        "venue.provider_reported_trending_pool",
        "external_claim",
    ) in got
    assert (
        "base",
        POOL_BASE.lower(),
        "trade.provider_labelled_money_flow_breakout",
        "external_claim",
    ) in got
    assert not any(
        r[2] == "trade.provider_labelled_money_flow_breakout" for r in rows if r[0] == "arbitrum"
    )  # negative training label is not evidence
    assert {r[3] for r in rows} == {"external_claim"}
    assert cov["base"]["coverage"] == "external_claims_only"
    assert cov["arbitrum"]["coverage"] == "external_claims_only"
    assert cov["bnb"]["coverage"] == "none"
    assert base is not None
    labels = [lb for dims in base["dimensions"].values() for lb in dims]
    assert labels and all(lb["combined_view"]["established"] is False for lb in labels)
    assert all(lb["combined_view"]["assertion"] == "claimed_only" for lb in labels)


def test_api_accepts_every_known_chain_and_rejects_unknown(tmp_path) -> None:  # type: ignore[no-untyped-def]
    root = tmp_path / "data"
    _prepare(root)
    with _client(root) as c:
        assert c.post("/api/v1/classification/refresh").status_code == 201
        for chain in known_chains():
            for path in ("/labels", "/unknown", "/candidates"):
                r = c.get(f"/api/v1/classification{path}", params={"chain": chain})
                assert r.status_code == 200, (chain, path, r.text)
            r = c.get(
                "/api/v1/classification/search",
                params={"behaviour": "kind=", "chain": chain},
            )
            assert r.status_code == 200, (chain, r.text)
        for path in ("/labels", "/unknown", "/candidates"):
            r = c.get(f"/api/v1/classification{path}", params={"chain": "polygon"})
            assert r.status_code == 422 and "unknown_chain" in r.text
        assert c.get("/api/v1/classification/entities/polygon/0x1").status_code == 422
        stats = c.get("/api/v1/classification/stats").json()
        assert set(stats["by_chain"]["chains"]) >= set(known_chains())
        base_labels = c.get("/api/v1/classification/labels", params={"chain": "base", "limit": 500})
        keys = {i["canonical_key"] for i in base_labels.json()["items"]}
        assert "code.smart_contract" in keys and "code.solana_program" not in keys

"""Evidence extraction: turn BIP's existing stored outputs into concept evidence items.

Nothing here re-implements a detector or classifier. Each extractor reads what BIP already
stored (wallet labels, reviewed entity labels, stored rule/model classifications, the
known-noise registry, intelligence-memory facts, discovery signals, entity relationships,
source-tracer snapshots and external provider snapshots) and maps it to a concept with an
explicit evidence class and provenance pointer.

Evidence classes (kept separate, never merged into one "fact"):

* ``onchain_observed``  direct chain state / stored chain records (chain_state labels, memory facts)
* ``bip_derived``       BIP deterministic rules and heuristics (bip-rules, source tracer, registry)
* ``statistical``       detector signals and statistical memory facts
* ``ml_prediction``     model outputs (never established fact)
* ``external_claim``    third-party providers and web sources (always a claim)
* ``human_reviewed``    approved by a human reviewer
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection

from bip.classification.chains import is_known, normalize_ref
from bip.discovery.worthy_wallets import is_known_noise_address
from bip.ml import taxonomy as ml_taxonomy

J = dict[str, Any]

EVIDENCE_CLASSES = (
    "onchain_observed",
    "bip_derived",
    "statistical",
    "ml_prediction",
    "external_claim",
    "human_reviewed",
)

TOKEN_2022_PROGRAM = "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb"  # noqa: S105 - public program id


@dataclass
class Evidence:
    chain: str
    ref: str
    subject_kind: str
    concept: str
    evidence_class: str
    source_kind: str
    source_name: str
    source_table: str
    source_row_id: int
    observed_at: str | None
    polarity: int = 1
    strength: float | None = (
        None  # source-provided score (model prob, detector conf, heuristic conf)
    )
    calibrated: bool = False
    rule_based: bool = False
    model_ref: str | None = None
    partial_coverage: bool = False
    valid_to: str | None = None  # set when the source record is expired/invalidated
    params: tuple[tuple[str, str, str, str], ...] = ()  # (name, ref_chain, ref_kind, value)
    evidence: list[tuple[str, str, str | None]] = field(default_factory=list)  # (kind, ref, detail)
    external_ref: str | None = None
    detail: J = field(default_factory=dict)


def _j(v: Any) -> J:
    if not v:
        return {}
    try:
        d = json.loads(v)
    except (TypeError, ValueError):
        return {}
    return d if isinstance(d, dict) else {"_list": d}


class EntityIndex:
    """(chain, ref) -> (entity id, kind) and id -> (chain, ref, kind)."""

    def __init__(self, conn: Connection) -> None:
        self.by_ref: dict[tuple[str, str], tuple[int, str]] = {}
        self.by_id: dict[int, tuple[str, str, str]] = {}
        for r in conn.execute(text("SELECT id, chain, ref, kind FROM entities")):
            ref = normalize_ref(r[1], r[2])
            self.by_ref[(r[1], ref)] = (int(r[0]), r[3])
            self.by_id[int(r[0])] = (r[1], ref, r[3])

    def kind(self, chain: str, ref: str, default: str = "wallet") -> str:
        hit = self.by_ref.get((chain, normalize_ref(chain, ref)))
        return hit[1] if hit else default


def _ml_key(label: str) -> str | None:
    lab = ml_taxonomy.BY_ID.get(label)
    if lab is None:
        return None
    from bip.classification.labels import _ML_DOMAIN

    return f"{_ML_DOMAIN.get(label, 'entity')}.{label}"


def _has(conn: Connection, table: str) -> bool:
    return (
        conn.execute(
            text("SELECT 1 FROM sqlite_master WHERE type='table' AND name=:n"), {"n": table}
        ).first()
        is not None
    )


# --------------------------------------------------------------------------- wallet labels
_ONCHAIN_SOURCES = ("chain_state:",)


def from_wallet_labels(conn: Connection, idx: EntityIndex) -> list[Evidence]:
    out: list[Evidence] = []
    if not _has(conn, "wallet_labels"):
        return out
    rows = conn.execute(
        text(
            "SELECT id, chain, address, dimension, label, value, status, source, source_ref,"
            " observed_at, data_kind FROM wallet_labels WHERE data_kind='real'"
        )
    ).mappings()
    for r in rows:
        key = _ml_key(r["label"])
        if key is None or r["status"] == "unknown":
            continue
        src = str(r["source"])
        onchain = src.startswith(_ONCHAIN_SOURCES)
        status = r["status"]
        if status == "analyst_reviewed":
            ecls, skind = "human_reviewed", "analyst"
        elif onchain and status == "verified":
            ecls, skind = "onchain_observed", "onchain"
        elif src.startswith("non_rpc:"):
            # third-party provider statements (ethplorer, sourcify) are external claims
            ecls, skind = "external_claim", "provider_intel"
        elif src.startswith("bip:"):
            ecls, skind = "bip_derived", "bip_heuristic"
        else:
            ecls, skind = (
                ("onchain_observed", "onchain") if onchain else ("bip_derived", "wallet_labels")
            )
        strength = None
        if ecls == "bip_derived":
            strength = {"inferred": 0.6, "weak": 0.4, "corroborated": 0.7}.get(status, 0.6)
        default_kind = "wallet"
        out.append(
            Evidence(
                chain=r["chain"],
                ref=r["address"],
                subject_kind=idx.kind(r["chain"], r["address"], default_kind),
                concept=key,
                evidence_class=ecls,
                source_kind=skind,
                source_name=src,
                source_table="wallet_labels",
                source_row_id=int(r["id"]),
                observed_at=r["observed_at"],
                polarity=1 if r["value"] else 0,
                strength=strength,
                evidence=[
                    ("wallet_label", str(r["id"]), f"{r['label']}={bool(r['value'])} ({status})")
                ],
                external_ref=r["source_ref"],
                detail={"label_status": status, "dimension": r["dimension"]},
            )
        )
    return out


# --------------------------------------------------------------------------- reviewed entity labels
def from_entity_labels(conn: Connection, idx: EntityIndex) -> list[Evidence]:
    out: list[Evidence] = []
    if not _has(conn, "entity_labels"):
        return out
    cats = {
        "exchange": "venue.attributed_exchange",
        "protocol": "defi.attributed_protocol",
        "bridge": "xchain.attributed_bridge",
        "market_maker": "trade.market_maker",
        "treasury": "entity.attributed_treasury",
        "team": "entity.attributed_team",
        "other": "entity.attributed_other",
    }
    for r in conn.execute(
        text(
            "SELECT id, chain, ref, entity_kind, category, name, status, source, evidence_json,"
            " reviewed_by, reviewed_at, created_at FROM entity_labels"
        )
    ).mappings():
        key = cats.get(r["category"])
        if key is None:
            continue
        approved = r["status"] == "approved"
        ev = []
        for e in json.loads(r["evidence_json"] or "[]")[:10]:
            if isinstance(e, dict) and e.get("ref"):
                kind = e.get("kind") if e.get("kind") in ("url", "transaction", "signal") else "url"
                ev.append((kind if kind != "signal" else "signal", str(e["ref"]), None))
        out.append(
            Evidence(
                chain=r["chain"],
                ref=r["ref"],
                subject_kind=r["entity_kind"],
                concept=key,
                evidence_class="human_reviewed"
                if approved
                else ("external_claim" if r["source"] == "ai" else "bip_derived"),
                source_kind="analyst" if r["source"] == "analyst" else "entity_labels",
                source_name=f"entity_labels:{r['source']}",
                source_table="entity_labels",
                source_row_id=int(r["id"]),
                observed_at=r["reviewed_at"] or r["created_at"],
                strength=0.95 if approved else 0.3,
                evidence=ev,
                valid_to=None,
                detail={
                    "status": r["status"],
                    "name": r["name"],
                    "reviewed_by": r["reviewed_by"],
                    "proposed": not approved,
                },
            )
        )
        if r["status"] == "rejected":
            out[-1].polarity = 0
            out[-1].evidence_class = "human_reviewed"
    return out


# --------------------------------------------------------------------------- stored classifications
_EV_KIND = {
    "transaction": "transaction",
    "transfer": "transfer",
    "balance_change": "transaction",
    "feature": "feature",
    "feature_vector": "feature_snapshot",
}


def from_wallet_classifications(conn: Connection, idx: EntityIndex) -> list[Evidence]:
    """Latest stored classification per wallet: bip-rules results and model predictions."""
    out: list[Evidence] = []
    if not _has(conn, "wallet_classifications"):
        return out
    rows = conn.execute(
        text(
            "SELECT wc.id, wc.chain, wc.address, wc.classified_at, wc.as_of, wc.payload_json"
            " FROM wallet_classifications wc JOIN (SELECT chain, address, MAX(id) mid"
            " FROM wallet_classifications GROUP BY chain, address) m ON m.mid = wc.id"
        )
    ).mappings()
    for r in rows:
        p = _j(r["payload_json"])
        chain, addr = r["chain"], r["address"]
        kind = idx.kind(chain, addr)
        cov = p.get("coverage") or {}
        partial = cov.get("data_completeness") not in (None, "complete")
        items = [p.get("account_type")] + list(p.get("behavioural_roles") or [])
        for it in items:
            if not isinstance(it, dict):
                continue
            key = _ml_key(str(it.get("label")))
            if key is None or it.get("label") == "unknown_account_type":
                continue
            src = str(it.get("source") or "")
            ev = [
                (_EV_KIND.get(str(e.get("type")), "transaction"), str(e.get("ref")), e.get("note"))
                for e in (it.get("evidence") or [])[:10]
                if isinstance(e, dict) and e.get("ref")
            ]
            ev.append(("classification", str(r["id"]), None))
            if src.startswith("bip-rules"):
                if it.get("status") != "rule_based":
                    continue
                out.append(
                    Evidence(
                        chain=chain,
                        ref=addr,
                        subject_kind=kind,
                        concept=key,
                        evidence_class="bip_derived",
                        source_kind="bip_heuristic",
                        source_name=src,
                        source_table="wallet_classifications",
                        source_row_id=int(r["id"]),
                        observed_at=r["as_of"],
                        rule_based=True,
                        partial_coverage=partial,
                        evidence=ev,
                        detail={"explanation": it.get("explanation")},
                    )
                )
            else:
                conf = it.get("confidence")
                out.append(
                    Evidence(
                        chain=chain,
                        ref=addr,
                        subject_kind=kind,
                        concept=key,
                        evidence_class="ml_prediction",
                        source_kind="ml_model",
                        source_name=src,
                        source_table="wallet_classifications",
                        source_row_id=int(r["id"]),
                        observed_at=r["as_of"],
                        strength=float(conf) if isinstance(conf, int | float) else None,
                        calibrated=bool(it.get("calibrated")),
                        model_ref=src,
                        partial_coverage=partial,
                        evidence=ev,
                        detail={
                            "prediction_status": it.get("status"),
                            "note": "Model prediction, not established fact.",
                        },
                    )
                )
        an = p.get("anomaly") or {}
        if an.get("status") == "scored" and an.get("outlier"):
            pct = an.get("training_percentile")
            out.append(
                Evidence(
                    chain=chain,
                    ref=addr,
                    subject_kind=kind,
                    concept="unknown.ml_anomalous_behaviour",
                    evidence_class="ml_prediction",
                    source_kind="ml_model",
                    source_name=f"anomaly:{an.get('model', 'IsolationForest')}",
                    source_table="wallet_classifications",
                    source_row_id=int(r["id"]),
                    observed_at=r["as_of"],
                    strength=float(pct) if isinstance(pct, int | float) else 0.9,
                    model_ref=str(an.get("model")),
                    partial_coverage=partial,
                    evidence=[("classification", str(r["id"]), an.get("note"))],
                    detail={"anomaly_score": an.get("score"), "training_percentile": pct},
                )
            )
    return out


# --------------------------------------------------------------------------- known-noise registry
def _noise_concept(label: str) -> str | None:
    if label.startswith("cex"):
        return "venue.cex_exchange_address"
    if label.startswith("dex"):
        return "defi.dex_router"
    if label.startswith("bridge"):
        return "xchain.bridge_infrastructure"
    if label.startswith(("system", "wrapped", "compute", "spl", "associated")):
        return "code.system_program_or_contract"
    if "burn" in label:
        return "entity.burn_address"
    return None


def from_noise_registry(conn: Connection, idx: EntityIndex) -> list[Evidence]:
    """Reuse worthy_wallets.is_known_noise_address over known entities (curated registry)."""
    out: list[Evidence] = []
    for (chain, ref), (_eid, kind) in idx.by_ref.items():
        lab = is_known_noise_address(chain, ref)
        if not lab:
            continue
        key = _noise_concept(lab)
        if key is None:
            continue
        out.append(
            Evidence(
                chain=chain,
                ref=ref,
                subject_kind=kind,
                concept=key,
                evidence_class="bip_derived",
                source_kind="bip_heuristic",
                source_name="bip.discovery.worthy_wallets:known_noise",
                source_table="registry",
                source_row_id=0,
                observed_at=None,
                rule_based=True,
                evidence=[("url", f"registry:{lab}", "listed in BIP known-noise registry")],
                detail={"registry_label": lab},
            )
        )
    return out


# --------------------------------------------------------------------------- memory facts
def from_entity_facts(conn: Connection, idx: EntityIndex) -> list[Evidence]:
    out: list[Evidence] = []
    if not _has(conn, "entity_facts"):
        return out
    rows = conn.execute(
        text(
            "SELECT f.id, f.entity_id, f.fact_key, f.value_json, f.evidence_class, f.source,"
            " f.source_tx, f.observed_at, f.recorded_at, f.status, e.chain, e.ref, e.kind"
            " FROM entity_facts f JOIN entities e ON e.id=f.entity_id"
            " WHERE f.status IN ('current','outdated') AND f.fact_key NOT LIKE 'signal:%'"
            " AND f.fact_key <> 'classification'"
        )
    ).mappings()
    for r in rows:
        v = _j(r["value_json"])
        fk = r["fact_key"]
        base = {
            "chain": r["chain"],
            "ref": r["ref"],
            "subject_kind": r["kind"],
            "source_table": "entity_facts",
            "source_row_id": int(r["id"]),
            "observed_at": r["observed_at"] or r["recorded_at"],
        }
        ev: list[tuple[str, str, str | None]] = [("entity_fact", str(r["id"]), fk)]
        if r["source_tx"]:
            ev.append(("transaction", r["source_tx"], None))
        outdated = r["status"] == "outdated"

        def add(
            concept: str,
            ecls: str = "onchain_observed",
            skind: str = "bip_memory",
            params: tuple[tuple[str, str, str, str], ...] = (),
            rule_based: bool = True,
            strength: float | None = None,
            *,
            _b: J = base,
            _e: list = ev,
            _r: Any = r,
            _od: bool = outdated,
        ) -> None:
            out.append(
                Evidence(
                    **_b,
                    concept=concept,
                    evidence_class=ecls,
                    source_kind=skind,
                    source_name=f"memory:{_r['source']}",
                    rule_based=rule_based,
                    strength=strength,
                    params=params,
                    evidence=list(_e),
                    detail={"fact_status": "outdated"} if _od else {},
                )
            )
            if _od:
                out[-1].valid_to = _r["recorded_at"]

        if fk == "kind":
            k = {
                "contract": "code.contract",
                "pool": "venue.liquidity_pool",
                "token": "token.token",
                "program": "code.solana_program_deployment",
            }.get(str(v.get("signature")))
            if k:
                add(k)
        elif fk == "pool":
            add("venue.liquidity_pool")
        elif fk == "announced":
            a = v.get("as")
            if a == "mint":
                add("token.mint_announced")
                if v.get("token_program") == TOKEN_2022_PROGRAM:
                    add("token.token_2022_mint")
            elif a == "program":
                add("code.solana_program_deployment")
            elif a == "pool":
                add("venue.liquidity_pool")
        elif fk == "role:deployer":
            n = int(v.get("contracts_deployed") or 0)
            if n >= 1:
                add("entity.contract_deployer")
            if n >= 3:
                add("entity.repeat_contract_deployer")
            if n >= 10:
                add("entity.serial_deployer")
        elif fk == "token_activity":
            if int(v.get("stored_transfers") or 0) > 0:
                add("token.active_token")
        elif fk == "activity":
            if int(v.get("stored_transfers_out") or 0) + int(v.get("stored_transfers_in") or 0) > 0:
                add("entity.active_wallet")
                if int(v.get("level") or 0) >= 4:
                    add("entity.high_activity_wallet")
        elif fk.startswith("funded_by:"):
            funder = str(v.get("funder") or fk.split(":", 1)[1])
            ecls = "bip_derived" if r["evidence_class"] == "hypothesis" else "onchain_observed"
            add(
                "xchain.funded_by",
                ecls,
                params=(("funder", r["chain"], "wallet", funder),),
                rule_based=ecls == "onchain_observed",
                strength=0.5 if ecls == "bip_derived" else None,
            )
            if outdated:
                out[-1].polarity = 1
        elif fk == "deployed_by":
            dep = v.get("deployer")
            if dep:
                add("xchain.deployed_by", params=(("deployer", r["chain"], "wallet", str(dep)),))
    return out


# --------------------------------------------------------------------------- signals
_DETECTOR_CONCEPT = {
    "new_contract_deployment": "code.newly_deployed_contract",
    "new_token_activity": "token.newly_active_token",
    "solana_new_entities": "token.newly_discovered_solana_entity",
    "new_liquidity_pool": "venue.newly_created_pool",
    "pool_reserve_change": "venue.pool_reserve_change",
    "holder_concentration": "token.concentrated_holders",
    "large_transfer_mad": "tx.large_transfer_outlier",
    "dormant_reactivation": "entity.dormant_reactivation",
    "activity_burst": "entity.activity_burst",
    "common_funding_source": "xchain.common_funding_source",
    "expansion_shared_neighbourhood": "xchain.shared_neighbourhood",
}


def from_signals(conn: Connection, idx: EntityIndex) -> list[Evidence]:
    out: list[Evidence] = []
    if not _has(conn, "signals"):
        return out
    txs: dict[int, list[str]] = {}
    for sid, tx in conn.execute(text("SELECT signal_id, tx_id FROM signal_evidence")):
        txs.setdefault(int(sid), []).append(tx)
    for r in conn.execute(
        text(
            "SELECT id, detector_id, chain, subject_kind, subject_ref, confidence, status,"
            " observed_at, first_seen_at, last_seen_at, expires_at FROM signals"
        )
    ).mappings():
        key = _DETECTOR_CONCEPT.get(r["detector_id"])
        if key is None or r["status"] == "invalidated":
            continue
        kind = (
            r["subject_kind"]
            if r["subject_kind"] != "asset"
            else idx.kind(r["chain"], r["subject_ref"], "token")
        )
        ev: list[tuple[str, str, str | None]] = [("signal", str(r["id"]), r["detector_id"])]
        ev += [("transaction", t, None) for t in txs.get(int(r["id"]), [])[:10]]
        expired = r["status"] == "expired"
        out.append(
            Evidence(
                chain=r["chain"],
                ref=r["subject_ref"],
                subject_kind=kind,
                concept=key,
                evidence_class="statistical",
                source_kind="bip_detector",
                source_name=f"detector:{r['detector_id']}",
                source_table="signals",
                source_row_id=int(r["id"]),
                observed_at=r["observed_at"],
                strength=float(r["confidence"] or 0.0),
                evidence=ev,
                valid_to=(r["expires_at"] or r["last_seen_at"]) if expired else None,
                detail={
                    "signal_status": r["status"],
                    "first_seen_at": r["first_seen_at"],
                    "last_seen_at": r["last_seen_at"],
                },
            )
        )
    return out


# --------------------------------------------------------------------------- relationships
def from_relationships(conn: Connection, idx: EntityIndex) -> list[Evidence]:
    """funded_by hypotheses: target wallet <- source funder (parameterised by funder)."""
    out: list[Evidence] = []
    if not _has(conn, "entity_relationships"):
        return out
    for r in conn.execute(
        text(
            "SELECT id, chain, kind, source_kind, source_ref, target_kind, target_ref, basis,"
            " confidence, status, first_seen_at, last_seen_at FROM entity_relationships"
            " WHERE kind='funded_by'"
        )
    ).mappings():
        if r["basis"] != "hypothesis":
            continue  # observed funding is already covered by memory funded_by facts
        out.append(
            Evidence(
                chain=r["chain"],
                ref=r["target_ref"],
                subject_kind=r["target_kind"],
                concept="xchain.common_funding_recipient",
                evidence_class="bip_derived",
                source_kind="bip_heuristic",
                source_name="entity_relationships:funded_by",
                source_table="entity_relationships",
                source_row_id=int(r["id"]),
                observed_at=r["first_seen_at"],
                strength=float(r["confidence"] or 0.5),
                params=(("funder", r["chain"], r["source_kind"], r["source_ref"]),),
                evidence=[("relationship", str(r["id"]), "funded_by (hypothesis)")],
                valid_to=r["last_seen_at"] if r["status"] == "invalidated" else None,
                detail={"basis": r["basis"], "relationship_status": r["status"]},
            )
        )
    return out


# --------------------------------------------------------------------------- source tracer
_TRACER_ROLE = {
    "exchange_hot_wallet": "venue.exchange_hot_wallet",
    "exchange_sweeper": "trade.exchange_sweeper",
    "mev_arb_bot": "mev.mev_arb_bot",
    "trading_bot": "trade.trading_bot",
    "bridge_or_relayer": "xchain.bridge_or_relayer",
    "whale_or_treasury": "entity.whale_or_treasury",
    "unknown_high_volume": "trade.unknown_high_volume",
}


def from_source_tracer(conn: Connection, idx: EntityIndex) -> list[Evidence]:
    out: list[Evidence] = []
    if not _has(conn, "external_intel_snapshots"):
        return out
    for r in conn.execute(
        text(
            "SELECT id, chain, subject, payload_json, fetched_at FROM external_intel_snapshots"
            " WHERE provider='bip_source_tracer'"
        )
    ).mappings():
        p = _j(r["payload_json"])
        cl = p.get("classification") or {}
        role = cl.get("role")
        key = _TRACER_ROLE.get(str(role))
        if key is None:
            continue
        conf = cl.get("confidence")
        out.append(
            Evidence(
                chain=r["chain"],
                ref=r["subject"],
                subject_kind=idx.kind(r["chain"], r["subject"]),
                concept=key,
                evidence_class="bip_derived",
                source_kind="bip_heuristic",
                source_name="bip:source_tracer",
                source_table="external_intel_snapshots",
                source_row_id=int(r["id"]),
                observed_at=r["fetched_at"],
                strength=float(conf) if isinstance(conf, int | float) else 0.5,
                evidence=[("external_snapshot", str(r["id"]), f"role={role}")],
                detail={"role": role, "evidence": (cl.get("evidence") or [])[:5]},
            )
        )
    return out


# --------------------------------------------------------------------------- external providers
_RUG_RISK = {
    "low liquidity": "security.low_liquidity_token",
    "single holder ownership": "token.single_holder_ownership",
    "high holder concentration": "token.concentrated_holders",
    "creator history of rugged tokens": "security.creator_history_of_rugged_tokens",
    "copycat token": "token.copycat_token",
}


def from_external_providers(conn: Connection, idx: EntityIndex) -> list[Evidence]:
    """Third-party snapshots become external claims only."""
    out: list[Evidence] = []
    if not _has(conn, "external_intel_snapshots"):
        return out
    for r in conn.execute(
        text(
            "SELECT id, provider, kind, chain, subject, features_json, payload_json, fetched_at"
            " FROM external_intel_snapshots WHERE provider <> 'bip_source_tracer'"
        )
    ).mappings():
        prov, chain, subj = r["provider"], r["chain"], r["subject"]
        if chain == "global":
            continue
        feats = _j(r["features_json"])
        payload = _j(r["payload_json"])
        base = {
            "chain": chain,
            "ref": subj,
            "evidence_class": "external_claim",
            "source_kind": "provider_intel",
            "source_name": f"provider:{prov}",
            "source_table": "external_intel_snapshots",
            "source_row_id": int(r["id"]),
            "observed_at": r["fetched_at"],
            "evidence": [("external_snapshot", str(r["id"]), prov)],
        }
        if prov == "rugcheck":
            risks = [str(x) for x in (payload.get("risk_names") or [])]
            kind = idx.kind(chain, subj, "token")
            if risks:
                out.append(
                    Evidence(
                        **base,
                        subject_kind=kind,
                        concept="security.provider_flagged_risk",
                        strength=0.4,
                        detail={"risks": risks},
                    )
                )
            for rk in risks:
                k = _RUG_RISK.get(rk.lower())
                if k:
                    out.append(
                        Evidence(
                            **base, subject_kind=kind, concept=k, strength=0.4, detail={"risk": rk}
                        )
                    )
        elif "goplus" in prov:
            g = payload.get("goplus") or {}
            flags = [str(x) for x in (g.get("risk_flags") or [])]
            kind = idx.kind(chain, subj, "wallet")
            if flags or float(feats.get("goplus_malicious_score") or 0) > 0:
                out.append(
                    Evidence(
                        **base,
                        subject_kind=kind,
                        concept="security.provider_flagged_risk",
                        strength=0.4,
                        detail={"risk_flags": flags},
                    )
                )
            if any(re.search("phish|steal", f) for f in flags):
                out.append(
                    Evidence(
                        **base,
                        subject_kind=kind,
                        concept="security.phishing_or_stealing_flag",
                        strength=0.4,
                        detail={"risk_flags": flags},
                    )
                )
            if float(feats.get("contract_verified") or 0) > 0:
                out.append(
                    Evidence(
                        **base,
                        subject_kind=kind,
                        concept="code.verified_contract_source",
                        strength=0.5,
                        detail={"contract_verified": True},
                    )
                )
        elif prov == "geckoterminal" and r["kind"] == "trending_pools":
            # one snapshot listing trending pools: each listed pool is a provider claim
            listed = payload.get("_list") if isinstance(payload.get("_list"), list) else []
            for pos, item in enumerate(listed):
                addr = str((item or {}).get("address") or "") if isinstance(item, dict) else ""
                if not addr:
                    continue
                out.append(
                    Evidence(
                        chain=chain,
                        ref=addr,
                        subject_kind=idx.kind(chain, normalize_ref(chain, addr), "pool"),
                        concept="venue.provider_reported_trending_pool",
                        evidence_class="external_claim",
                        source_kind="provider_intel",
                        source_name=f"provider:{prov}",
                        source_table="external_intel_snapshots",
                        source_row_id=int(r["id"]),
                        observed_at=r["fetched_at"],
                        strength=0.3,
                        evidence=[("external_snapshot", str(r["id"]), f"{prov} trending list")],
                        detail={"list_position": pos + 1, "name": item.get("name")},
                    )
                )
        elif prov == "geckoterminal" and r["kind"] == "pool_flow":
            out.append(
                Evidence(
                    **base,
                    subject_kind=idx.kind(chain, subj, "pool"),
                    concept="venue.provider_reported_pool_activity",
                    strength=0.4,
                    detail={k: feats.get(k) for k in ("liquidity_usd", "volume_24h_usd")},
                )
            )
    return out


def from_training_samples(conn: Connection, idx: EntityIndex) -> list[Evidence]:
    """Stored ML training samples.

    Samples whose label source is an outside provider (``non_rpc:``) are external claims about the
    subject. Samples labelled by a BIP model or rule are model output (``ml_prediction``). Only
    positive labels become assignments; a negative training label is not evidence of absence.
    """
    out: list[Evidence] = []
    if not _has(conn, "ml_training_samples"):
        return out
    latest: dict[tuple[str, str, str, str], Any] = {}
    for r in conn.execute(
        text(
            "SELECT id, chain, address, entity_kind, as_of, label_name, label_value, label_source"
            " FROM ml_training_samples ORDER BY id"
        )
    ).mappings():
        if not is_known(r["chain"]):
            continue
        k = (
            r["chain"],
            normalize_ref(r["chain"], r["address"]),
            r["label_name"],
            r["label_source"] or "",
        )
        latest[k] = r  # keep the latest sample per subject and label
    for (chain, ref, label_name, src), r in latest.items():
        concept = _TRAINING_LABELS.get(label_name)
        if concept is None or not r["label_value"]:
            continue
        external = src.startswith("non_rpc:")
        out.append(
            Evidence(
                chain=chain,
                ref=ref,
                subject_kind=idx.kind(chain, ref, r["entity_kind"] or "pool"),
                concept=concept,
                evidence_class="external_claim" if external else "ml_prediction",
                source_kind="provider_intel" if external else "ml_model",
                source_name=f"provider:{src.split(':', 1)[1]}"
                if external
                else f"training:{src or 'unknown'}",
                source_table="ml_training_samples",
                source_row_id=int(r["id"]),
                observed_at=r["as_of"],
                strength=0.4 if external else None,
                model_ref=None if external else (src or None),
                evidence=[("training_sample", str(r["id"]), f"{label_name}={r['label_value']}")],
                detail={"label_name": label_name, "label_source": src},
            )
        )
    return out


_TRAINING_LABELS = {
    "money_flow_breakout": "trade.provider_labelled_money_flow_breakout",
    "token_security_risk": "security.provider_flagged_risk",
}


EXTRACTORS = (
    from_wallet_labels,
    from_entity_labels,
    from_wallet_classifications,
    from_noise_registry,
    from_entity_facts,
    from_signals,
    from_relationships,
    from_source_tracer,
    from_external_providers,
    from_training_samples,
)


def collect(conn: Connection, idx: EntityIndex | None = None) -> tuple[list[Evidence], J]:
    idx = idx or EntityIndex(conn)
    items: list[Evidence] = []
    counts: J = {}
    for fn in EXTRACTORS:
        got = fn(conn, idx)
        counts[fn.__name__] = len(got)
        items.extend(got)
    kept: list[Evidence] = []
    for e in items:
        if not is_known(e.chain):
            counts["skipped_unknown_chain"] = counts.get("skipped_unknown_chain", 0) + 1
            continue
        e.ref = normalize_ref(e.chain, e.ref)
        e.params = tuple((n, rc, rk, normalize_ref(rc, v)) for (n, rc, rk, v) in e.params)
        kept.append(e)
    return kept, counts

"""Read queries for the classification API: taxonomy, labels, entities by label, labels of an
entity (with combined view and source separation), history, evidence, related entities,
multi-label/behaviour search, unknown observations, clusters, candidates and stats.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from typing import Any

from sqlalchemy import bindparam, text
from sqlalchemy.engine import Connection

from bip.classification.chains import (
    chains_of_family,
    family_of_chain,
    is_evm,
    known_chains,
    normalize_ref,
)
from bip.classification.fusion import combined_view
from bip.classification.labels import LabelEngine, normalize
from bip.classification.pipeline import load_excludes

J = dict[str, Any]
CURRENT = ("active", "proposed", "expired")


def _rows(
    conn: Connection, sql: str, params: J | None = None, expanding: tuple[str, ...] = ()
) -> list[J]:
    stmt = text(sql)
    for e in expanding:
        if f":{e}" in sql:
            stmt = stmt.bindparams(bindparam(e, expanding=True))
    return [dict(r) for r in conn.execute(stmt, params or {}).mappings()]


def _label_brief(r: J) -> J:
    return {
        "label_uid": r["label_uid"],
        "canonical_key": r["canonical_key"],
        "name": r["name"],
        "path": r["path"],
        "kind": r["kind"],
        "origin": r["origin"],
        "curation_status": r["curation_status"],
        "lifecycle": r["lifecycle"],
        "version": r["current_version"],
        "sensitive": bool(r["sensitive"]),
    }


def taxonomy(conn: Connection) -> J:
    domains = _rows(
        conn, "SELECT code, name, description, status FROM taxonomy_domains ORDER BY id"
    )
    labels = _rows(
        conn,
        "SELECT l.*, d.code AS domain FROM taxonomy_labels l JOIN taxonomy_domains d ON d.id=l.domain_id"
        " WHERE l.dataset_kind='production' ORDER BY l.path",
    )
    counts = Counter(lb["domain"] for lb in labels)
    return {
        "domains": [{**d, "concepts": counts.get(d["code"], 0)} for d in domains],
        "labels": [
            {
                **_label_brief(lb),
                "domain": lb["domain"],
                "parent_id": lb["parent_id"],
                "id": lb["id"],
            }
            for lb in labels
        ],
    }


def search_labels(
    conn: Connection,
    *,
    q: str | None,
    domain: str | None,
    lifecycle: str | None,
    origin: str | None,
    chain: str | None,
    limit: int,
    offset: int,
) -> J:
    where = ["l.dataset_kind='production'"]
    p: J = {"limit": limit, "offset": offset}
    if q:
        where.append(
            "(l.canonical_key LIKE :like OR lower(l.name) LIKE :like OR lower(l.description) LIKE :like"
            " OR l.id IN (SELECT label_id FROM taxonomy_label_synonyms WHERE synonym_norm LIKE :nlike))"
        )
        p["like"] = f"%{q.lower()}%"
        p["nlike"] = f"%{normalize(q)}%"
    if domain:
        where.append("d.code=:domain")
        p["domain"] = domain
    if lifecycle:
        where.append("l.lifecycle=:lc")
        p["lc"] = lifecycle
    if origin:
        where.append("l.origin=:og")
        p["og"] = origin
    if chain:
        where.append("(l.chains LIKE :ch OR l.chains LIKE '%\"*\"%')")
        p["ch"] = f'%"{chain}"%'
    w = " AND ".join(where)
    total = conn.execute(
        text(
            f"SELECT COUNT(*) FROM taxonomy_labels l JOIN taxonomy_domains d ON d.id=l.domain_id WHERE {w}"  # noqa: S608 - fixed fragments, values bound
        ),
        p,
    ).scalar()
    rows = _rows(
        conn,
        f"SELECT l.*, d.code AS domain FROM taxonomy_labels l JOIN taxonomy_domains d ON d.id=l.domain_id"  # noqa: S608
        f" WHERE {w} ORDER BY l.canonical_key LIMIT :limit OFFSET :offset",
        p,
    )
    return {
        "total": int(total or 0),
        "limit": limit,
        "offset": offset,
        "items": [
            {**_label_brief(r), "domain": r["domain"], "description": r["description"]}
            for r in rows
        ],
    }


def label_detail(conn: Connection, term: str) -> J | None:
    eng = LabelEngine(conn)
    found = eng.resolve(term)
    if not found:
        return None
    lab = found[0]
    lid = int(lab["id"])
    syn = _rows(
        conn,
        "SELECT synonym_raw, source, language FROM taxonomy_label_synonyms WHERE label_id=:l",
        {"l": lid},
    )
    vers = _rows(
        conn,
        "SELECT version, change_kind, name, description, changed_by, change_note, created_at"
        " FROM taxonomy_label_versions WHERE label_id=:l ORDER BY version",
        {"l": lid},
    )
    prov = _rows(
        conn,
        "SELECT source_kind, source_name, source_ref, imported_at FROM taxonomy_concept_provenance"
        " WHERE label_id=:l",
        {"l": lid},
    )
    rels = _rows(
        conn,
        "SELECT r.relation, a.canonical_key AS from_key, b.canonical_key AS to_key"
        " FROM taxonomy_label_relations r JOIN taxonomy_labels a ON a.id=r.from_label_id"
        " JOIN taxonomy_labels b ON b.id=r.to_label_id WHERE r.from_label_id=:l OR r.to_label_id=:l",
        {"l": lid},
    )
    slots = _rows(
        conn,
        "SELECT position, param_name, allowed_ref_kind FROM taxonomy_concept_parameter_slots"
        " WHERE label_id=:l ORDER BY position",
        {"l": lid},
    )
    events = _rows(
        conn,
        "SELECT event, actor, note, from_state, to_state, at FROM taxonomy_label_events"
        " WHERE label_id=:l ORDER BY id",
        {"l": lid},
    )
    cnt = _rows(
        conn,
        "SELECT evidence_class, status, COUNT(*) AS n FROM classification_assignments WHERE label_id=:l"
        " GROUP BY 1, 2",
        {"l": lid},
    )
    children = _rows(
        conn, "SELECT canonical_key FROM taxonomy_labels WHERE parent_id=:l", {"l": lid}
    )
    return {
        **_label_brief(lab),
        "description": lab["description"],
        "definition": json.loads(lab["definition_json"] or "{}"),
        "subject_kinds": json.loads(lab["subject_kinds"]),
        "chains": json.loads(lab["chains"]),
        "dimension": lab["dimension"],
        "ambiguous_matches": [f["canonical_key"] for f in found[1:]],
        "synonyms": syn,
        "versions": vers,
        "provenance": prov,
        "relations": rels,
        "parameter_slots": slots,
        "children": [c["canonical_key"] for c in children],
        "events": events,
        "assignment_counts": cnt,
        "first_seen_at": lab["first_seen_at"],
        "last_seen_at": lab["last_seen_at"],
    }


def label_versions(conn: Connection, term: str) -> J | None:
    found = LabelEngine(conn).resolve(term)
    if not found:
        return None
    return {
        "label_uid": found[0]["label_uid"],
        "canonical_key": found[0]["canonical_key"],
        "versions": _rows(
            conn,
            "SELECT * FROM taxonomy_label_versions WHERE label_id=:l ORDER BY version",
            {"l": found[0]["id"]},
        ),
    }


def _subject_cols() -> str:
    return (
        "CASE WHEN a.subject_table='entities' THEN e.ref ELSE s.ref END AS ref,"
        " CASE WHEN a.subject_table='entities' THEN e.kind ELSE s.subject_kind END AS subject_kind"
    )


def _subject_joins() -> str:
    return (
        " LEFT JOIN entities e ON a.subject_table='entities' AND e.id=a.subject_id"
        " LEFT JOIN classification_subjects s ON a.subject_table='classification_subjects' AND s.id=a.subject_id"
    )


def _params_for(conn: Connection, ids: list[int]) -> dict[int, list[J]]:
    out: dict[int, list[J]] = defaultdict(list)
    if not ids:
        return out
    for r in _rows(
        conn,
        "SELECT assignment_id, param_name, ref_chain, ref_kind, ref_value FROM"
        " classification_assignment_parameters WHERE assignment_id IN :ids ORDER BY position",
        {"ids": ids},
        ("ids",),
    ):
        out[int(r["assignment_id"])].append(
            {
                "name": r["param_name"],
                "chain": r["ref_chain"],
                "kind": r["ref_kind"],
                "ref": r["ref_value"],
            }
        )
    return out


def entities_by_label(
    conn: Connection,
    term: str,
    *,
    chain: str | None,
    min_confidence: float | None,
    evidence_class: str | None,
    as_of: str | None,
    param_ref: str | None,
    include_negative: bool,
    limit: int,
    offset: int,
) -> J | None:
    found = LabelEngine(conn).resolve(term)
    if not found:
        return None
    ids = [int(f["id"]) for f in found]
    # follow merges: a merged concept's surviving concept also answers
    for f in found:
        if f["merged_into_id"]:
            ids.append(int(f["merged_into_id"]))
    where = ["a.label_id IN :ids"]
    p: J = {"ids": ids, "limit": limit, "offset": offset}
    if as_of:
        where.append(
            "a.valid_from <= :asof AND (a.valid_to IS NULL OR a.valid_to > :asof)"
            " AND a.recorded_at <= :asof"
        )
        p["asof"] = as_of
    else:
        where.append("a.status IN ('active','proposed')")
    if chain:
        where.append("a.chain=:chain")
        p["chain"] = chain
    if evidence_class:
        where.append("a.evidence_class=:ec")
        p["ec"] = evidence_class
    if not include_negative:
        where.append("a.polarity=1")
    if param_ref:
        pc, _, pv = param_ref.partition(":")
        if not pv:
            pc, pv = "", pc
        where.append(
            "a.id IN (SELECT assignment_id FROM classification_assignment_parameters"  # noqa: S608
            " WHERE ref_value=:pv" + (" AND ref_chain=:pc" if pc else "") + ")"
        )
        p["pv"] = pv
        if pc:
            p["pc"] = pc
    w = " AND ".join(where)
    rows = _rows(
        conn,
        f"SELECT a.*, {_subject_cols()} FROM classification_assignments a {_subject_joins()}"  # noqa: S608
        f" WHERE {w} ORDER BY a.subject_table, a.subject_id, a.id",
        p,
        ("ids",),
    )
    # group rows per subject + parameter binding and compute the combined view
    grouped: dict[tuple[str, int, str], list[J]] = defaultdict(list)
    for r in rows:
        grouped[(r["subject_table"], int(r["subject_id"]), r["parameter_digest"])].append(r)
    ex = load_excludes(conn)
    subj_rows = _subject_rows(conn, {(k[0], k[1]) for k in grouped})
    params = _params_for(conn, [int(r["id"]) for r in rows])
    items = []
    for (st, sid, _pd), rs in grouped.items():
        cv = combined_view(rs, excludes=ex, subject_rows=subj_rows.get((st, sid), []))
        if min_confidence is not None and cv["support_score"] < min_confidence:
            continue
        items.append(
            {
                "chain": rs[0]["chain"],
                "ref": rs[0]["ref"],
                "subject_kind": rs[0]["subject_kind"],
                "combined_view": cv,
                "assignments": [_assignment_brief(r, params.get(int(r["id"]), [])) for r in rs],
            }
        )
    items.sort(key=lambda d: (-d["combined_view"]["support_score"], d["chain"], d["ref"] or ""))
    return {
        "label": _label_brief(found[0]),
        "resolved_from": term,
        "total": len(items),
        "limit": limit,
        "offset": offset,
        "items": items[offset : offset + limit],
        "as_of": as_of,
    }


def _subject_rows(
    conn: Connection, subjects: set[tuple[str, int]]
) -> dict[tuple[str, int], list[J]]:
    out: dict[tuple[str, int], list[J]] = defaultdict(list)
    by_table: dict[str, list[int]] = defaultdict(list)
    for st, sid in subjects:
        by_table[st].append(sid)
    for st, ids in by_table.items():
        for r in _rows(
            conn,
            "SELECT * FROM classification_assignments WHERE subject_table=:st AND subject_id IN :ids"
            " AND status IN ('active','proposed')",
            {"st": st, "ids": ids},
            ("ids",),
        ):
            out[(st, int(r["subject_id"]))].append(r)
    return out


def _assignment_brief(r: J, params: list[J]) -> J:
    d = json.loads(r.get("detail_json") or "{}")
    return {
        "assignment_id": r["id"],
        "evidence_class": r["evidence_class"],
        "assertion": r["assertion"],
        "polarity": r["polarity"],
        "confidence": r["confidence"],
        "confidence_kind": r["confidence_kind"],
        "support": d.get("support"),
        "status": r["status"],
        "review_status": r["review_status"],
        "valid_from": r["valid_from"],
        "valid_to": r["valid_to"],
        "first_seen_at": r["first_seen_at"],
        "last_seen_at": r["last_seen_at"],
        "label_version": r["label_version"],
        "model_ref": r["model_ref"],
        "sources": d.get("sources", []),
        "partial_coverage": d.get("partial_coverage", False),
        "parameters": params,
        "established": r["evidence_class"] in ("onchain_observed", "human_reviewed")
        and r["assertion"] in ("observed", "confirmed"),
    }


def find_subject(conn: Connection, chain: str, ref: str) -> tuple[str, int, str] | None:
    r = conn.execute(
        text("SELECT id, kind FROM entities WHERE chain=:c AND ref=:r"), {"c": chain, "r": ref}
    ).first()
    if r:
        return ("entities", int(r[0]), r[1])
    if is_evm(chain):
        r = conn.execute(
            text("SELECT id, kind FROM entities WHERE chain=:c AND lower(ref)=lower(:r)"),
            {"c": chain, "r": ref},
        ).first()
        if r:
            return ("entities", int(r[0]), r[1])
    r = conn.execute(
        text(
            "SELECT id, subject_kind FROM classification_subjects WHERE chain=:c AND ref=:r LIMIT 1"
        ),
        {"c": chain, "r": normalize_ref(chain, ref)},
    ).first()
    if r:
        return ("classification_subjects", int(r[0]), r[1])
    return None


def entity_labels(
    conn: Connection, chain: str, ref: str, *, include_history: bool = False
) -> J | None:
    subj = find_subject(conn, chain, ref)
    if subj is None:
        return None
    st, sid, kind = subj
    rows = _rows(
        conn,
        "SELECT a.*, l.canonical_key, l.label_uid, l.name, l.sensitive, l.dimension AS ldim"
        " FROM classification_assignments a JOIN taxonomy_labels l ON l.id=a.label_id"
        " WHERE a.subject_table=:st AND a.subject_id=:si ORDER BY l.canonical_key, a.id",
        {"st": st, "si": sid},
    )
    current = [r for r in rows if r["status"] in ("active", "proposed")]
    params = _params_for(conn, [int(r["id"]) for r in rows])
    ex = load_excludes(conn)
    groups: dict[tuple[int, str], list[J]] = defaultdict(list)
    for r in current:
        groups[(int(r["label_id"]), r["parameter_digest"])].append(r)
    dims: dict[str, list[J]] = defaultdict(list)
    for (_lid, _pd), rs in groups.items():
        cv = combined_view(rs, excludes=ex, subject_rows=current)
        onchain = [
            _assignment_brief(r, params.get(int(r["id"]), []))
            for r in rs
            if r["evidence_class"] != "external_claim"
        ]
        claimed = [
            _assignment_brief(r, params.get(int(r["id"]), []))
            for r in rs
            if r["evidence_class"] == "external_claim"
        ]
        dims[rs[0]["dimension"]].append(
            {
                "canonical_key": rs[0]["canonical_key"],
                "label_uid": rs[0]["label_uid"],
                "name": rs[0]["name"],
                "sensitive": bool(rs[0]["sensitive"]),
                "parameters": params.get(int(rs[0]["id"]), []),
                "combined_view": cv,
                "verified_or_derived_evidence": onchain,
                "external_claims": claimed,
            }
        )
    summary = _rows(
        conn,
        "SELECT signature, features_json, coverage_json, computed_at FROM entity_behaviour_summaries"
        " WHERE subject_table=:st AND subject_id=:si AND window_kind='lifetime'",
        {"st": st, "si": sid},
    )
    unknown = _rows(
        conn,
        "SELECT signature, novelty_score, novelty_model, reason, reasons_json, status, cluster_id,"
        " first_seen_at, last_seen_at, occurrences FROM discovery_unknown_observations"
        " WHERE subject_table=:st AND subject_id=:si",
        {"st": st, "si": sid},
    )
    out: J = {
        "chain": chain,
        "ref": ref,
        "subject_kind": kind,
        "dimensions": dict(dims),
        "label_count": sum(len(v) for v in dims.values()),
        "behaviour_summary": (
            {
                "signature": summary[0]["signature"],
                "features": json.loads(summary[0]["features_json"]),
                "coverage": json.loads(summary[0]["coverage_json"] or "{}"),
                "computed_at": summary[0]["computed_at"],
            }
            if summary
            else None
        ),
        "unknown_observations": [
            {**u, "reasons": json.loads(u["reasons_json"] or "[]")} for u in unknown
        ],
        "separation_note": (
            "External claims are listed separately from on-chain, BIP-derived, ML and human-reviewed "
            "evidence. ML predictions are not established facts."
        ),
    }
    if include_history:
        out["history_rows"] = len(rows)
    return out


def entity_history(
    conn: Connection,
    chain: str,
    ref: str,
    *,
    label: str | None = None,
    as_of_recorded: str | None = None,
    limit: int = 200,
) -> J | None:
    subj = find_subject(conn, chain, ref)
    if subj is None:
        return None
    st, sid, _ = subj
    where = ["a.subject_table=:st", "a.subject_id=:si"]
    p: J = {"st": st, "si": sid, "limit": limit}
    if label:
        found = LabelEngine(conn).resolve(label)
        where.append("a.label_id IN :ids")
        p["ids"] = [int(f["id"]) for f in found] or [-1]
    if as_of_recorded:
        where.append("a.recorded_at <= :ar AND (a.superseded_at IS NULL OR a.superseded_at > :ar)")
        p["ar"] = as_of_recorded
    rows = _rows(
        conn,
        "SELECT a.*, l.canonical_key FROM classification_assignments a"  # noqa: S608
        " JOIN taxonomy_labels l ON l.id=a.label_id WHERE "
        + " AND ".join(where)
        + " ORDER BY a.recorded_at, a.id LIMIT :limit",
        p,
        ("ids",),
    )
    params = _params_for(conn, [int(r["id"]) for r in rows])
    return {
        "chain": chain,
        "ref": ref,
        "items": [
            {
                "canonical_key": r["canonical_key"],
                "recorded_at": r["recorded_at"],
                "superseded_at": r["superseded_at"],
                "supersedes_id": r["supersedes_id"],
                **_assignment_brief(r, params.get(int(r["id"]), [])),
            }
            for r in rows
        ],
    }


def entity_evidence(
    conn: Connection, chain: str, ref: str, *, label: str | None = None
) -> J | None:
    subj = find_subject(conn, chain, ref)
    if subj is None:
        return None
    st, sid, _ = subj
    where = ["a.subject_table=:st", "a.subject_id=:si"]
    p: J = {"st": st, "si": sid}
    if label:
        found = LabelEngine(conn).resolve(label)
        where.append("a.label_id IN :ids")
        p["ids"] = [int(f["id"]) for f in found] or [-1]
    rows = _rows(
        conn,
        "SELECT a.id, a.evidence_class, a.status, l.canonical_key FROM classification_assignments a"  # noqa: S608
        " JOIN taxonomy_labels l ON l.id=a.label_id WHERE "
        + " AND ".join(where)
        + " ORDER BY a.id",
        p,
        ("ids",),
    )
    ids = [int(r["id"]) for r in rows]
    ev: dict[int, list[J]] = defaultdict(list)
    src: dict[int, list[J]] = defaultdict(list)
    if ids:
        for r in _rows(
            conn,
            "SELECT assignment_id, evidence_kind, chain, ref, detail_json FROM"
            " classification_evidence WHERE assignment_id IN :ids",
            {"ids": ids},
            ("ids",),
        ):
            ev[int(r["assignment_id"])].append(
                {
                    "kind": r["evidence_kind"],
                    "chain": r["chain"],
                    "ref": r["ref"],
                    "detail": json.loads(r["detail_json"]) if r["detail_json"] else None,
                }
            )
        for r in _rows(
            conn,
            "SELECT assignment_id, source_kind, source_name, source_table, source_row_id,"
            " external_ref, observed_at FROM classification_assignment_sources"
            " WHERE assignment_id IN :ids",
            {"ids": ids},
            ("ids",),
        ):
            src[int(r["assignment_id"])].append(
                {k: v for k, v in r.items() if k != "assignment_id"}
            )
    return {
        "chain": chain,
        "ref": ref,
        "items": [
            {
                "assignment_id": r["id"],
                "canonical_key": r["canonical_key"],
                "evidence_class": r["evidence_class"],
                "status": r["status"],
                "provenance": src.get(int(r["id"]), []),
                "evidence": ev.get(int(r["id"]), []),
            }
            for r in rows
        ],
    }


def entity_related(conn: Connection, chain: str, ref: str, *, limit: int) -> J | None:
    subj = find_subject(conn, chain, ref)
    if subj is None:
        return None
    st, sid, _ = subj
    shared = _rows(
        conn,
        "SELECT l.canonical_key, CASE WHEN b.subject_table='entities' THEN e.ref ELSE s.ref END AS ref,"
        " b.chain FROM classification_assignments a JOIN classification_assignments b"
        " ON b.label_id=a.label_id AND b.id<>a.id AND b.status IN ('active','proposed')"
        " JOIN taxonomy_labels l ON l.id=a.label_id"
        " LEFT JOIN entities e ON b.subject_table='entities' AND e.id=b.subject_id"
        " LEFT JOIN classification_subjects s ON b.subject_table='classification_subjects' AND s.id=b.subject_id"
        " WHERE a.subject_table=:st AND a.subject_id=:si AND a.status IN ('active','proposed')"
        " AND a.polarity=1 AND b.polarity=1 AND l.canonical_key NOT IN"
        " ('token.mint_announced','token.token_2022_mint','entity.active_wallet','code.contract')"
        " LIMIT 5000",
        {"st": st, "si": sid},
    )
    score: Counter[tuple[str, str]] = Counter()
    via: dict[tuple[str, str], set[str]] = defaultdict(set)
    for r in shared:
        if r["ref"]:
            score[(r["chain"], r["ref"])] += 1
            via[(r["chain"], r["ref"])].add(r["canonical_key"])
    rels = _rows(
        conn,
        "SELECT kind, source_ref, target_ref, basis, confidence, status FROM entity_relationships"
        " WHERE chain=:c AND (source_ref=:r OR target_ref=:r) LIMIT 200",
        {"c": chain, "r": ref},
    )
    cluster = _rows(
        conn,
        "SELECT o.cluster_id, c.signature_centroid, c.size FROM discovery_unknown_observations o"
        " JOIN discovery_unknown_clusters c ON c.id=o.cluster_id"
        " WHERE o.subject_table=:st AND o.subject_id=:si AND o.cluster_id IS NOT NULL",
        {"st": st, "si": sid},
    )
    cluster_members: list[J] = []
    if cluster:
        cluster_members = _rows(
            conn,
            "SELECT e.chain, e.ref, e.kind FROM discovery_unknown_observations o"
            " JOIN entities e ON o.subject_table='entities' AND e.id=o.subject_id"
            " WHERE o.cluster_id=:c AND NOT (o.subject_table=:st AND o.subject_id=:si) LIMIT :l",
            {"c": cluster[0]["cluster_id"], "st": st, "si": sid, "l": limit},
        )
    top = sorted(score.items(), key=lambda kv: (-kv[1], kv[0]))[:limit]
    return {
        "chain": chain,
        "ref": ref,
        "shared_labels": [
            {"chain": k[0], "ref": k[1], "shared": v, "labels": sorted(via[k])} for k, v in top
        ],
        "relationships": rels,
        "unknown_cluster": cluster[0] if cluster else None,
        "unknown_cluster_members": cluster_members,
    }


def search(
    conn: Connection,
    *,
    labels: list[str],
    mode: str,
    behaviour: str | None,
    chain: str | None,
    min_confidence: float | None,
    subject_kind: str | None,
    evidence_class: str | None,
    limit: int,
    offset: int,
) -> J:
    eng = LabelEngine(conn)
    resolved: J = {}
    unresolved: list[str] = []
    id_sets: list[set[int]] = []
    for term in labels:
        found = eng.resolve(term)
        if not found:
            unresolved.append(term)
            id_sets.append(set())
            continue
        resolved[term] = [f["canonical_key"] for f in found]
        id_sets.append({int(f["id"]) for f in found})
    per_subject: dict[tuple[str, int], dict[int, list[J]]] = defaultdict(lambda: defaultdict(list))
    all_ids = sorted(set().union(*id_sets)) if id_sets else []
    if all_ids:
        p: J = {"ids": all_ids}
        extra = ""
        if chain:
            extra += " AND a.chain=:chain"
            p["chain"] = chain
        if evidence_class:
            extra += " AND a.evidence_class=:ec"
            p["ec"] = evidence_class
        for r in _rows(
            conn,
            "SELECT a.* FROM classification_assignments a WHERE a.label_id IN :ids"  # noqa: S608
            " AND a.status IN ('active','proposed') AND a.polarity=1" + extra,
            p,
            ("ids",),
        ):
            per_subject[(r["subject_table"], int(r["subject_id"]))][int(r["label_id"])].append(r)
    matches: list[tuple[str, int]] = []
    if id_sets:
        for subj, by_label in per_subject.items():
            hits = [bool(s & set(by_label)) for s in id_sets]
            if all(hits) if mode == "all" else any(hits):
                matches.append(subj)
    elif behaviour or chain or subject_kind:
        matches = []
    beh_subjects: set[tuple[str, int]] | None = None
    if behaviour:
        sig = behaviour.split(":", 1)[1] if behaviour.startswith("signature:") else behaviour
        beh_subjects = {
            (r["subject_table"], int(r["subject_id"]))
            for r in _rows(
                conn,
                "SELECT subject_table, subject_id FROM entity_behaviour_summaries"  # noqa: S608
                " WHERE signature LIKE :s" + (" AND chain=:c" if chain else ""),
                {"s": f"%{sig}%", **({"c": chain} if chain else {})},
            )
        }
        matches = [m for m in matches if m in beh_subjects] if id_sets else sorted(beh_subjects)
    ex = load_excludes(conn)
    subj_rows = _subject_rows(conn, set(matches))
    info = _subject_info(conn, set(matches))
    items = []
    for subj in matches:
        meta = info.get(subj)
        if meta is None or (subject_kind and meta["kind"] != subject_kind):
            continue
        rows = subj_rows.get(subj, [])
        labels_here = []
        groups: dict[tuple[int, str], list[J]] = defaultdict(list)
        for r in rows:
            groups[(int(r["label_id"]), r["parameter_digest"])].append(r)
        best = 0.0
        wanted = set().union(*id_sets) if id_sets else set()
        for (lid, _pd), rs in groups.items():
            if wanted and lid not in wanted:
                continue
            cv = combined_view(rs, excludes=ex, subject_rows=rows)
            best = max(best, cv["support_score"])
            labels_here.append(
                {"label_id": lid, "combined": cv["assertion"], "support_score": cv["support_score"]}
            )
        if min_confidence is not None and best < min_confidence:
            continue
        items.append(
            {
                "chain": meta["chain"],
                "ref": meta["ref"],
                "subject_kind": meta["kind"],
                "matched_labels": labels_here,
                "best_support": round(best, 4),
            }
        )
    keys = {}
    lids = sorted({m["label_id"] for it in items for m in it["matched_labels"]})
    if lids:
        keys = {
            int(r["id"]): r["canonical_key"]
            for r in _rows(
                conn,
                "SELECT id, canonical_key FROM taxonomy_labels WHERE id IN :ids",
                {"ids": lids},
                ("ids",),
            )
        }
    for it in items:
        for m in it["matched_labels"]:
            m["canonical_key"] = keys.get(m.pop("label_id"))
    items.sort(key=lambda d: (-d["best_support"], d["chain"], d["ref"]))
    return {
        "mode": mode,
        "resolved_labels": resolved,
        "unresolved_labels": unresolved,
        "total": len(items),
        "limit": limit,
        "offset": offset,
        "items": items[offset : offset + limit],
    }


def _subject_info(conn: Connection, subjects: set[tuple[str, int]]) -> dict[tuple[str, int], J]:
    out: dict[tuple[str, int], J] = {}
    by_table: dict[str, list[int]] = defaultdict(list)
    for st, sid in subjects:
        by_table[st].append(sid)
    if by_table.get("entities"):
        for r in _rows(
            conn,
            "SELECT id, chain, ref, kind FROM entities WHERE id IN :ids",
            {"ids": by_table["entities"]},
            ("ids",),
        ):
            out[("entities", int(r["id"]))] = {
                "chain": r["chain"],
                "ref": r["ref"],
                "kind": r["kind"],
            }
    if by_table.get("classification_subjects"):
        for r in _rows(
            conn,
            "SELECT id, chain, ref, subject_kind FROM classification_subjects WHERE id IN :ids",
            {"ids": by_table["classification_subjects"]},
            ("ids",),
        ):
            out[("classification_subjects", int(r["id"]))] = {
                "chain": r["chain"],
                "ref": r["ref"],
                "kind": r["subject_kind"],
            }
    return out


def unknown(
    conn: Connection,
    *,
    chain: str | None,
    reason: str | None,
    status: str | None,
    min_novelty: float | None,
    cluster_id: int | None,
    limit: int,
    offset: int,
) -> J:
    where = ["1=1"]
    p: J = {"limit": limit, "offset": offset}
    if chain:
        where.append("o.chain=:c")
        p["c"] = chain
    if reason:
        where.append("o.reason=:r")
        p["r"] = reason
    if status:
        where.append("o.status=:s")
        p["s"] = status
    if min_novelty is not None:
        where.append("o.novelty_score>=:n")
        p["n"] = min_novelty
    if cluster_id is not None:
        where.append("o.cluster_id=:cl")
        p["cl"] = cluster_id
    w = " AND ".join(where)
    total = conn.execute(
        text(f"SELECT COUNT(*) FROM discovery_unknown_observations o WHERE {w}"),  # noqa: S608
        p,
    ).scalar()
    obs = _rows(
        conn,
        f"SELECT o.*, e.ref, e.kind FROM discovery_unknown_observations o"  # noqa: S608
        f" LEFT JOIN entities e ON o.subject_table='entities' AND e.id=o.subject_id WHERE {w}"
        " ORDER BY o.novelty_score DESC, o.id LIMIT :limit OFFSET :offset",
        p,
    )
    clusters = _rows(
        conn,
        "SELECT c.*, (SELECT COUNT(*) FROM discovery_label_candidates k WHERE k.cluster_id=c.id) AS candidates"  # noqa: S608
        " FROM discovery_unknown_clusters c"
        + (" WHERE c.chain=:c" if chain else "")
        + " ORDER BY c.size DESC, c.id LIMIT 200",
        {"c": chain} if chain else {},
    )
    return {
        "total": int(total or 0),
        "limit": limit,
        "offset": offset,
        "observations": [
            {
                "id": o["id"],
                "chain": o["chain"],
                "ref": o["ref"],
                "subject_kind": o["subject_kind"],
                "signature": o["signature"],
                "novelty_score": o["novelty_score"],
                "novelty_model": o["novelty_model"],
                "reason": o["reason"],
                "reasons": json.loads(o["reasons_json"] or "[]"),
                "status": o["status"],
                "cluster_id": o["cluster_id"],
                "first_seen_at": o["first_seen_at"],
                "last_seen_at": o["last_seen_at"],
                "occurrences": o["occurrences"],
            }
            for o in obs
        ],
        "clusters": clusters,
    }


def _candidate_view(conn: Connection, c: J) -> J:
    near = None
    if c["nearest_label_id"]:
        near = conn.execute(
            text("SELECT canonical_key FROM taxonomy_labels WHERE id=:i"),
            {"i": c["nearest_label_id"]},
        ).scalar()
    parent = None
    if c["proposed_parent_id"]:
        parent = conn.execute(
            text("SELECT canonical_key FROM taxonomy_labels WHERE id=:i"),
            {"i": c["proposed_parent_id"]},
        ).scalar()
    return {
        "id": c["id"],
        "candidate_uid": c["candidate_uid"],
        "cluster_id": c["cluster_id"],
        "proposed_key": c["proposed_key"],
        "proposed_name": c["proposed_name"],
        "proposed_parent": parent,
        "proposed_definition": json.loads(c["proposed_definition_json"] or "{}"),
        "generator": c["generator"],
        "generator_ref": c["generator_ref"],
        "nearest_label": near,
        "nearest_similarity": c["nearest_similarity"],
        "overlap_fraction": c["overlap_fraction"],
        "recommendation": c["recommendation"],
        "support_entities": c["support_entities"],
        "evidence": json.loads(c["evidence_summary_json"] or "{}"),
        "status": c["status"],
        "promoted_label_id": c["promoted_label_id"],
        "created_at": c["created_at"],
        "reviewed_at": c["reviewed_at"],
        "established": c["status"] == "approved",
        "note": "Discovery output: a proposal for human review, not an established classification."
        if c["status"] != "approved"
        else "Approved by a human reviewer.",
    }


def candidates(
    conn: Connection, *, status: str | None, limit: int, offset: int, chain: str | None = None
) -> J:
    p: J = {"limit": limit, "offset": offset}
    conds = []
    if status:
        conds.append("c.status=:s")
        p["s"] = status
    if chain:
        conds.append("c.cluster_id IN (SELECT id FROM discovery_unknown_clusters WHERE chain=:ch)")
        p["ch"] = chain
    w = (" WHERE " + " AND ".join(conds)) if conds else ""
    total = conn.execute(
        text(f"SELECT COUNT(*) FROM discovery_label_candidates c{w}"),  # noqa: S608 - fixed fragments, values bound
        p,
    ).scalar()
    rows = _rows(
        conn,
        f"SELECT c.* FROM discovery_label_candidates c{w}"  # noqa: S608
        " ORDER BY c.support_entities DESC, c.id LIMIT :limit OFFSET :offset",
        p,
    )
    return {
        "total": int(total or 0),
        "limit": limit,
        "offset": offset,
        "items": [_candidate_view(conn, r) for r in rows],
    }


def candidate(conn: Connection, cid: int) -> J | None:
    rows = _rows(conn, "SELECT * FROM discovery_label_candidates WHERE id=:i", {"i": cid})
    if not rows:
        return None
    view = _candidate_view(conn, rows[0])
    view["reviews"] = _rows(
        conn,
        "SELECT decision, reviewer, note, reviewed_at FROM classification_reviews"
        " WHERE target_type='candidate' AND target_id=:i ORDER BY id",
        {"i": cid},
    )
    if rows[0]["cluster_id"]:
        view["members"] = _rows(
            conn,
            "SELECT e.chain, e.ref, e.kind, o.novelty_score, o.reason FROM discovery_unknown_observations o"
            " JOIN entities e ON o.subject_table='entities' AND e.id=o.subject_id"
            " WHERE o.cluster_id=:c ORDER BY o.novelty_score DESC LIMIT 50",
            {"c": rows[0]["cluster_id"]},
        )
    return view


def stats(conn: Connection) -> J:
    counts = LabelEngine(conn).counts()
    a_status = {
        r["status"]: r["n"]
        for r in _rows(
            conn, "SELECT status, COUNT(*) AS n FROM classification_assignments GROUP BY 1"
        )
    }
    a_class = {
        r["evidence_class"]: r["n"]
        for r in _rows(
            conn,
            "SELECT evidence_class, COUNT(*) AS n FROM classification_assignments"
            " WHERE status IN ('active','proposed','expired') GROUP BY 1",
        )
    }
    qualified = conn.execute(
        text(
            "SELECT COUNT(*) FROM classification_assignments WHERE parameter_digest<>''"
            " AND status IN ('active','proposed','expired')"
        )
    ).scalar()
    subjects = conn.execute(
        text(
            "SELECT COUNT(*) FROM (SELECT DISTINCT subject_table, subject_id FROM classification_assignments)"
        )
    ).scalar()
    storage = {}
    try:
        for r in conn.execute(text("SELECT name, SUM(pgsize) FROM dbstat GROUP BY name")):
            storage[r[0]] = int(r[1])
    except Exception:  # noqa: BLE001 - dbstat may be unavailable
        storage = {}
    from bip.classification.ddl import NEW_TABLES

    new_bytes = sum(
        v
        for k, v in storage.items()
        if k in NEW_TABLES or any(k.startswith(f"ix_{t[:12]}") for t in NEW_TABLES)
    )
    runs = _rows(
        conn,
        "SELECT id, kind, ruleset_hash, started_at, finished_at, status FROM classification_runs"
        " ORDER BY id DESC LIMIT 5",
    )
    return {
        "concepts": counts,
        "assignments_by_status": a_status,
        "assignments_by_evidence_class": a_class,
        "qualified_assignments": int(qualified or 0),
        "subjects_with_assignments": int(subjects or 0),
        "unknown_observations": {
            r["status"]: r["n"]
            for r in _rows(
                conn, "SELECT status, COUNT(*) AS n FROM discovery_unknown_observations GROUP BY 1"
            )
        },
        "unknown_clusters": int(
            conn.execute(text("SELECT COUNT(*) FROM discovery_unknown_clusters")).scalar() or 0
        ),
        "candidates_by_status": {
            r["status"]: r["n"]
            for r in _rows(
                conn, "SELECT status, COUNT(*) AS n FROM discovery_label_candidates GROUP BY 1"
            )
        },
        "by_chain": chain_coverage(conn),
        "storage_bytes_new_tables_estimate": new_bytes,
        "recent_runs": runs,
    }


def chain_coverage(conn: Connection) -> J:
    """Per-chain coverage for every registered chain, including chains with no data.

    ``coverage`` is ``none`` when the chain has no entities and no classification subjects,
    ``external_claims_only`` when it has subjects but no stored entities or behaviour summaries,
    and ``entities`` otherwise.
    """
    from bip.contracts.blockchain import ChainFamily

    def grouped(sql: str) -> dict[str, Any]:
        return {r["chain"]: r["n"] for r in _rows(conn, sql)}

    entities = grouped("SELECT chain, COUNT(*) AS n FROM entities GROUP BY chain")
    subjects = grouped("SELECT chain, COUNT(*) AS n FROM classification_subjects GROUP BY chain")
    summaries = grouped(
        "SELECT chain, COUNT(*) AS n FROM entity_behaviour_summaries GROUP BY chain"
    )
    unknowns = grouped(
        "SELECT chain, COUNT(*) AS n FROM discovery_unknown_observations WHERE status='open'"
        " GROUP BY chain"
    )
    clusters = grouped("SELECT chain, COUNT(*) AS n FROM discovery_unknown_clusters GROUP BY chain")
    by_class: dict[str, dict[str, int]] = defaultdict(dict)
    for r in _rows(
        conn,
        "SELECT chain, evidence_class, COUNT(*) AS n FROM classification_assignments"
        " WHERE status IN ('active','proposed','expired') GROUP BY 1, 2",
    ):
        by_class[r["chain"]][r["evidence_class"]] = r["n"]
    seen = set(entities) | set(subjects) | set(by_class)
    out: J = {}
    for chain in list(known_chains()) + sorted(seen - set(known_chains())):
        fam = family_of_chain(chain)
        classes = by_class.get(chain, {})
        n_ent = entities.get(chain, 0)
        n_sub = subjects.get(chain, 0)
        if n_ent:
            coverage = "entities"
        elif n_sub or classes:
            coverage = "external_claims_only" if set(classes) <= {"external_claim"} else "subjects"
        else:
            coverage = "none"
        out[chain] = {
            "family": fam.value if fam else None,
            "known": chain in known_chains(),
            "coverage": coverage,
            "entities": n_ent,
            "classification_subjects": n_sub,
            "behaviour_summaries": summaries.get(chain, 0),
            "assignments_by_evidence_class": classes,
            "assignments_total": sum(classes.values()),
            "unknown_observations_open": unknowns.get(chain, 0),
            "unknown_clusters": clusters.get(chain, 0),
        }
    out_families = {
        f.value: list(chains_of_family(f)) for f in (ChainFamily.EVM, ChainFamily.SOLANA)
    }
    return {"chains": out, "families": out_families}

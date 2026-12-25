"""Unknown-discovery algorithm.

stored summaries -> behaviour signatures -> novelty scoring -> unknown pool -> clustering
-> deterministic candidate descriptors -> comparison with the taxonomy -> proposals.

Candidates are always ``proposed`` with ``established: false``. Only a human reviewer can
promote a candidate into a taxonomy concept; the proposer can never approve its own output.
"""

from __future__ import annotations

import hashlib
import json
import math
import statistics
from collections import Counter, defaultdict
from typing import Any

from sqlalchemy import bindparam, text
from sqlalchemy.engine import Connection

from bip.classification.labels import ReviewError, is_human, label_uid, tokens
from bip.classification.summaries import FEATURE_VERSION, dumps, numeric_vector

J = dict[str, Any]

NOVELTY_PERCENTILE = 0.95
MIN_CLUSTER_SIZE = 3
LINK_SIMILARITY = 0.6
MIN_RECURRENCE_UNLINKED = 5
LOW_CONFIDENCE = 0.5


# --------------------------------------------------------------------------- novelty
def _percentile_ranks(values: list[float]) -> list[float]:
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    n = len(values)
    i = 0
    while i < n:
        j = i
        while j + 1 < n and values[order[j + 1]] == values[order[i]]:
            j += 1
        avg = (i + j) / 2.0
        for k in range(i, j + 1):
            ranks[order[k]] = avg / max(1, n - 1)
        i = j + 1
    return ranks


def novelty_scores(
    ids: list[int],
    summaries: dict[int, J],
    *,
    use_isolation_forest: bool = True,
    seed: int = 42,
) -> tuple[dict[int, float], str]:
    """Novelty percentile in [0, 1] per entity, relative to entities of the same kind.

    Numeric part: IsolationForest on log-scaled summary features when scikit-learn is
    available; otherwise the mean absolute robust z-score (median/MAD). Combined with the
    rarity of the entity's behaviour signature (-log frequency within its kind).
    """
    by_kind: dict[str, list[int]] = defaultdict(list)
    for eid in ids:
        by_kind[summaries[eid]["kind"]].append(eid)
    scores: dict[int, float] = {}
    methods: set[str] = set()
    for members in by_kind.values():
        keys = sorted({k for m in members for k in summaries[m]["features"]})
        numeric: list[float] = [0.0] * len(members)
        if keys and len(members) >= 10:
            X = [numeric_vector(summaries[m], keys) for m in members]
            done = False
            if use_isolation_forest:
                try:
                    from sklearn.ensemble import IsolationForest  # type: ignore[import-not-found]

                    model = IsolationForest(n_estimators=100, random_state=seed, n_jobs=1)
                    model.fit(X)
                    numeric = [-float(v) for v in model.score_samples(X)]
                    methods.add("isolation_forest")
                    done = True
                except Exception:  # noqa: BLE001 - optional dependency / numerical failure
                    done = False
            if not done:
                cols = list(zip(*X, strict=True))
                med = [statistics.median(c) for c in cols]
                mad = [
                    statistics.median([abs(v - m) for v in c]) or 1.0
                    for c, m in zip(cols, med, strict=True)
                ]
                numeric = [
                    sum(abs(v - m) / (1.4826 * d) for v, m, d in zip(row, med, mad, strict=True))
                    / len(keys)
                    for row in X
                ]
                methods.add("robust_zscore")
        freq = Counter(summaries[m]["signature"] for m in members)
        n = len(members)
        rarity = [-math.log(freq[summaries[m]["signature"]] / n) for m in members]
        pn = _percentile_ranks(numeric)
        pr = _percentile_ranks(rarity)
        for i, m in enumerate(members):
            scores[m] = round(0.5 * pn[i] + 0.5 * pr[i], 4)
    method = "+".join(sorted(methods)) or "signature_rarity"
    return scores, f"{method}+signature_rarity"


BEHAVIOUR_PREFIXES = ("act=", "tok_act=", "deploys=", "sig=", "rel_", "f_", "funders=", "cp=")


def has_behaviour(summary: J) -> bool:
    """True when the summary records observed activity, signals, relationships or features
    beyond mere identity (kind, announcement, mint program, decimals)."""
    for c in summary["components"]:
        if c.startswith(BEHAVIOUR_PREFIXES):
            if c in ("act=0", "tok_act=0", "deploys=0") or c.endswith("=na"):
                continue
            return True
    return False


# --------------------------------------------------------------------------- unknown pool
def find_unknowns(
    summaries: dict[int, J],
    assignments_by_entity: dict[int, list[J]],
    novelty: dict[int, float],
    *,
    disputed_entities: set[int] | None = None,
) -> list[J]:
    """Entities whose behaviour is not explained by existing concepts, or that look novel."""
    disputed_entities = disputed_entities or set()
    # novelty threshold per kind
    by_kind: dict[str, list[float]] = defaultdict(list)
    for eid, s in novelty.items():
        by_kind[summaries[eid]["kind"]].append(s)
    thr = {}
    for k, vals in by_kind.items():
        vals = sorted(vals)
        thr[k] = vals[min(len(vals) - 1, int(NOVELTY_PERCENTILE * len(vals)))]
    out: list[J] = []
    for eid, summ in summaries.items():
        if not summ["informative"]:
            continue
        rows = [
            r
            for r in assignments_by_entity.get(eid, [])
            if r["polarity"] == 1 and r["status"] != "expired"
        ]
        # structural identity concepts ("is a token/contract") do not explain behaviour, but an
        # entity with no observed behaviour at all is "identified, behaviour not observed",
        # not an unknown pattern.
        behavioural = [r for r in rows if r["concept_kind"] == "behaviour"]
        reasons: list[str] = []
        if not behavioural and (not rows or has_behaviour(summ)):
            reasons.append("no_rule_matched")
        elif behavioural and all(
            (r["support"] is not None and r["support"] < LOW_CONFIDENCE) for r in behavioural
        ):
            reasons.append("low_confidence_all")
        nv = novelty.get(eid, 0.0)
        if nv >= thr.get(summ["kind"], 1.0) and nv > 0:
            reasons.append("ood_novelty")
        if eid in disputed_entities:
            reasons.append("contradiction")
        if not reasons:
            continue
        priority = ["contradiction", "ood_novelty", "low_confidence_all", "no_rule_matched"]
        primary = next(p for p in priority if p in reasons)
        out.append(
            {
                "entity_id": eid,
                "chain": summ["chain"],
                "kind": summ["kind"],
                "signature": summ["signature"],
                "novelty": nv,
                "reason": primary,
                "reasons": reasons,
            }
        )
    return out


# --------------------------------------------------------------------------- clustering
def _distance(a: list[str], b: list[str]) -> float:
    """Component distance: share of positions that differ, plus length difference."""
    da = dict(c.split("=", 1) for c in a if "=" in c)
    db = dict(c.split("=", 1) for c in b if "=" in c)
    keys = set(da) | set(db)
    if not keys:
        return 0.0
    diff = sum(1 for k in keys if da.get(k) != db.get(k))
    return diff / len(keys)


def cluster_unknowns(unknowns: list[J], summaries: dict[int, J]) -> list[J]:
    """Group unknowns by (chain, kind): identical signatures first, then leader clustering of
    signatures whose component distance is small. Deterministic (sorted input)."""
    groups: dict[tuple[str, str], dict[str, list[J]]] = defaultdict(lambda: defaultdict(list))
    for u in unknowns:
        groups[(u["chain"], u["kind"])][u["signature"]].append(u)
    clusters: list[J] = []
    for (chain, kind), sigs in sorted(groups.items()):
        leaders: list[J] = []
        for sig in sorted(sigs, key=lambda s: (-len(sigs[s]), s)):
            comp = summaries[sigs[sig][0]["entity_id"]]["components"]
            placed = None
            for ld in leaders:
                if 1.0 - _distance(comp, ld["components"]) >= LINK_SIMILARITY:
                    placed = ld
                    break
            if placed is None:
                leaders.append(
                    {"components": comp, "centroid": sig, "sigs": [sig], "members": list(sigs[sig])}
                )
            else:
                placed["sigs"].append(sig)
                placed["members"].extend(sigs[sig])
        for ld in leaders:
            size = len(ld["members"])
            if size < MIN_CLUSTER_SIZE:
                continue
            clusters.append(
                {
                    "chain": chain,
                    "kind": kind,
                    "centroid": ld["centroid"],
                    "signatures": sorted(ld["sigs"]),
                    "members": ld["members"],
                    "size": size,
                    "method": "signature_leader_components",
                }
            )
    return clusters


# --------------------------------------------------------------------------- candidates
def describe_cluster(
    cluster: J, summaries: dict[int, J], population_by_kind: dict[str, list[int]]
) -> J:
    """Deterministic descriptor: components shared by most members, and tokens that are
    over-represented in the cluster versus the population of the same kind."""
    members = [m["entity_id"] for m in cluster["members"]]
    comp_counts: Counter[str] = Counter()
    for m in members:
        comp_counts.update(set(summaries[m]["components"]))
    shared = sorted(c for c, n in comp_counts.items() if n >= 0.8 * len(members))
    tok_cluster: Counter[str] = Counter()
    for m in members:
        tok_cluster.update(set(summaries[m]["tokens"]))
    pop = population_by_kind.get(cluster["kind"], [])
    tok_pop: Counter[str] = Counter()
    for p in pop:
        tok_pop.update(set(summaries[p]["tokens"]))
    distinctive = []
    for t, n in tok_cluster.items():
        pc = n / len(members)
        pp = (tok_pop.get(t, 0) + 1) / (len(pop) + 1)
        lift = pc / pp
        if pc >= 0.5 and t not in (f"kind:{cluster['kind']}", f"chain:{cluster['chain']}"):
            distinctive.append(
                {
                    "token": t,
                    "cluster_share": round(pc, 3),
                    "population_share": round(pp, 3),
                    "lift": round(lift, 2),
                }
            )
    distinctive.sort(key=lambda d: (-d["lift"], d["token"]))
    name_bits = [d["token"].replace(":", " ").replace("_", " ") for d in distinctive[:3]]
    if not name_bits:
        name_bits = [c.replace("=", " ") for c in shared if not c.startswith("kind=")][:3]
    name = f"{cluster['kind']} pattern: " + (", ".join(name_bits) or cluster["centroid"])
    return {"shared_components": shared, "distinctive": distinctive[:8], "name": name}


def compare_with_taxonomy(
    descriptor: J,
    cluster: J,
    labels: list[J],
    label_tokens: dict[int, set[str]],
    member_labels: dict[int, Counter[int]],
) -> J:
    """Nearest existing label by token similarity, and overlap of members with existing
    behavioural assignments."""
    dt = set()
    for d in descriptor["distinctive"]:
        dt |= tokens(d["token"].replace(":", " "))
    for c in descriptor["shared_components"]:
        dt |= tokens(c.replace("=", " "))
    best, best_s = None, 0.0
    for lab in labels:
        lt = label_tokens.get(int(lab["id"]), set())
        if not lt or not dt:
            continue
        s = len(dt & lt) / len(dt | lt)
        if s > best_s or (
            s == best_s and best is not None and lab["canonical_key"] < best["canonical_key"]
        ):
            best, best_s = lab, s
    members = [m["entity_id"] for m in cluster["members"]]
    counts: Counter[int] = Counter()
    for m in members:
        counts.update(member_labels.get(m, Counter()).keys())
    overlap_label, overlap_n = counts.most_common(1)[0] if counts else (None, 0)
    overlap = overlap_n / len(members) if members else 0.0
    if best_s >= 0.5:
        rec = "possible_duplicate"
    elif overlap >= 0.5 and overlap_label is not None:
        rec = "possible_subtype"
    else:
        rec = "new_concept"
    return {
        "nearest_label_id": int(best["id"]) if best else None,
        "nearest_label_key": best["canonical_key"] if best else None,
        "nearest_similarity": round(best_s, 3),
        "overlap_label_id": overlap_label,
        "overlap_fraction": round(overlap, 3),
        "recommendation": rec,
        "proposed_parent_id": overlap_label
        if rec == "possible_subtype"
        else (int(best["id"]) if best and best_s >= 0.3 else None),
    }


def cluster_key(chain: str, kind: str, centroid: str) -> str:
    return f"{chain}:{kind}:" + hashlib.sha256(centroid.encode()).hexdigest()[:16]


# --------------------------------------------------------------------------- persistence
def persist_discovery(
    conn: Connection,
    summaries: dict[int, J],
    unknowns: list[J],
    clusters: list[J],
    novelty_model: str,
    *,
    now: str,
    ruleset_hash: str,
) -> J:
    stats: J = {
        "summaries_written": 0,
        "summaries_updated": 0,
        "observations_new": 0,
        "observations_updated": 0,
        "observations_resolved": 0,
        "clusters": 0,
        "candidates_new": 0,
        "candidates_updated": 0,
    }
    # summaries (only informative ones, to stay compact)
    existing = {
        (r[0], int(r[1])): (int(r[2]), r[3])
        for r in conn.execute(
            text(
                "SELECT subject_table, subject_id, id, signature FROM entity_behaviour_summaries"
                " WHERE window_kind='lifetime'"
            )
        )
    }
    for eid, s in summaries.items():
        if not s["informative"]:
            continue
        hit = existing.get(("entities", eid))
        if hit is None:
            conn.execute(
                text(
                    "INSERT INTO entity_behaviour_summaries(subject_id,subject_table,chain,subject_kind,"
                    "window_kind,window_start,feature_version,features_json,signature,coverage_json,"
                    "computed_at,ruleset_hash) VALUES (:s,'entities',:c,:k,'lifetime','',:fv,:f,:sig,:cov,:t,:rh)"
                ),
                {
                    "s": eid,
                    "c": s["chain"],
                    "k": s["kind"],
                    "fv": FEATURE_VERSION,
                    "f": dumps(s["features"]),
                    "sig": s["signature"],
                    "cov": dumps(s["coverage"]),
                    "t": now,
                    "rh": ruleset_hash,
                },
            )
            stats["summaries_written"] += 1
        elif hit[1] != s["signature"]:
            conn.execute(
                text(
                    "UPDATE entity_behaviour_summaries SET signature=:sig, features_json=:f,"
                    " coverage_json=:cov, computed_at=:t, summary_version=summary_version+1 WHERE id=:i"
                ),
                {
                    "sig": s["signature"],
                    "f": dumps(s["features"]),
                    "cov": dumps(s["coverage"]),
                    "t": now,
                    "i": hit[0],
                },
            )
            stats["summaries_updated"] += 1

    # clusters
    cluster_ids: dict[int, int] = {}  # entity -> cluster row id
    live_cluster_keys = set()
    for c in clusters:
        key = cluster_key(c["chain"], c["kind"], c["centroid"])
        live_cluster_keys.add(key)
        mean_nov = statistics.fmean([m["novelty"] for m in c["members"]]) if c["members"] else None
        row = conn.execute(
            text(
                "SELECT id, recurrence, status FROM discovery_unknown_clusters WHERE cluster_key=:k"
            ),
            {"k": key},
        ).first()
        if row is None:
            res = conn.execute(
                text(
                    "INSERT INTO discovery_unknown_clusters(cluster_key,chain,subject_kind,signature_centroid,"
                    "method,size,recurrence,mean_novelty,status,first_seen_at,last_seen_at)"
                    " VALUES (:k,:c,:sk,:sc,:m,:sz,1,:mn,'open',:t,:t)"
                ),
                {
                    "k": key,
                    "c": c["chain"],
                    "sk": c["kind"],
                    "sc": c["centroid"],
                    "m": c["method"],
                    "sz": c["size"],
                    "mn": mean_nov,
                    "t": now,
                },
            )
            cid = int(res.lastrowid or 0)
        else:
            cid = int(row[0])
            conn.execute(
                text(
                    "UPDATE discovery_unknown_clusters SET size=:sz, mean_novelty=:mn, last_seen_at=:t,"
                    " recurrence=recurrence+1 WHERE id=:i"
                ),
                {"sz": c["size"], "mn": mean_nov, "t": now, "i": cid},
            )
        c["id"] = cid
        c["key"] = key
        for m in c["members"]:
            cluster_ids[m["entity_id"]] = cid
    stats["clusters"] = len(clusters)

    # observations
    current: set[tuple[int, str]] = set()
    for u in unknowns:
        current.add((u["entity_id"], u["signature"]))
        row = conn.execute(
            text(
                "SELECT id, status FROM discovery_unknown_observations WHERE chain=:c"
                " AND subject_table='entities' AND subject_id=:s AND signature=:g AND window_kind='lifetime'"
            ),
            {"c": u["chain"], "s": u["entity_id"], "g": u["signature"]},
        ).first()
        params = {
            "n": u["novelty"],
            "nm": novelty_model,
            "r": u["reason"],
            "rj": json.dumps(u["reasons"]),
            "t": now,
            "cl": cluster_ids.get(u["entity_id"]),
        }
        if row is None:
            conn.execute(
                text(
                    "INSERT INTO discovery_unknown_observations(chain,subject_id,subject_table,subject_kind,"
                    "signature,novelty_score,novelty_model,reason,reasons_json,window_kind,observed_at,"
                    "first_seen_at,last_seen_at,occurrences,status,cluster_id) VALUES (:c,:s,'entities',:k,:g,"
                    ":n,:nm,:r,:rj,'lifetime',:t,:t,:t,1,'open',:cl)"
                ),
                {
                    **params,
                    "c": u["chain"],
                    "s": u["entity_id"],
                    "k": u["kind"],
                    "g": u["signature"],
                },
            )
            stats["observations_new"] += 1
        else:
            conn.execute(
                text(
                    "UPDATE discovery_unknown_observations SET novelty_score=:n, novelty_model=:nm,"
                    " reason=:r, reasons_json=:rj, last_seen_at=:t, occurrences=occurrences+1,"
                    " status='open', cluster_id=:cl WHERE id=:i"
                ),
                {**params, "i": row[0]},
            )
            stats["observations_updated"] += 1
    for r in conn.execute(
        text(
            "SELECT id, subject_id, signature FROM discovery_unknown_observations"
            " WHERE status='open' AND subject_table='entities'"
        )
    ).all():
        if (int(r[1]), r[2]) not in current:
            conn.execute(
                text("UPDATE discovery_unknown_observations SET status='resolved' WHERE id=:i"),
                {"i": r[0]},
            )
            stats["observations_resolved"] += 1
    return stats


def propose_candidates(
    conn: Connection,
    clusters: list[J],
    summaries: dict[int, J],
    *,
    now: str,
) -> J:
    stats = {"candidates_new": 0, "candidates_updated": 0, "candidates_skipped_reviewed": 0}
    labels = [
        dict(r)
        for r in conn.execute(
            text(
                "SELECT id, canonical_key, name, description FROM taxonomy_labels"
                " WHERE lifecycle IN ('active','candidate','under_review','draft')"
            )
        ).mappings()
    ]
    label_tokens = {
        int(lb["id"]): tokens(
            f"{lb['name']} {lb['canonical_key'].split('.', 1)[-1]} {lb['description'] or ''}"
        )
        for lb in labels
    }
    population_by_kind: dict[str, list[int]] = defaultdict(list)
    for eid, s in summaries.items():
        population_by_kind[s["kind"]].append(eid)
    # behavioural assignments per entity (for overlap)
    member_labels: dict[int, Counter[int]] = defaultdict(Counter)
    for sid, lid in conn.execute(
        text(
            "SELECT a.subject_id, a.label_id FROM classification_assignments a"
            " JOIN taxonomy_labels l ON l.id=a.label_id"
            " WHERE a.subject_table='entities' AND a.status IN ('active','proposed') AND a.polarity=1"
            " AND l.canonical_key NOT IN :structural"
        ).bindparams(bindparam("structural", expanding=True)),
        {"structural": sorted(STRUCTURAL)},
    ):
        member_labels[int(sid)][int(lid)] += 1

    for c in clusters:
        desc = describe_cluster(c, summaries, population_by_kind)
        cmp_ = compare_with_taxonomy(desc, c, labels, label_tokens, member_labels)
        reasons = Counter(m["reason"] for m in c["members"])
        evidence = {
            "established": False,
            "cluster_key": c["key"],
            "size": c["size"],
            "signatures": c["signatures"][:10],
            "shared_components": desc["shared_components"],
            "distinctive_features": desc["distinctive"],
            "reasons": dict(reasons),
            "mean_novelty": round(statistics.fmean([m["novelty"] for m in c["members"]]), 4),
            "example_entities": [
                {
                    "chain": summaries[m["entity_id"]]["chain"],
                    "ref": summaries[m["entity_id"]]["ref"],
                    "kind": summaries[m["entity_id"]]["kind"],
                }
                for m in sorted(c["members"], key=lambda m: -m["novelty"])[:5]
            ],
            "comparison": {
                k: cmp_[k]
                for k in (
                    "nearest_label_key",
                    "nearest_similarity",
                    "overlap_fraction",
                    "recommendation",
                )
            },
            "note": "Proposed by deterministic unknown discovery. Not an established classification.",
        }
        definition = {
            "criteria": {
                "signature_components_shared": desc["shared_components"],
                "chain": c["chain"],
                "subject_kind": c["kind"],
            },
            "generator": "deterministic",
        }
        uid = "bip:cand:" + hashlib.sha256(c["key"].encode()).hexdigest()[:20]
        pkey = (
            f"unknown.discovered_{c['kind']}_" + hashlib.sha256(c["key"].encode()).hexdigest()[:8]
        )
        row = conn.execute(
            text("SELECT id, status FROM discovery_label_candidates WHERE candidate_uid=:u"),
            {"u": uid},
        ).first()
        vals = {
            "cl": c["id"],
            "pk": pkey,
            "nm": desc["name"][:200],
            "pp": cmp_["proposed_parent_id"],
            "dj": json.dumps(definition, sort_keys=True),
            "nl": cmp_["nearest_label_id"],
            "ns": cmp_["nearest_similarity"],
            "of": cmp_["overlap_fraction"],
            "rc": cmp_["recommendation"],
            "se": c["size"],
            "ej": json.dumps(evidence, sort_keys=True),
            "t": now,
        }
        if row is None:
            conn.execute(
                text(
                    "INSERT INTO discovery_label_candidates(candidate_uid,cluster_id,proposed_key,proposed_name,"
                    "proposed_parent_id,proposed_definition_json,generator,generator_ref,nearest_label_id,"
                    "nearest_similarity,overlap_fraction,recommendation,support_entities,evidence_summary_json,"
                    "status,created_by,created_at,updated_at) VALUES (:u,:cl,:pk,:nm,:pp,:dj,'deterministic',"
                    "'bip.classification.discovery',:nl,:ns,:of,:rc,:se,:ej,'proposed','bip:unknown_discovery',:t,:t)"
                ),
                {**vals, "u": uid},
            )
            conn.execute(
                text(
                    "UPDATE discovery_unknown_clusters SET status='candidate_created' WHERE id=:i"
                ),
                {"i": c["id"]},
            )
            stats["candidates_new"] += 1
        elif row[1] in ("proposed", "under_review", "needs_evidence"):
            conn.execute(
                text(
                    "UPDATE discovery_label_candidates SET proposed_name=:nm, proposed_parent_id=:pp,"
                    " proposed_definition_json=:dj, nearest_label_id=:nl, nearest_similarity=:ns,"
                    " overlap_fraction=:of, recommendation=:rc, support_entities=:se,"
                    " evidence_summary_json=:ej, updated_at=:t WHERE id=:i"
                ),
                {**vals, "i": row[0]},
            )
            stats["candidates_updated"] += 1
        else:
            # approved / merged / rejected candidates are not silently re-proposed
            stats["candidates_skipped_reviewed"] += 1
    return stats


STRUCTURAL = frozenset(
    {
        "code.contract",
        "token.token",
        "venue.liquidity_pool",
        "token.mint_announced",
        "code.solana_program_deployment",
        "token.token_2022_mint",
        "entity.externally_owned_account",
        "code.smart_contract",
        "entity.wallet_account",
        "entity.token_account",
        "code.solana_program",
        "token.token_contract",
        "entity.unknown_account_type",
    }
)


# --------------------------------------------------------------------------- review
def review_candidate(
    conn: Connection,
    candidate_id: int,
    *,
    decision: str,
    reviewer: str,
    note: str,
    evidence: list[J] | None = None,
    merge_into: str | None = None,
) -> J:
    """Human review. approve creates a curated concept; merge records it as a synonym/child of an
    existing concept; reject keeps it as rejected. Mirrors bip.entities.labels review rules."""
    from bip.classification.labels import LabelEngine, iso
    from bip.db.types import utcnow

    if decision not in ("approve", "merge", "reject", "needs_evidence"):
        raise ReviewError("decision must be approve, merge, reject or needs_evidence")
    if not is_human(reviewer):
        raise ReviewError("only a human reviewer may review candidates")
    if len((note or "").strip()) < 10:
        raise ReviewError("a review needs a note of at least 10 characters")
    cand = (
        conn.execute(
            text("SELECT * FROM discovery_label_candidates WHERE id=:i"), {"i": candidate_id}
        )
        .mappings()
        .first()
    )
    if cand is None:
        raise ReviewError("unknown candidate")
    if cand["status"] in ("approved", "merged", "rejected"):
        raise ReviewError(f"candidate already {cand['status']}")
    if (reviewer or "").strip().lower() == str(cand["created_by"]).lower():
        raise ReviewError("the proposer cannot review its own candidate")
    if decision in ("approve", "merge") and not evidence:
        raise ReviewError("approval or merge needs human-checkable evidence")
    now = iso(utcnow())
    engine = LabelEngine(conn)
    promoted = None
    new_status = {
        "approve": "approved",
        "merge": "merged",
        "reject": "rejected",
        "needs_evidence": "needs_evidence",
    }[decision]
    if decision == "approve":
        key = cand["proposed_key"]
        if engine.get(key):
            raise ReviewError("a concept with this key already exists; merge instead")
        parent = None
        if cand["proposed_parent_id"]:
            p = conn.execute(
                text("SELECT canonical_key FROM taxonomy_labels WHERE id=:i"),
                {"i": cand["proposed_parent_id"]},
            ).scalar()
            parent = p
        definition = json.loads(cand["proposed_definition_json"])
        lid, _ = engine.create(
            key=key,
            name=cand["proposed_name"],
            description=note,
            subject_kinds=[definition.get("criteria", {}).get("subject_kind", "wallet")],
            chains=[definition.get("criteria", {}).get("chain", "*")],
            parent_key=parent,
            dimension=None,
            kind="concept",
            sensitive=False,
            origin="discovered",
            curation_status="curated",
            lifecycle="active",
            actor=reviewer,
            now=now,
            definition=definition,
        )
        conn.execute(
            text(
                "INSERT OR IGNORE INTO taxonomy_concept_provenance(label_id,source_kind,source_name,"
                "source_ref,imported_at) VALUES (:l,'discovery_candidate','unknown_discovery',:r,:t)"
            ),
            {"l": lid, "r": cand["candidate_uid"], "t": now},
        )
        promoted = lid
    if decision == "merge":
        target = engine.resolve(merge_into or "")
        if len(target) != 1:
            raise ReviewError("merge target must resolve to exactly one existing concept")
        engine.add_synonym(
            int(target[0]["id"]), str(cand["proposed_name"]), "discovery:merged", now
        )
        promoted = int(target[0]["id"])
    conn.execute(
        text(
            "UPDATE discovery_label_candidates SET status=:s, promoted_label_id=:p, reviewed_at=:t,"
            " updated_at=:t WHERE id=:i"
        ),
        {"s": new_status, "p": promoted, "t": now, "i": candidate_id},
    )
    conn.execute(
        text(
            "INSERT INTO classification_reviews(target_type,target_id,decision,reviewer,note,evidence_json,"
            "reviewed_at) VALUES ('candidate',:i,:d,:r,:n,:e,:t)"
        ),
        {
            "i": candidate_id,
            "d": decision,
            "r": reviewer,
            "n": note,
            "e": json.dumps(evidence or []),
            "t": now,
        },
    )
    return {
        "candidate_id": candidate_id,
        "status": new_status,
        "promoted_label_id": promoted,
        "established": decision == "approve",
        "label_uid": label_uid(cand["proposed_key"]) if decision == "approve" else None,
    }

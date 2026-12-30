"""End-to-end classification refresh: seed taxonomy -> collect evidence -> fuse -> persist
assignments -> behaviour summaries -> unknown discovery -> candidate proposals.

Reads existing BIP tables only; writes only the new classification tables. Local database only.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections import Counter, defaultdict
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Engine

from bip.classification import discovery as disc
from bip.classification.evidence import EntityIndex, collect
from bip.classification.fusion import combined_view, group
from bip.classification.labels import LabelEngine, iso
from bip.classification.store import LabelIndex, SubjectResolver, write_assignments
from bip.classification.summaries import build_summaries
from bip.db.types import utcnow

J = dict[str, Any]

ALGORITHM_VERSION = "1.0.0"


def ruleset_hash() -> str:
    from bip.classification import discovery, evidence, fusion, summaries
    from bip.classification.labels import seed_concepts

    h = hashlib.sha256()
    h.update(ALGORITHM_VERSION.encode())
    h.update(json.dumps(sorted(c.key for c in seed_concepts())).encode())
    h.update(json.dumps(fusion.PRIOR, sort_keys=True).encode())
    h.update(
        f"{discovery.NOVELTY_PERCENTILE}|{discovery.MIN_CLUSTER_SIZE}|{summaries.FEATURE_VERSION}".encode()
    )
    h.update(",".join(f.__name__ for f in evidence.EXTRACTORS).encode())
    return h.hexdigest()[:32]


def current_entity_assignments(conn: Any) -> dict[int, list[J]]:
    out: dict[int, list[J]] = defaultdict(list)
    for r in conn.execute(
        text(
            "SELECT a.*, l.canonical_key FROM classification_assignments a"
            " JOIN taxonomy_labels l ON l.id=a.label_id"
            " WHERE a.subject_table='entities' AND a.status IN ('active','proposed','expired')"
        )
    ).mappings():
        d = dict(r)
        detail = json.loads(d.get("detail_json") or "{}")
        d["support"] = detail.get("support", d["confidence"])
        d["concept_kind"] = "structural" if d["canonical_key"] in disc.STRUCTURAL else "behaviour"
        if d["canonical_key"].startswith("xchain."):
            d["concept_kind"] = "behaviour"
        out[int(d["subject_id"])].append(d)
    return out


def load_excludes(conn: Any) -> dict[int, set[int]]:
    ex: dict[int, set[int]] = defaultdict(set)
    for a, b in conn.execute(
        text(
            "SELECT from_label_id, to_label_id FROM taxonomy_label_relations WHERE relation='excludes'"
        )
    ):
        ex[int(a)].add(int(b))
        ex[int(b)].add(int(a))
    return ex


def disputed_entities(conn: Any) -> set[int]:
    ex = load_excludes(conn)
    by_ent = current_entity_assignments(conn)
    out: set[int] = set()
    for eid, rows in by_ent.items():
        groups: dict[tuple[int, str], list[J]] = defaultdict(list)
        for r in rows:
            if r["status"] != "expired":
                groups[(r["label_id"], r["parameter_digest"])].append(r)
        for g in groups.values():
            if combined_view(g, excludes=ex, subject_rows=rows)["assertion"] == "disputed":
                out.add(eid)
                break
    return out


def refresh(engine: Engine, *, use_isolation_forest: bool = True) -> J:
    t0 = time.perf_counter()
    now = iso(utcnow())
    rh = ruleset_hash()
    stats: J = {"algorithm_version": ALGORITHM_VERSION, "ruleset_hash": rh}
    with engine.begin() as conn:
        run = conn.execute(
            text(
                "INSERT INTO classification_runs(kind,ruleset_hash,started_at,status)"
                " VALUES ('refresh',:r,:t,'running')"
            ),
            {"r": rh, "t": now},
        )
        run_id = int(run.lastrowid or 0)
    try:
        with engine.begin() as conn:
            stats["seed"] = LabelEngine(conn).seed()
            idx = EntityIndex(conn)
            items, counts = collect(conn, idx)
            stats["evidence_items_by_extractor"] = counts
            stats["evidence_items"] = len(items)
            stats["evidence_items_by_class"] = dict(Counter(e.evidence_class for e in items))
            groups = group(items)
            subjects = SubjectResolver(conn, idx, now)
            labels = LabelIndex(conn)
            stats["assignments"] = write_assignments(
                conn, groups, subjects, labels, now=now, ruleset_hash=rh
            )
            stats["subjects_created"] = subjects.created
        t1 = time.perf_counter()
        with engine.begin() as conn:
            idx = EntityIndex(conn)
            summaries = build_summaries(conn, idx)
            by_ent = current_entity_assignments(conn)
            novelty, model = disc.novelty_scores(
                [e for e, s in summaries.items() if s["informative"]],
                summaries,
                use_isolation_forest=use_isolation_forest,
            )
            disputed = disputed_entities(conn)
            unknowns = disc.find_unknowns(summaries, by_ent, novelty, disputed_entities=disputed)
            clusters = disc.cluster_unknowns(unknowns, summaries)
            stats["novelty_model"] = model
            stats["summaries_informative"] = sum(1 for s in summaries.values() if s["informative"])
            stats["unknown_observations"] = len(unknowns)
            stats["unknown_by_reason"] = dict(Counter(u["reason"] for u in unknowns))
            stats["unknown_by_kind"] = dict(Counter(f"{u['chain']}:{u['kind']}" for u in unknowns))
            stats["disputed_entities"] = len(disputed)
            dstats = disc.persist_discovery(
                conn, summaries, unknowns, clusters, model, now=now, ruleset_hash=rh
            )
            cstats = disc.propose_candidates(conn, clusters, summaries, now=now)
            stats["discovery"] = {**dstats, **cstats}
            stats["clusters_found"] = len(clusters)
    except Exception as exc:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "UPDATE classification_runs SET status='failed', finished_at=:t, stats_json=:s WHERE id=:i"
                ),
                {"t": iso(utcnow()), "s": json.dumps({"error": type(exc).__name__}), "i": run_id},
            )
        raise
    stats["seconds_classification"] = round(t1 - t0, 3)
    stats["seconds_total"] = round(time.perf_counter() - t0, 3)
    with engine.begin() as conn:
        stats["table_counts"] = {
            t: int(conn.execute(text(f"SELECT COUNT(*) FROM {t}")).scalar() or 0)  # noqa: S608
            for t in (
                "taxonomy_labels",
                "classification_assignments",
                "classification_subjects",
                "classification_evidence",
                "classification_assignment_sources",
                "entity_behaviour_summaries",
                "discovery_unknown_observations",
                "discovery_unknown_clusters",
                "discovery_label_candidates",
            )
        }
        stats["assignments_by_class"] = {
            r[0]: int(r[1])
            for r in conn.execute(
                text(
                    "SELECT evidence_class, COUNT(*) FROM classification_assignments"
                    " WHERE status IN ('active','proposed','expired') GROUP BY 1"
                )
            )
        }
        stats["assignments_by_status"] = {
            r[0]: int(r[1])
            for r in conn.execute(
                text("SELECT status, COUNT(*) FROM classification_assignments GROUP BY 1")
            )
        }
        stats["qualified_assignments"] = int(
            conn.execute(
                text(
                    "SELECT COUNT(*) FROM classification_assignments WHERE parameter_digest <> ''"
                    " AND status IN ('active','proposed','expired')"
                )
            ).scalar()
            or 0
        )
        stats["concept_counts"] = LabelEngine(conn).counts()
        from bip.classification.queries import chain_coverage

        stats["by_chain"] = chain_coverage(conn)
        stats["assignments_by_chain_and_class"] = {
            f"{r[0]}:{r[1]}": int(r[2])
            for r in conn.execute(
                text(
                    "SELECT chain, evidence_class, COUNT(*) FROM classification_assignments"
                    " WHERE status IN ('active','proposed','expired') GROUP BY 1, 2"
                )
            )
        }
        conn.execute(
            text(
                "UPDATE classification_runs SET status='done', finished_at=:t, stats_json=:s WHERE id=:i"
            ),
            {"t": iso(utcnow()), "s": json.dumps(stats, default=str), "i": run_id},
        )
    stats["run_id"] = run_id
    return stats

"""Persistence of assignments with temporal validity, deduplication and supersession.

* A subject is ``entities.id`` when the entity exists, otherwise a ``classification_subjects`` row.
* Re-observing the same classification with the same evidence only moves ``last_seen_at``.
* A changed confidence (beyond a threshold), status or evidence set closes the old row
  (``superseded``) and inserts a new version; nothing is deleted.
* An assignment whose supporting evidence disappeared from the sources is ``expired``.
"""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection

from bip.classification.chains import normalize_ref
from bip.classification.evidence import EntityIndex, Evidence
from bip.classification.fusion import (
    SUPERSEDE_DELTA,
    AssignmentGroup,
    parameter_digest,
    score_group,
)

J = dict[str, Any]

MAX_EVIDENCE_PER_ASSIGNMENT = 25


class SubjectResolver:
    def __init__(self, conn: Connection, idx: EntityIndex, now: str) -> None:
        self.conn = conn
        self.idx = idx
        self.now = now
        self.cache: dict[tuple[str, str], tuple[str, int]] = {}
        for r in conn.execute(text("SELECT id, chain, ref FROM classification_subjects")):
            self.cache[(r[1], normalize_ref(r[1], r[2]))] = ("classification_subjects", int(r[0]))
        self.created = 0

    def resolve(self, chain: str, ref: str, kind: str) -> tuple[str, int]:
        ref = normalize_ref(chain, ref)
        hit = self.idx.by_ref.get((chain, ref))
        if hit:
            return ("entities", hit[0])
        c = self.cache.get((chain, ref))
        if c:
            return c
        self.conn.execute(
            text(
                "INSERT OR IGNORE INTO classification_subjects(chain,subject_kind,ref,entity_id,created_at)"
                " VALUES (:c,:k,:r,NULL,:t)"
            ),
            {"c": chain, "k": kind or "wallet", "r": ref, "t": self.now},
        )
        sid = self.conn.execute(
            text(
                "SELECT id FROM classification_subjects WHERE chain=:c AND ref=:r ORDER BY id LIMIT 1"
            ),
            {"c": chain, "r": ref},
        ).scalar()
        self.created += 1
        res = ("classification_subjects", int(sid or 0))
        self.cache[(chain, ref)] = res
        return res


class LabelIndex:
    def __init__(self, conn: Connection) -> None:
        self.by_key: dict[str, J] = {}
        for r in conn.execute(
            text(
                "SELECT id, canonical_key, current_version, dimension, domain_id FROM taxonomy_labels"
            )
        ).mappings():
            self.by_key[r["canonical_key"]] = dict(r)
        self.domains = {
            int(r[0]): r[1] for r in conn.execute(text("SELECT id, code FROM taxonomy_domains"))
        }

    def dimension(self, key: str) -> str:
        lab = self.by_key[key]
        return lab["dimension"] or self.domains.get(int(lab["domain_id"]), "entity")


def _same(a: float | None, b: float | None) -> bool:
    if a is None or b is None:
        return a is None and b is None
    return abs(float(a) - float(b)) < SUPERSEDE_DELTA


def write_assignments(
    conn: Connection,
    groups: list[AssignmentGroup],
    subjects: SubjectResolver,
    labels: LabelIndex,
    *,
    now: str,
    ruleset_hash: str,
) -> J:
    stats = {"inserted": 0, "unchanged": 0, "superseded": 0, "expired": 0, "by_class_inserted": {}}
    seen_keys: set[tuple[str, int, int, str, int, str]] = set()
    for g in groups:
        lab = labels.by_key.get(g.concept)
        if lab is None:
            continue
        stable, sid = subjects.resolve(g.chain, g.ref, g.subject_kind)
        lid = int(lab["id"])
        pd = parameter_digest(g.params)
        seen_keys.add((stable, sid, lid, g.evidence_class, g.polarity, pd))
        s = score_group(g)
        status = "expired" if s["expired"] else ("proposed" if s["proposed"] else "active")
        first = s["first_seen"] or now
        last = s["last_seen"] or now
        detail = {
            "support": s["support"],
            "sources": s["sources"],
            "partial_coverage": s["partial_coverage"],
            "items": len(g.items),
        }
        cur = (
            conn.execute(
                text(
                    "SELECT * FROM classification_assignments WHERE subject_table=:st AND subject_id=:si"
                    " AND label_id=:l AND evidence_class=:ec AND polarity=:p AND parameter_digest=:pd"
                    " AND status IN ('active','proposed','expired') ORDER BY id DESC LIMIT 1"
                ),
                {
                    "st": stable,
                    "si": sid,
                    "l": lid,
                    "ec": g.evidence_class,
                    "p": g.polarity,
                    "pd": pd,
                },
            )
            .mappings()
            .first()
        )
        supersedes = None
        if cur is not None:
            if (
                cur["evidence_digest"] == s["evidence_digest"]
                and _same(cur["confidence"], s["confidence"])
                and cur["status"] == status
                and (cur["valid_to"] or None) == (s["valid_to"] or None)
            ):
                conn.execute(
                    text(
                        "UPDATE classification_assignments SET last_seen_at=MAX(last_seen_at,:ls),"
                        " first_seen_at=MIN(first_seen_at,:fs), observation_count=observation_count+1"
                        " WHERE id=:i"
                    ),
                    {"ls": last, "fs": first, "i": cur["id"]},
                )
                _attach(conn, int(cur["id"]), g)
                stats["unchanged"] += 1
                continue
            conn.execute(
                text(
                    "UPDATE classification_assignments SET status='superseded', superseded_at=:t,"
                    " valid_to=COALESCE(valid_to,:t) WHERE id=:i"
                ),
                {"t": now, "i": cur["id"]},
            )
            supersedes = int(cur["id"])
            stats["superseded"] += 1
            first = min(first, cur["first_seen_at"])
        vf = first
        clash = conn.execute(
            text(
                "SELECT 1 FROM classification_assignments WHERE subject_table=:st AND subject_id=:si"
                " AND label_id=:l AND evidence_class=:ec AND polarity=:p AND parameter_digest=:pd"
                " AND valid_from=:vf"
            ),
            {
                "st": stable,
                "si": sid,
                "l": lid,
                "ec": g.evidence_class,
                "p": g.polarity,
                "pd": pd,
                "vf": vf,
            },
        ).first()
        if clash:
            vf = now  # system time keeps the uniqueness key distinct for a new version
        res = conn.execute(
            text(
                "INSERT INTO classification_assignments(subject_id,subject_table,label_id,label_version,"
                "chain,dimension,polarity,confidence,confidence_kind,evidence_class,assertion,status,"
                "review_status,valid_from,valid_to,first_seen_at,last_seen_at,recorded_at,ruleset_hash,"
                "model_ref,evidence_digest,supersedes_id,parameter_digest,observation_count,detail_json)"
                " VALUES (:si,:st,:l,:lv,:c,:dim,:p,:conf,:ck,:ec,:as,:status,'unreviewed',:vf,:vt,:fs,:ls,"
                ":t,:rh,:mr,:ed,:sup,:pd,1,:dj)"
            ),
            {
                "si": sid,
                "st": stable,
                "l": lid,
                "lv": int(lab["current_version"]),
                "c": g.chain,
                "dim": labels.dimension(g.concept),
                "p": g.polarity,
                "conf": s["confidence"],
                "ck": s["confidence_kind"],
                "ec": g.evidence_class,
                "as": s["assertion"],
                "status": status,
                "vf": vf,
                "vt": s["valid_to"],
                "fs": first,
                "ls": last,
                "t": now,
                "rh": ruleset_hash,
                "mr": s["model_ref"],
                "ed": s["evidence_digest"],
                "sup": supersedes,
                "pd": pd,
                "dj": json.dumps(detail, sort_keys=True),
            },
        )
        aid = int(res.lastrowid or 0)
        for pos, (pname, rchain, rkind, rval) in enumerate(g.params):
            ent = subjects.idx.by_ref.get((rchain, normalize_ref(rchain, rval)))
            conn.execute(
                text(
                    "INSERT OR IGNORE INTO classification_assignment_parameters"
                    "(assignment_id,position,param_name,ref_chain,ref_kind,ref_value,entity_id)"
                    " VALUES (:a,:p,:n,:c,:k,:v,:e)"
                ),
                {
                    "a": aid,
                    "p": pos,
                    "n": pname,
                    "c": rchain,
                    "k": rkind,
                    "v": rval,
                    "e": ent[0] if ent else None,
                },
            )
        _attach(conn, aid, g)
        stats["inserted"] += 1
        bc = stats["by_class_inserted"]
        bc[g.evidence_class] = bc.get(g.evidence_class, 0) + 1

    # assignments no longer supported by any source record expire (history kept)
    for r in conn.execute(
        text(
            "SELECT id, subject_table, subject_id, label_id, evidence_class, polarity, parameter_digest"
            " FROM classification_assignments WHERE status IN ('active','proposed')"
        )
    ).all():
        k = (r[1], int(r[2]), int(r[3]), r[4], int(r[5]), r[6])
        if k not in seen_keys:
            conn.execute(
                text(
                    "UPDATE classification_assignments SET status='expired', valid_to=:t WHERE id=:i"
                ),
                {"t": now, "i": r[0]},
            )
            stats["expired"] += 1
    return stats


def _attach(conn: Connection, aid: int, g: AssignmentGroup) -> None:
    for e in g.items:
        conn.execute(
            text(
                "INSERT OR IGNORE INTO classification_assignment_sources(assignment_id,source_kind,"
                "source_name,source_table,source_row_id,external_ref,observed_at)"
                " VALUES (:a,:k,:n,:t,:r,:x,:o)"
            ),
            {
                "a": aid,
                "k": e.source_kind,
                "n": e.source_name,
                "t": e.source_table,
                "r": e.source_row_id,
                "x": e.external_ref,
                "o": e.observed_at,
            },
        )
    n = int(
        conn.execute(
            text("SELECT COUNT(*) FROM classification_evidence WHERE assignment_id=:a"), {"a": aid}
        ).scalar()
        or 0
    )
    for e in g.items:
        for kind, ref, det in e.evidence:
            if n >= MAX_EVIDENCE_PER_ASSIGNMENT:
                return
            res = conn.execute(
                text(
                    "INSERT OR IGNORE INTO classification_evidence(assignment_id,evidence_kind,chain,ref,"
                    "detail_json) VALUES (:a,:k,:c,:r,:d)"
                ),
                {
                    "a": aid,
                    "k": kind,
                    "c": e.chain,
                    "r": ref[:200],
                    "d": json.dumps({"note": det}) if det else None,
                },
            )
            n += res.rowcount or 0


def evidence_items_signature(items: list[Evidence]) -> int:
    return len(items)

"""Scoring and fusion: evidence items -> assignments, one row per evidence class.

Design (proposal section 10):

* Evidence of different classes is never merged into one row. The same subject/concept can
  have an ``external_claim`` row next to an ``onchain_observed`` row; the *combined view* is
  computed at read time with explicit rules and reported beside them.
* Within one evidence class, independent sources combine with noisy-OR, taking the strongest
  item per source name so repeated observations from one source do not multiply.
* Deterministic rule matches keep ``confidence = NULL`` (``confidence_kind='rule_based'``),
  as ``bip.ml.rules`` never presents unmeasured precision as confidence. The combined view
  still reports a heuristic ``support_score`` for ranking.
* External claims can never produce ``confirmed``, and never raise the on-chain support.
* Uncalibrated ML scores are capped; ML alone is always ``inferred``.
* Partial coverage lowers confidence.
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from bip.classification.evidence import Evidence

J = dict[str, Any]

FUSION_VERSION = "1.0.0"

PRIOR = {
    "onchain_observed": 0.90,
    "human_reviewed": 0.95,
    "bip_derived": 0.60,
    "statistical": 0.55,
    "ml_prediction": 0.50,
    "external_claim": 0.40,
}
# Support weight used only by the combined view (ranking), including for rule matches.
SUPPORT = {
    "onchain_observed": 0.90,
    "human_reviewed": 0.95,
    "bip_derived": 0.70,
    "statistical": 0.55,
    "ml_prediction": 0.50,
    "external_claim": 0.40,
}
UNCALIBRATED_ML_CAP = 0.70
PARTIAL_COVERAGE_FACTOR = 0.85
SUPERSEDE_DELTA = 0.05

INTERNAL = ("onchain_observed", "bip_derived", "statistical", "human_reviewed")


def parameter_digest(params: tuple[tuple[str, str, str, str], ...]) -> str:
    if not params:
        return ""
    payload = json.dumps(sorted([list(p) for p in params]), separators=(",", ":"))
    return hashlib.sha256(payload.encode()).hexdigest()


def noisy_or(values: list[float]) -> float:
    p = 1.0
    for v in values:
        p *= 1.0 - max(0.0, min(1.0, v))
    return 1.0 - p


def item_confidence(e: Evidence) -> float | None:
    """Confidence of one evidence item, or None for deterministic rule matches."""
    if e.rule_based and e.evidence_class in ("onchain_observed", "bip_derived"):
        return None
    if e.evidence_class == "ml_prediction":
        c = e.strength if e.strength is not None else PRIOR["ml_prediction"]
        return c if e.calibrated else min(c, UNCALIBRATED_ML_CAP)
    if e.evidence_class == "statistical":
        return e.strength if e.strength is not None else PRIOR["statistical"]
    if e.evidence_class in ("bip_derived", "external_claim", "human_reviewed"):
        return e.strength if e.strength is not None else PRIOR[e.evidence_class]
    return PRIOR.get(e.evidence_class, 0.5)


def item_support(e: Evidence) -> float:
    """Heuristic support used only in the combined view."""
    if e.rule_based and e.evidence_class in ("onchain_observed", "bip_derived"):
        return SUPPORT[e.evidence_class]
    c = item_confidence(e)
    base = SUPPORT[e.evidence_class]
    return min(c, base) if e.evidence_class == "external_claim" else (c if c is not None else base)


@dataclass
class AssignmentGroup:
    chain: str
    ref: str
    subject_kind: str
    concept: str
    evidence_class: str
    polarity: int
    params: tuple[tuple[str, str, str, str], ...]
    items: list[Evidence] = field(default_factory=list)

    @property
    def key(self) -> tuple[str, str, str, str, int, str]:
        return (
            self.chain,
            self.ref,
            self.concept,
            self.evidence_class,
            self.polarity,
            parameter_digest(self.params),
        )


def group(items: list[Evidence]) -> list[AssignmentGroup]:
    groups: dict[tuple[str, str, str, str, int, str], AssignmentGroup] = {}
    for e in items:
        k = (e.chain, e.ref, e.concept, e.evidence_class, e.polarity, parameter_digest(e.params))
        g = groups.get(k)
        if g is None:
            g = groups[k] = AssignmentGroup(
                e.chain, e.ref, e.subject_kind, e.concept, e.evidence_class, e.polarity, e.params
            )
        g.items.append(e)
    return list(groups.values())


def score_group(g: AssignmentGroup) -> J:
    """Fuse the items of one (subject, concept, evidence class, polarity, params) group."""
    per_source: dict[str, float] = {}
    rule_only = True
    partial = False
    calibrated = False
    for e in g.items:
        c = item_confidence(e)
        partial = partial or e.partial_coverage
        calibrated = calibrated or e.calibrated
        if c is None:
            continue
        rule_only = False
        per_source[e.source_name] = max(per_source.get(e.source_name, 0.0), c)
    conf: float | None
    if rule_only:
        conf, kind = None, "rule_based"
    else:
        conf = noisy_or(list(per_source.values()))
        if partial:
            conf *= PARTIAL_COVERAGE_FACTOR
        conf = round(conf, 4)
        kind = {
            "external_claim": "external_claim",
            "human_reviewed": "human",
            "ml_prediction": "calibrated" if calibrated else "heuristic",
        }.get(g.evidence_class, "heuristic")
    support_by_source: dict[str, float] = {}
    for e in g.items:
        support_by_source[e.source_name] = max(
            support_by_source.get(e.source_name, 0.0), item_support(e)
        )
    support = noisy_or(list(support_by_source.values())) * (
        PARTIAL_COVERAGE_FACTOR if partial else 1
    )
    times = sorted(e.observed_at for e in g.items if e.observed_at)
    valid_tos = [e.valid_to for e in g.items]
    all_closed = all(v is not None for v in valid_tos)
    assertion = {
        "onchain_observed": "observed",
        "human_reviewed": "confirmed",
        "external_claim": "claimed",
    }.get(g.evidence_class, "inferred")
    if g.evidence_class == "human_reviewed" and any(e.detail.get("proposed") for e in g.items):
        assertion = "claimed"
    if g.polarity == 0 and g.evidence_class != "human_reviewed":
        assertion = "observed" if g.evidence_class == "onchain_observed" else assertion
    digest_src = sorted(
        f"{e.source_table}:{e.source_row_id}:{e.source_name}" for e in g.items
    ) + sorted({f"{k}:{r}" for e in g.items for k, r, _ in e.evidence})
    return {
        "confidence": conf,
        "confidence_kind": kind,
        "support": round(support, 4),
        "assertion": assertion,
        "first_seen": times[0] if times else None,
        "last_seen": times[-1] if times else None,
        "valid_to": max(v for v in valid_tos if v is not None) if all_closed else None,
        "expired": all_closed,
        "partial_coverage": partial,
        "sources": sorted({e.source_name for e in g.items}),
        "model_ref": next((e.model_ref for e in g.items if e.model_ref), None),
        "evidence_digest": hashlib.sha256("|".join(digest_src).encode()).hexdigest(),
        "proposed": g.evidence_class == "human_reviewed"
        and all(e.detail.get("proposed") for e in g.items),
    }


def combined_view(
    rows: list[J],
    *,
    excludes: dict[int, set[int]] | None = None,
    subject_rows: list[J] | None = None,
) -> J:
    """Combine the per-evidence-class rows of one subject/concept into an explicit view.

    ``rows`` are current assignment rows for the same subject, concept and parameter binding.
    ``subject_rows`` are all current rows of the subject (to detect ``excludes`` conflicts).
    """
    pos = [r for r in rows if r["polarity"] == 1 and r["status"] in ("active", "proposed")]
    neg = [r for r in rows if r["polarity"] == 0 and r["status"] in ("active", "proposed")]
    by_class: dict[str, list[J]] = defaultdict(list)
    for r in pos:
        by_class[r["evidence_class"]].append(r)
    support_by_class: dict[str, float] = {}
    for cls, rs in by_class.items():
        vals = []
        for r in rs:
            d = json.loads(r.get("detail_json") or "{}")
            vals.append(float(d.get("support", r["confidence"] or 0.0)))
        support_by_class[cls] = noisy_or(vals)
    internal_support = noisy_or([support_by_class[c] for c in INTERNAL if c in support_by_class])
    external_support = support_by_class.get("external_claim", 0.0)
    ml_support = support_by_class.get("ml_prediction", 0.0)

    disputed_reasons: list[str] = []
    strong_neg = [r for r in neg if r["evidence_class"] in ("onchain_observed", "human_reviewed")]
    if strong_neg and pos:
        disputed_reasons.append("confirmed negative conflicts with positive evidence")
    if excludes and subject_rows is not None and rows:
        lid = rows[0]["label_id"]
        others = {
            r["label_id"]
            for r in subject_rows
            if r["polarity"] == 1
            and r["status"] in ("active", "proposed")
            and r["evidence_class"] in INTERNAL
        }
        conflict = excludes.get(lid, set()) & others
        if conflict and any(r["evidence_class"] in INTERNAL for r in pos):
            disputed_reasons.append("an excluding concept is also assigned")

    has_verified = "onchain_observed" in by_class
    has_human = any(r["assertion"] == "confirmed" for r in by_class.get("human_reviewed", []))
    has_bip = "bip_derived" in by_class or "statistical" in by_class
    has_ml = "ml_prediction" in by_class
    has_ext = "external_claim" in by_class

    if disputed_reasons:
        assertion = "disputed"
    elif has_verified or has_human:
        assertion = "confirmed"
    elif has_ext and (has_bip or has_ml) and not strong_neg:
        assertion = "corroborated"
    elif has_ext and not (has_bip or has_ml):
        assertion = "claimed_only"
    elif has_bip or has_ml:
        assertion = "inferred"
    elif neg:
        assertion = "confirmed_negative" if strong_neg else "negative_inferred"
    else:
        assertion = "none"

    if assertion in ("confirmed",):
        score = max(internal_support, 0.0)
        if has_bip or has_ml:
            score = noisy_or(
                [
                    score,
                    0.5
                    * noisy_or(
                        [
                            s
                            for c, s in support_by_class.items()
                            if c in ("bip_derived", "statistical", "ml_prediction")
                        ]
                    ),
                ]
            )
    elif assertion == "corroborated":
        score = noisy_or(
            [
                noisy_or([s for c, s in support_by_class.items() if c != "external_claim"]),
                0.5 * external_support,
            ]
        )
    elif assertion == "claimed_only":
        score = external_support  # stays a claim; capped by the external prior
    elif assertion == "disputed":
        score = 0.5 * noisy_or([internal_support, ml_support, external_support])
    else:
        score = noisy_or([internal_support, ml_support])
    return {
        "assertion": assertion,
        "support_score": round(score, 4),
        "support_score_kind": "heuristic",
        "evidence_classes": sorted(by_class),
        "negative_evidence_classes": sorted({r["evidence_class"] for r in neg}),
        "external_claims_present": has_ext,
        "ml_prediction_present": has_ml,
        "established": assertion == "confirmed",
        "disputed_reasons": disputed_reasons,
        "rule": (
            "confirmed = on-chain observed or human reviewed; corroborated = external claim plus "
            "independent BIP/ML support; claimed_only = external only; inferred = BIP/ML only; "
            "disputed = conflicting sources. External claims never make a label confirmed."
        ),
    }

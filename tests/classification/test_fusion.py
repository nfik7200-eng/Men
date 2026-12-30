"""Scoring / fusion rules."""

from __future__ import annotations

from bip.classification.evidence import Evidence
from bip.classification.fusion import (
    UNCALIBRATED_ML_CAP,
    AssignmentGroup,
    combined_view,
    item_confidence,
    noisy_or,
    score_group,
)


def ev(cls: str, source: str = "s1", strength: float | None = None, **kw: object) -> Evidence:
    return Evidence(
        chain="ethereum",
        ref="0x1",
        subject_kind="wallet",
        concept="venue.exchange_hot_wallet",
        evidence_class=cls,
        source_kind="x",
        source_name=source,
        source_table="t",
        source_row_id=1,
        observed_at="2026-12-01T00:00:00+00:00",
        strength=strength,
        **kw,  # type: ignore[arg-type]
    )


def grp(cls: str, items: list[Evidence], polarity: int = 1) -> AssignmentGroup:
    return AssignmentGroup(
        "ethereum", "0x1", "wallet", "venue.exchange_hot_wallet", cls, polarity, (), items
    )


def row(
    cls: str,
    support: float,
    polarity: int = 1,
    assertion: str = "inferred",
    label_id: int = 1,
    status: str = "active",
) -> dict[str, object]:
    return {
        "evidence_class": cls,
        "polarity": polarity,
        "status": status,
        "assertion": assertion,
        "label_id": label_id,
        "confidence": support,
        "detail_json": f'{{"support": {support}}}',
    }


def test_rule_based_matches_have_no_confidence() -> None:
    s = score_group(grp("bip_derived", [ev("bip_derived", rule_based=True)]))
    assert s["confidence"] is None and s["confidence_kind"] == "rule_based"
    assert s["support"] > 0  # ranking support still available in the combined view


def test_independent_sources_increase_confidence_monotonically() -> None:
    one = score_group(grp("statistical", [ev("statistical", "d1", 0.5)]))
    two = score_group(
        grp("statistical", [ev("statistical", "d1", 0.5), ev("statistical", "d2", 0.5)])
    )
    same = score_group(
        grp("statistical", [ev("statistical", "d1", 0.5), ev("statistical", "d1", 0.5)])
    )
    assert one["confidence"] < two["confidence"]
    assert same["confidence"] == one["confidence"]  # same source does not multiply
    assert noisy_or([0.5, 0.5]) == 0.75


def test_uncalibrated_ml_is_capped_and_partial_coverage_lowers_confidence() -> None:
    assert (
        item_confidence(ev("ml_prediction", strength=0.95, calibrated=False)) == UNCALIBRATED_ML_CAP
    )
    assert item_confidence(ev("ml_prediction", strength=0.95, calibrated=True)) == 0.95
    full = score_group(grp("ml_prediction", [ev("ml_prediction", strength=0.6)]))
    part = score_group(
        grp("ml_prediction", [ev("ml_prediction", strength=0.6, partial_coverage=True)])
    )
    assert part["confidence"] < full["confidence"]


def test_external_claims_never_confirm() -> None:
    cv = combined_view([row("external_claim", 0.4, assertion="claimed")])
    assert cv["assertion"] == "claimed_only" and cv["established"] is False
    many = combined_view([row("external_claim", 0.4), row("external_claim", 0.4)])
    assert many["assertion"] == "claimed_only" and many["established"] is False


def test_claim_plus_independent_support_is_corroborated_not_confirmed() -> None:
    cv = combined_view([row("external_claim", 0.4), row("bip_derived", 0.6)])
    assert cv["assertion"] == "corroborated" and cv["established"] is False
    ml = combined_view([row("ml_prediction", 0.6)])
    assert ml["assertion"] == "inferred" and ml["established"] is False


def test_onchain_or_human_review_confirms_and_claims_do_not_change_that() -> None:
    cv = combined_view([row("onchain_observed", 0.9, assertion="observed")])
    assert cv["assertion"] == "confirmed" and cv["established"] is True
    both = combined_view([row("onchain_observed", 0.9), row("external_claim", 0.4)])
    assert both["assertion"] == "confirmed" and both["external_claims_present"] is True


def test_conflicts_are_disputed_not_silently_resolved() -> None:
    cv = combined_view([row("bip_derived", 0.6), row("onchain_observed", 0.9, polarity=0)])
    assert cv["assertion"] == "disputed" and cv["disputed_reasons"]
    excl = combined_view(
        [row("onchain_observed", 0.9, label_id=1)],
        excludes={1: {2}},
        subject_rows=[
            row("onchain_observed", 0.9, label_id=1),
            row("onchain_observed", 0.9, label_id=2),
        ],
    )
    assert excl["assertion"] == "disputed"


def test_external_support_is_capped_by_its_prior() -> None:
    cv = combined_view([row("external_claim", 0.4)])
    assert cv["support_score"] <= 0.4 + 1e-9

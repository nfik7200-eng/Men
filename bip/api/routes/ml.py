"""ML wallet classification: classify, history, model registry, training, labels, features.

Classification runs locally on stored observations (no network, no LLM). Training happens
only on explicit request: on reviewed real labels (with an honest data gate), or on the
synthetic dataset when ``BIP_ML__ALLOW_SYNTHETIC_TRAINING`` is enabled. Synthetic models are
always marked ``experimental_synthetic``.
"""

from __future__ import annotations

import json
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Path, Query, Request
from pydantic import Field

from bip.api.deps import Context, WritableContext
from bip.api.errors import error_response
from bip.api.routes.chains import _require_chain  # pyright: ignore[reportPrivateUsage]
from bip.api.schemas import Body
from bip.contracts.blockchain import KNOWN_CHAINS
from bip.contracts.blockchain import ChainId as ChainName
from bip.ml import continuous, runtime, taxonomy
from bip.ml.drift import drift_report
from bip.ml.features import DESCRIPTIONS, FEATURE_NAMES, FEATURE_VERSION
from bip.ml.labels import LabelIn, ReviewIn

router = APIRouter(prefix="/ml", tags=["ml"])
J = dict[str, Any]
ChainP = Annotated[str, Path(min_length=1, max_length=32)]
AddressP = Annotated[str, Path(min_length=1, max_length=100)]
Limit = Annotated[int, Query(ge=1, le=100)]
Offset = Annotated[int, Query(ge=0, le=100_000)]


@router.get("/taxonomy")
def get_taxonomy(ctx: Context) -> J:
    return {
        "version": taxonomy.TAXONOMY_VERSION,
        "labels": [
            {
                "id": x.id,
                "dimension": x.dimension,
                "chains": list(x.chains),
                "description": x.description,
                "rule_detectable": x.rule_detectable,
                "sensitive": x.sensitive,
            }
            for x in taxonomy.ALL
        ],
        "features": {
            "version": FEATURE_VERSION,
            "names": [{"name": n, "description": DESCRIPTIONS[n]} for n in FEATURE_NAMES],
        },
        "statuses": {
            "high_confidence": "Calibrated score ≥ a threshold validated at ≥ the high "
            "precision target on held-out data.",
            "moderate_confidence": "Calibrated score ≥ a threshold validated at the moderate "
            "precision target.",
            "low_confidence": "Score ≥ 0.5 without a validated threshold.",
            "rule_based": "Deterministic rule over stored evidence (precision not measured).",
            "insufficient_evidence": "Too little observed activity to classify.",
        },
    }


@router.post("/classify/{chain}/{address}", status_code=201)
def classify(ctx: WritableContext, chain: ChainP, address: AddressP) -> J:
    _require_chain(ctx, chain)
    return ctx.classifier.classify(chain, address)


@router.get("/classifications/{chain}/{address}")
def classification_history(ctx: Context, chain: ChainP, address: AddressP, limit: Limit = 20) -> J:
    _require_chain(ctx, chain)
    items = ctx.classifier.history(chain, address, limit)
    return {"items": items, "total": len(items), "limit": limit}


@router.get("/classifications/{classification_id}")
def get_classification(
    ctx: Context, classification_id: Annotated[str, Path(pattern=r"^[0-9a-f\-]{36}$")]
) -> J:
    return ctx.classifier.get(classification_id)


@router.get("/features/{chain}/{address}")
def wallet_features(ctx: Context, chain: ChainP, address: AddressP) -> Any:
    _require_chain(ctx, chain)
    fv = ctx.classifier.latest_features(chain, address)
    if fv is None:
        return error_response(404, "not_found", "no feature snapshot yet; classify the wallet")
    return fv


@router.get("/models")
def list_models(ctx: Context) -> J:
    rt = runtime.ml_runtime()
    return {
        "items": ctx.classifier.models(),
        "active": {c: ctx.classifier.active_model(c) for c in KNOWN_CHAINS},
        "runtime": {"available": rt.available, "missing": list(rt.missing)},
    }


@router.get("/continuous")
def continuous_training(ctx: Context) -> J:
    """Controlled continuous retraining: the switch, the promotion gate and the last decision per
    model kind and chain (read from local bookkeeping; nothing is trained here)."""
    cfg = ctx.settings.ml
    items: list[J] = []
    for kind in (continuous.WALLET, continuous.RANKING):
        for chain in ctx.settings.enabled_chains:
            item: J = {"kind": kind, "chain": chain, "last_decision": None, "error": None}
            raw = ctx.repo.get_meta(continuous.decision_key(chain, kind))
            if raw is not None:
                try:
                    item["last_decision"] = json.loads(raw)
                except ValueError:
                    item["error"] = "stored decision is unreadable"
            count = ctx.repo.get_meta(continuous.examples_key(chain, kind))
            item["examples_at_last_decision"] = int(count) if count and count.isdigit() else None
            items.append(item)
    return {
        "enabled": cfg.continuous_training_enabled,
        "interval_hours": cfg.continuous_interval_hours,
        "min_new_examples": cfg.continuous_min_new_examples,
        "promotion_brier_tolerance": cfg.promotion_brier_tolerance,
        "evidence_class": "statistical_signal",
        "items": items,
    }


@router.get("/models/{name}/{version}")
def get_model(
    ctx: Context,
    name: Annotated[str, Path(pattern=r"^[a-z0-9\-]{3,64}$")],
    version: Annotated[str, Path(pattern=r"^[0-9][0-9.]{0,31}$")],
) -> J:
    return ctx.classifier.model(name, version)


@router.get("/models/{name}/{version}/drift")
def model_drift(
    ctx: Context,
    name: Annotated[str, Path(pattern=r"^[a-z0-9\-]{3,64}$")],
    version: Annotated[str, Path(pattern=r"^[0-9][0-9.]{0,31}$")],
) -> J:
    """Feature drift since the model was registered. Not an accuracy measure (see caveats)."""
    return drift_report(ctx.repo, name, version)


@router.get("/training-runs")
def training_runs(ctx: Context, limit: Limit = 20) -> J:
    return {"items": ctx.classifier.training_runs(limit)}


class TrainBody(Body):
    chain: ChainName
    source: Literal["stored_labels", "synthetic"] = "stored_labels"
    seed: Annotated[int, Field(ge=0, le=2**31)] = 7


@router.post("/training-runs", status_code=201)
def start_training(ctx: WritableContext, body: TrainBody) -> Any:
    """Train synchronously (small CPU models). One training run at a time."""
    if not ctx.train_lock.acquire(blocking=False):
        return error_response(409, "training_busy", "A training run is in progress.")
    try:
        return ctx.trainer.train(body.chain, body.source, seed=body.seed)
    finally:
        ctx.train_lock.release()


class LabelImport(Body):
    labels: Annotated[list[LabelIn], Field(min_length=1, max_length=5000)]


@router.post("/labels", status_code=201)
def import_labels(ctx: WritableContext, body: LabelImport) -> Any:
    if len(body.labels) > ctx.settings.ml.max_label_import:
        return error_response(422, "invalid_input", "too many labels in one import")
    return ctx.labels.add(body.labels)


@router.get("/labels")
def list_labels(
    ctx: Context,
    limit: Limit = 50,
    offset: Offset = 0,
    chain: Annotated[str | None, Query(max_length=32)] = None,
) -> J:
    items, total = ctx.labels.list(chain=chain, data_kind=None, limit=limit, offset=offset)
    return {
        "items": items,
        "total": total,
        "limit": limit,
        "offset": offset,
        "counts": ctx.labels.counts(),
    }


@router.post("/labels/{label_id}/reviews", status_code=201)
def review_label(
    ctx: WritableContext, label_id: Annotated[int, Path(ge=1, le=2**53)], body: ReviewIn
) -> J:
    return ctx.labels.review(label_id, body)


# ----------------------------------------------------------------------------- candidate ranking


@router.get("/signal-ranking")
def signal_ranking_status(ctx: Context) -> dict[str, Any]:
    """Candidate-ranking status: snapshots, verified label counts per chain against the
    supervised gate, and the last evaluation. Scores rank candidates; a person decides."""
    return ctx.ranking.status()


@router.post("/signal-ranking/evaluate", status_code=201)
def signal_ranking_evaluate(ctx: WritableContext, request: Request) -> Any:
    """Evaluate the rule baseline, the unsupervised score and (when the gate allows) a supervised
    ranker against human ground truth, and store the run. Local data only; bounded by
    ``ml.ranking_max_snapshots``; never changes a candidate or its review."""
    if not ctx.analysis_lock.acquire(blocking=False):
        return error_response(409, "analysis_busy", "Another analysis is running. Try again.")
    try:
        user = request.scope.get("state", {}).get("user")
        return ctx.ranking.evaluate(str(user.username) if user is not None else "local")
    finally:
        ctx.analysis_lock.release()


@router.get("/signal-ranking/runs")
def signal_ranking_runs(
    ctx: Context, limit: Annotated[int, Query(ge=1, le=100)] = 20
) -> dict[str, Any]:
    return {"items": ctx.ranking.runs(limit)}


@router.get("/signal-ranking/runs/{run_id}")
def signal_ranking_run(ctx: Context, run_id: Annotated[int, Path(ge=1)]) -> dict[str, Any]:
    return ctx.ranking.run(run_id)


# ------------------------------------------------------------------ Live Categorizer & Retraining


def _live_pipeline(ctx: Context):
    from bip.ml.live_classifier import LiveRetrainingPipeline

    return LiveRetrainingPipeline(ctx.settings.resolved_data_root / "ml" / "live_models")


class LiveFeedbackBody(Body):
    chain: str
    address: str
    category: str
    features: dict[str, float | None]
    actor: str = "operator"


@router.get("/live/status")
def live_ml_status(ctx: Context) -> dict[str, Any]:
    return _live_pipeline(ctx).status()


@router.post("/live/feedback")
def live_ml_feedback(body: LiveFeedbackBody, ctx: Context) -> dict[str, Any]:
    from bip.ml.live_classifier import TrainingFeedback

    item = TrainingFeedback(
        chain=body.chain,
        address=body.address,
        category=body.category,
        features=body.features,
        actor=body.actor,
    )
    return _live_pipeline(ctx).record_feedback(item)


@router.post("/live/retrain")
def live_ml_retrain(ctx: Context) -> dict[str, Any]:
    return _live_pipeline(ctx).retrain().to_dict()


@router.post("/live/rollback")
def live_ml_rollback(ctx: Context) -> dict[str, Any]:
    return _live_pipeline(ctx).rollback()


@router.get("/unseen/roles")
def unseen_ml_roles(ctx: Context) -> J:
    """Return the documented role catalog for Men/BIP's 5-role Unseen ML Intelligence Suite."""
    from bip.ml.unseen_trainer import MODEL_ROLES, SUITE_VERSION
    from bip.sources.bigquery_public import bigquery_public_status

    return {
        "suite_version": SUITE_VERSION,
        "roles": MODEL_ROLES,
        "bigquery_public": bigquery_public_status(ctx.settings),
    }


@router.get("/unseen/evaluations")
def unseen_ml_evaluations(ctx: Context, limit: Limit = 20) -> J:
    """Return persisted strict unseen-entity & temporal holdout ML evaluation reports."""
    from bip.ml.unseen_trainer import UnseenMLSuite

    suite = UnseenMLSuite(ctx.repo, ctx.settings)
    return {"evaluations": suite.latest_evaluations(limit=limit)}


@router.post("/unseen/train")
def unseen_ml_train(ctx: WritableContext, chain: str = Query(default="ethereum")) -> J:
    """Run the 5-role Unseen ML Intelligence Suite on persisted RPC + non-RPC data."""
    from bip.ml.unseen_trainer import UnseenMLSuite

    suite = UnseenMLSuite(ctx.repo, ctx.settings)
    return suite.train_all(chain=chain)

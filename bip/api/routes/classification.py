"""Classification and unknown-discovery API (additive, prefix ``/api/v1/classification``).

GETs read the new classification tables only. ``POST /classification/refresh`` recomputes them
from stored data (local database only). Review endpoints require a human reviewer and follow the
rules of ``bip.entities.labels``: a note, human-checkable evidence, and no self-approval.
Discovery candidates are always returned with ``established: false`` until approved.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Path, Query, Request
from pydantic import BaseModel, Field

from bip.api.deps import Context, WritableContext
from bip.api.errors import error_response
from bip.classification import queries
from bip.classification.chains import known_chains
from bip.classification.discovery import review_candidate
from bip.classification.labels import LabelEngine, ReviewError
from bip.classification.pipeline import refresh

router = APIRouter(prefix="/classification", tags=["classification"])
J = dict[str, Any]

Limit = Annotated[int, Query(ge=1, le=500)]
Offset = Annotated[int, Query(ge=0)]
Term = Annotated[str, Path(min_length=1, max_length=200)]
ChainP = Annotated[str, Path(min_length=1, max_length=32)]
RefP = Annotated[str, Path(min_length=1, max_length=200)]


def _author(request: Request) -> str:
    user = request.scope.get("state", {}).get("user")
    return str(user.username) if user is not None else "local"


def _tables_ready(conn: Any) -> bool:
    from sqlalchemy import text

    return (
        conn.execute(
            text("SELECT 1 FROM sqlite_master WHERE type='table' AND name='taxonomy_labels'")
        ).first()
        is not None
    )


NOT_READY = (503, "classification_unavailable", "Classification tables are not available.")


def _bad_chain(chain: str | None) -> Any | None:
    """Reject chain filters that are not in the chain registry (KNOWN_CHAINS)."""
    if chain is None or chain in known_chains():
        return None
    return error_response(
        422,
        "unknown_chain",
        f"unknown chain {chain!r}",
        {"known_chains": list(known_chains())},
    )


@router.get("/taxonomy")
def taxonomy(ctx: Context) -> Any:
    with ctx.repo.engine.connect() as conn:
        if not _tables_ready(conn):
            return error_response(*NOT_READY)
        return queries.taxonomy(conn)


@router.get("/labels")
def labels(
    ctx: Context,
    q: Annotated[str | None, Query(max_length=200)] = None,
    domain: Annotated[str | None, Query(max_length=32)] = None,
    lifecycle: Annotated[str | None, Query(max_length=20)] = None,
    origin: Annotated[str | None, Query(max_length=20)] = None,
    chain: Annotated[str | None, Query(max_length=32)] = None,
    limit: Limit = 50,
    offset: Offset = 0,
) -> Any:
    with ctx.repo.engine.connect() as conn:
        if not _tables_ready(conn):
            return error_response(*NOT_READY)
        bad = _bad_chain(chain)
        if bad is not None:
            return bad
        return queries.search_labels(
            conn,
            q=q,
            domain=domain,
            lifecycle=lifecycle,
            origin=origin,
            chain=chain,
            limit=limit,
            offset=offset,
        )


class LabelPropose(BaseModel):
    domain: Annotated[str, Field(min_length=1, max_length=32, pattern=r"^[a-z][a-z0-9_]*$")]
    slug: Annotated[str, Field(min_length=1, max_length=100)]
    name: Annotated[str, Field(min_length=1, max_length=160)]
    description: Annotated[str, Field(min_length=10, max_length=2000)]
    subject_kinds: list[str] = ["wallet"]
    chains: list[str] | None = None
    parent: str | None = None


@router.post("/labels", status_code=201)
def propose_label(request: Request, ctx: WritableContext, body: LabelPropose) -> Any:
    """Propose a concept. It is stored as a draft candidate and does not count as curated."""
    from bip.classification.labels import canonical_key, iso
    from bip.db.types import utcnow

    for ch in body.chains or []:
        bad = _bad_chain(ch)
        if bad is not None:
            return bad
    actor = _author(request)
    key = canonical_key(body.domain, body.slug)
    with ctx.repo.engine.begin() as conn:
        eng = LabelEngine(conn)
        dup = eng.resolve(body.slug) or eng.resolve(body.name)
        lid, created = eng.create(
            key=key,
            name=body.name,
            description=body.description,
            subject_kinds=body.subject_kinds,
            chains=body.chains if body.chains is not None else list(known_chains()),
            parent_key=body.parent,
            dimension=None,
            kind="concept",
            sensitive=False,
            origin="curated",
            curation_status="discovered_proposed" if actor.startswith("ai:") else "seed_existing",
            lifecycle="candidate",
            actor=actor,
            now=iso(utcnow()),
            definition={},
        )
        if created and not actor.startswith("ai:"):
            from sqlalchemy import text

            conn.execute(
                text(
                    "UPDATE taxonomy_labels SET curation_status='imported_pending_review' WHERE id=:i"
                ),
                {"i": lid},
            )
        lab = eng.get(key)
    return {
        "created": created,
        "label": lab,
        "possible_duplicates": [d["canonical_key"] for d in dup if d["canonical_key"] != key],
        "counts_as_curated": False,
    }


@router.get("/labels/{uid}")
def label_detail(ctx: Context, uid: Term) -> Any:
    with ctx.repo.engine.connect() as conn:
        if not _tables_ready(conn):
            return error_response(*NOT_READY)
        d = queries.label_detail(conn, uid)
    return d if d is not None else error_response(404, "not_found", "No such label.")


@router.get("/labels/{uid}/versions")
def label_versions(ctx: Context, uid: Term) -> Any:
    with ctx.repo.engine.connect() as conn:
        d = queries.label_versions(conn, uid)
    return d if d is not None else error_response(404, "not_found", "No such label.")


@router.get("/labels/{uid}/entities")
def label_entities(
    ctx: Context,
    uid: Term,
    chain: Annotated[str | None, Query(max_length=32)] = None,
    min_confidence: Annotated[float | None, Query(ge=0, le=1)] = None,
    evidence_class: Literal[
        "onchain_observed",
        "bip_derived",
        "statistical",
        "ml_prediction",
        "external_claim",
        "human_reviewed",
    ]
    | None = None,
    as_of: Annotated[str | None, Query(max_length=40)] = None,
    param_ref: Annotated[str | None, Query(max_length=240)] = None,
    include_negative: bool = False,
    limit: Limit = 50,
    offset: Offset = 0,
) -> Any:
    with ctx.repo.engine.connect() as conn:
        if not _tables_ready(conn):
            return error_response(*NOT_READY)
        bad = _bad_chain(chain)
        if bad is not None:
            return bad
        d = queries.entities_by_label(
            conn,
            uid,
            chain=chain,
            min_confidence=min_confidence,
            evidence_class=evidence_class,
            as_of=as_of,
            param_ref=param_ref,
            include_negative=include_negative,
            limit=limit,
            offset=offset,
        )
    return d if d is not None else error_response(404, "not_found", "No such label.")


class LabelReview(BaseModel):
    decision: Literal["approve", "reject", "deprecate", "merge"]
    note: Annotated[str, Field(min_length=1, max_length=500)]
    merge_into: str | None = None


@router.post("/labels/{uid}/review")
def review_label(request: Request, ctx: WritableContext, uid: Term, body: LabelReview) -> Any:
    """Human curation of a concept: approve (counts as curated), reject, deprecate or merge."""
    from sqlalchemy import text

    from bip.classification.labels import is_human, iso
    from bip.db.types import utcnow

    reviewer = _author(request)
    if not is_human(reviewer):
        return error_response(403, "human_required", "Only a human reviewer may curate concepts.")
    if len(body.note.strip()) < 10:
        return error_response(
            422, "note_required", "A review needs a note of at least 10 characters."
        )
    with ctx.repo.engine.begin() as conn:
        eng = LabelEngine(conn)
        found = eng.resolve(uid)
        if len(found) != 1:
            return error_response(404, "not_found", "Label not found or ambiguous.")
        lab = found[0]
        if body.decision == "merge":
            try:
                return eng.merge(
                    lab["canonical_key"], body.merge_into or "", reviewer=reviewer, note=body.note
                )
            except ReviewError as exc:
                return error_response(422, "review_rejected", str(exc))
        now = iso(utcnow())
        upd = {
            "approve": ("curated", "active", "approved"),
            "reject": ("rejected", "rejected", "rejected"),
            "deprecate": (lab["curation_status"], "deprecated", "deprecated"),
        }[body.decision]
        conn.execute(
            text(
                "UPDATE taxonomy_labels SET curation_status=:c, lifecycle=:l, updated_at=:t WHERE id=:i"
            ),
            {"c": upd[0], "l": upd[1], "t": now, "i": lab["id"]},
        )
        conn.execute(
            text(
                "INSERT INTO taxonomy_label_events(label_id,event,actor,note,from_state,to_state,at)"
                " VALUES (:l,:e,:a,:n,:f,:t2,:t)"
            ),
            {
                "l": lab["id"],
                "e": upd[2],
                "a": reviewer,
                "n": body.note,
                "f": lab["lifecycle"],
                "t2": upd[1],
                "t": now,
            },
        )
        conn.execute(
            text(
                "INSERT INTO classification_reviews(target_type,target_id,decision,reviewer,note,reviewed_at)"
                " VALUES ('label',:i,:d,:r,:n,:t)"
            ),
            {"i": lab["id"], "d": body.decision, "r": reviewer, "n": body.note, "t": now},
        )
        return {
            "label": lab["canonical_key"],
            "decision": body.decision,
            "curation_status": upd[0],
            "lifecycle": upd[1],
        }


@router.get("/entities/{chain}/{ref}")
def entity(ctx: Context, chain: ChainP, ref: RefP) -> Any:
    with ctx.repo.engine.connect() as conn:
        if not _tables_ready(conn):
            return error_response(*NOT_READY)
        bad = _bad_chain(chain)
        if bad is not None:
            return bad
        d = queries.entity_labels(conn, chain, ref)
    return (
        d
        if d is not None
        else error_response(404, "not_found", "No classification for this subject.")
    )


@router.get("/entities/{chain}/{ref}/history")
def entity_history(
    ctx: Context,
    chain: ChainP,
    ref: RefP,
    label: Annotated[str | None, Query(max_length=200)] = None,
    recorded_as_of: Annotated[str | None, Query(max_length=40)] = None,
    limit: Limit = 200,
) -> Any:
    bad = _bad_chain(chain)
    if bad is not None:
        return bad
    with ctx.repo.engine.connect() as conn:
        d = queries.entity_history(
            conn, chain, ref, label=label, as_of_recorded=recorded_as_of, limit=limit
        )
    return (
        d
        if d is not None
        else error_response(404, "not_found", "No classification for this subject.")
    )


@router.get("/entities/{chain}/{ref}/evidence")
def entity_evidence(
    ctx: Context,
    chain: ChainP,
    ref: RefP,
    label: Annotated[str | None, Query(max_length=200)] = None,
) -> Any:
    bad = _bad_chain(chain)
    if bad is not None:
        return bad
    with ctx.repo.engine.connect() as conn:
        d = queries.entity_evidence(conn, chain, ref, label=label)
    return (
        d
        if d is not None
        else error_response(404, "not_found", "No classification for this subject.")
    )


@router.get("/entities/{chain}/{ref}/related")
def entity_related(ctx: Context, chain: ChainP, ref: RefP, limit: Limit = 50) -> Any:
    bad = _bad_chain(chain)
    if bad is not None:
        return bad
    with ctx.repo.engine.connect() as conn:
        d = queries.entity_related(conn, chain, ref, limit=limit)
    return (
        d
        if d is not None
        else error_response(404, "not_found", "No classification for this subject.")
    )


@router.get("/search")
def search(
    ctx: Context,
    labels: Annotated[str | None, Query(max_length=1000)] = None,
    mode: Literal["all", "any"] = "all",
    behaviour: Annotated[str | None, Query(max_length=300)] = None,
    chain: Annotated[str | None, Query(max_length=32)] = None,
    min_confidence: Annotated[float | None, Query(ge=0, le=1)] = None,
    subject_kind: Annotated[str | None, Query(max_length=16)] = None,
    evidence_class: Annotated[str | None, Query(max_length=20)] = None,
    limit: Limit = 50,
    offset: Offset = 0,
) -> Any:
    terms = [t.strip() for t in (labels or "").split(",") if t.strip()]
    if not terms and not behaviour:
        return error_response(422, "empty_query", "Provide labels and/or behaviour.")
    with ctx.repo.engine.connect() as conn:
        if not _tables_ready(conn):
            return error_response(*NOT_READY)
        bad = _bad_chain(chain)
        if bad is not None:
            return bad
        return queries.search(
            conn,
            labels=terms,
            mode=mode,
            behaviour=behaviour,
            chain=chain,
            min_confidence=min_confidence,
            subject_kind=subject_kind,
            evidence_class=evidence_class,
            limit=limit,
            offset=offset,
        )


@router.get("/unknown")
def unknown(
    ctx: Context,
    chain: Annotated[str | None, Query(max_length=32)] = None,
    reason: Literal[
        "no_rule_matched", "low_confidence_all", "ood_novelty", "new_signature", "contradiction"
    ]
    | None = None,
    status: Literal["open", "resolved"] | None = "open",
    min_novelty: Annotated[float | None, Query(ge=0, le=1)] = None,
    cluster_id: Annotated[int | None, Query(ge=1)] = None,
    limit: Limit = 50,
    offset: Offset = 0,
) -> Any:
    with ctx.repo.engine.connect() as conn:
        if not _tables_ready(conn):
            return error_response(*NOT_READY)
        bad = _bad_chain(chain)
        if bad is not None:
            return bad
        return queries.unknown(
            conn,
            chain=chain,
            reason=reason,
            status=status,
            min_novelty=min_novelty,
            cluster_id=cluster_id,
            limit=limit,
            offset=offset,
        )


@router.get("/candidates")
def candidates(
    ctx: Context,
    status: Literal["proposed", "under_review", "approved", "merged", "rejected", "needs_evidence"]
    | None = None,
    chain: Annotated[str | None, Query(max_length=32)] = None,
    limit: Limit = 50,
    offset: Offset = 0,
) -> Any:
    with ctx.repo.engine.connect() as conn:
        if not _tables_ready(conn):
            return error_response(*NOT_READY)
        bad = _bad_chain(chain)
        if bad is not None:
            return bad
        return queries.candidates(conn, status=status, limit=limit, offset=offset, chain=chain)


@router.get("/candidates/{candidate_id}")
def candidate_detail(ctx: Context, candidate_id: Annotated[int, Path(ge=1)]) -> Any:
    with ctx.repo.engine.connect() as conn:
        d = queries.candidate(conn, candidate_id)
    return d if d is not None else error_response(404, "not_found", "No such candidate.")


class CandidateReview(BaseModel):
    decision: Literal["approve", "merge", "reject", "needs_evidence"]
    note: Annotated[str, Field(min_length=1, max_length=500)]
    evidence: list[dict[str, Any]] = []
    merge_into: str | None = None
    reviewer: Annotated[str | None, Field(max_length=80)] = None


@router.post("/candidates/{candidate_id}/review")
def candidate_review(
    request: Request,
    ctx: WritableContext,
    candidate_id: Annotated[int, Path(ge=1)],
    body: CandidateReview,
) -> Any:
    """A person approves (creates a curated concept), merges, rejects a candidate."""
    reviewer = _author(request)
    if reviewer == "local" and body.reviewer:
        reviewer = body.reviewer
    try:
        with ctx.repo.engine.begin() as conn:
            return review_candidate(
                conn,
                candidate_id,
                decision=body.decision,
                reviewer=reviewer,
                note=body.note,
                evidence=body.evidence,
                merge_into=body.merge_into,
            )
    except ReviewError as exc:
        return error_response(422, "review_rejected", str(exc))


@router.post("/refresh", status_code=201)
def refresh_route(ctx: WritableContext) -> Any:
    """Recompute classification and unknown discovery from stored data (local database only)."""
    return refresh(ctx.repo.engine)


@router.get("/stats")
def stats(ctx: Context) -> Any:
    with ctx.repo.engine.connect() as conn:
        if not _tables_ready(conn):
            return error_response(*NOT_READY)
        return queries.stats(conn)

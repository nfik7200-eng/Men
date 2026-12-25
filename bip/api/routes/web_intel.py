"""Web Intelligence Scraper API endpoints (mounted at /api/v1/web-intel)."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Query
from fastapi import Path as PathParam
from pydantic import Field

from bip.api.deps import Context, WritableContext
from bip.api.errors import error_response
from bip.api.schemas import Body
from bip.contracts.blockchain import ChainId as ChainName
from bip.core.exceptions import UnsafeURLError
from bip.research.llm import build_provider
from bip.web_intel.service import WebIntelService

router = APIRouter(prefix="/web-intel", tags=["web-intel"])
J = dict[str, Any]


def _service(ctx: Context) -> WebIntelService:
    if ctx.web_intel is not None:
        return ctx.web_intel
    llm = build_provider(ctx.settings.ai, ctx.environ)
    return WebIntelService(ctx.repo, ctx.settings, llm_provider=llm)


class WebIntelSourceIn(Body):
    source_key: Annotated[str, Field(min_length=2, max_length=100, pattern=r"^[a-zA-Z0-9._-]+$")]
    name: Annotated[str, Field(min_length=1, max_length=200)]
    category: Literal["docs", "security_advisory", "incident_report", "feed", "general"] = "general"
    base_url: Annotated[str, Field(min_length=8, max_length=1000)]
    seed_urls: list[str] = Field(default_factory=list)
    feed_urls: list[str] = Field(default_factory=list)
    sitemap_urls: list[str] = Field(default_factory=list)
    allowed_domains: list[str] = Field(default_factory=list)
    allow_patterns: list[str] = Field(default_factory=list)
    deny_patterns: list[str] = Field(default_factory=list)
    selectors: dict[str, str] = Field(default_factory=dict)
    render_mode: Literal["scrapy", "http", "playwright"] = "scrapy"
    respect_robots_txt: bool = True
    rate_limit_rps: Annotated[float, Field(gt=0, le=5.0)] = 0.5
    max_depth: Annotated[int, Field(ge=0, le=5)] = 2
    request_budget: Annotated[int, Field(ge=1, le=200)] = 25
    schedule_minutes: Annotated[int, Field(ge=15, le=10_080)] = 360
    enabled: bool = False


class WebIntelSourcePatchIn(Body):
    name: Annotated[str | None, Field(min_length=1, max_length=200)] = None
    category: Literal["docs", "security_advisory", "incident_report", "feed", "general"] | None = (
        None
    )
    base_url: Annotated[str | None, Field(min_length=8, max_length=1000)] = None
    seed_urls: list[str] | None = None
    feed_urls: list[str] | None = None
    sitemap_urls: list[str] | None = None
    allowed_domains: list[str] | None = None
    allow_patterns: list[str] | None = None
    deny_patterns: list[str] | None = None
    selectors: dict[str, str] | None = None
    render_mode: Literal["scrapy", "http", "playwright"] | None = None
    respect_robots_txt: bool | None = None
    rate_limit_rps: Annotated[float | None, Field(gt=0, le=5.0)] = None
    max_depth: Annotated[int | None, Field(ge=0, le=5)] = None
    request_budget: Annotated[int | None, Field(ge=1, le=200)] = None
    schedule_minutes: Annotated[int | None, Field(ge=15, le=10_080)] = None
    enabled: bool | None = None


class WebIntelCrawlIn(Body):
    engine: Literal["scrapy", "http", "playwright"] | None = None
    request_budget: Annotated[int | None, Field(ge=1, le=200)] = None


@router.get("/sources")
def list_web_intel_sources(
    ctx: Context,
    enabled_only: bool = False,
) -> J:
    """List registered public web intelligence sources."""
    svc = _service(ctx)
    sources = svc.list_sources(enabled_only=enabled_only)
    return {"count": len(sources), "sources": sources}


@router.post("/sources")
def upsert_web_intel_source(body: WebIntelSourceIn, ctx: WritableContext) -> Any:
    """Create or update a configurable web intelligence source."""
    svc = _service(ctx)
    try:
        src = svc.upsert_source(body.model_dump())
    except UnsafeURLError as exc:
        return error_response(400, "unsafe_url", str(exc))
    return {"source": src}


@router.patch("/sources/{source_key}")
def patch_web_intel_source(
    source_key: Annotated[str, PathParam(min_length=2, max_length=100)],
    body: WebIntelSourcePatchIn,
    ctx: WritableContext,
) -> Any:
    """Update fields on an existing web intelligence source."""
    svc = _service(ctx)
    try:
        src = svc.patch_source(source_key, body.model_dump(exclude_none=True))
    except UnsafeURLError as exc:
        return error_response(400, "unsafe_url", str(exc))
    if src is None:
        return error_response(404, "source_not_found", f"unknown source: {source_key}")
    return {"source": src}


@router.post("/crawl/{source_key}")
def trigger_web_intel_crawl(
    source_key: Annotated[str, PathParam(min_length=2, max_length=100)],
    ctx: WritableContext,
    body: WebIntelCrawlIn | None = None,
) -> Any:
    """Trigger a bounded, robots.txt-compliant crawl run for a configured source."""
    svc = _service(ctx)
    req = body or WebIntelCrawlIn()
    try:
        result = svc.crawl_source(
            source_key,
            engine_override=req.engine,
            request_budget_override=req.request_budget,
        )
    except KeyError:
        return error_response(404, "source_not_found", f"unknown source: {source_key}")
    except UnsafeURLError as exc:
        return error_response(400, "unsafe_url", str(exc))
    return {"run": result}


@router.get("/storage")
def web_intel_storage_summary(ctx: Context) -> J:
    """Read-only storage footprint summary: DB size, top tables, data-root dirs, retention policy."""
    from bip.web_intel.retention import storage_summary

    return storage_summary(ctx.repo.engine, ctx.settings)


@router.post("/storage/prune")
def web_intel_storage_prune(ctx: WritableContext, dry_run: bool = True) -> J:
    """Prune excess web-intel versions/runs and stale temp files (dry-run by default).

    Never touches wallets, watchlist entries, wallet labels, entities, ML models, or backups.
    """
    from bip.web_intel.retention import prune_storage

    return prune_storage(ctx.repo.engine, ctx.settings, dry_run=dry_run)


@router.get("/runs")
def list_web_intel_runs(
    ctx: Context,
    source_key: str | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> J:
    """List recent web intelligence crawl runs and compliance/budget counters."""
    svc = _service(ctx)
    runs = svc.list_runs(source_key=source_key, limit=limit)
    return {"count": len(runs), "runs": runs}


@router.get("/runs/{run_id}/failures")
def get_web_intel_run_failures(
    run_id: Annotated[int, PathParam(ge=1)],
    ctx: Context,
) -> Any:
    """Return structured per-URL failure logs and retry attempt counts for a crawl run."""
    svc = _service(ctx)
    data = svc.get_run_failures(run_id)
    if data is None:
        return error_response(404, "run_not_found", f"unknown crawl run: {run_id}")
    return data


@router.get("/documents")
def search_web_intel_documents(
    ctx: Context,
    q: str | None = None,
    source_key: str | None = None,
    category: str | None = None,
    access_status: str | None = None,
    entity_value: str | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> J:
    """Search historical web intelligence documents (FTS5 full-text + filters)."""
    svc = _service(ctx)
    docs = svc.search_documents(
        q=q,
        source_key=source_key,
        category=category,
        access_status=access_status,
        entity_value=entity_value,
        limit=limit,
    )
    return {"count": len(docs), "documents": docs}


@router.get("/documents/{document_id}")
def get_web_intel_document(
    document_id: Annotated[int, PathParam(ge=1)],
    ctx: Context,
) -> Any:
    """Return a single document with full metadata, tables, versions/diffs, and unverified entities."""
    svc = _service(ctx)
    doc = svc.get_document(document_id)
    if doc is None:
        return error_response(404, "document_not_found", f"unknown document: {document_id}")
    return {"document": doc}


@router.get("/entities")
def list_web_intel_entities(
    ctx: Context,
    chain: str | None = None,
    entity_type: str | None = None,
    verification_status: str | None = None,
    on_watchlist: bool | None = None,
    correlated_only: bool = False,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> J:
    """Query extracted Ethereum/Solana addresses, contracts, tx hashes, and protocol names."""
    svc = _service(ctx)
    entities = svc.list_entities(
        chain=chain,
        entity_type=entity_type,
        verification_status=verification_status,
        on_watchlist=on_watchlist,
        correlated_only=correlated_only,
        limit=limit,
    )
    return {"count": len(entities), "entities": entities}


@router.get("/correlate/{chain}/{address}")
def correlate_web_intel_address(
    chain: ChainName,
    address: Annotated[str, PathParam(min_length=20, max_length=100)],
    ctx: Context,
) -> J:
    """Correlate an Ethereum or Solana address with unverified web intelligence mentions & BIP tables."""
    svc = _service(ctx)
    return svc.correlate_address(chain, address)


# --------------------------------------------------------------- external claims
# Read-only views over candidate classification claims derived from web documents.
# Every item is an external claim (evidence_class="external_claim") and is never a verified label.


@router.get("/claims")
def list_web_intel_claims(
    ctx: Context,
    chain: str | None = None,
    subject: str | None = None,
    candidate_label: str | None = None,
    taxonomy_domain: str | None = None,
    subject_kind: Literal["document", "entity"] | None = None,
    review_status: Literal["proposed", "accepted", "rejected", "superseded"] | None = "proposed",
    source_key: str | None = None,
    min_confidence: Annotated[float | None, Query(ge=0.0, le=1.0)] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> J:
    """Search external classification claims by address, candidate label, domain, or source."""
    svc = _service(ctx)
    claims = svc.list_claims(
        chain=chain,
        subject_value=subject,
        candidate_label=candidate_label,
        taxonomy_domain=taxonomy_domain,
        subject_kind=subject_kind,
        review_status=review_status,
        source_key=source_key,
        min_confidence=min_confidence,
        limit=limit,
    )
    return {"count": len(claims), "evidence_class": "external_claim", "claims": claims}


@router.get("/claims/summary")
def web_intel_claims_summary(ctx: Context) -> J:
    """Counts of external claims by taxonomy domain and candidate label."""
    return _service(ctx).claims_summary()


@router.get("/claims/address/{chain}/{address}")
def web_intel_claims_for_address(
    chain: ChainName,
    address: Annotated[str, PathParam(min_length=20, max_length=100)],
    ctx: Context,
) -> J:
    """External claims about an address, kept separate from BIP labels and on-chain data."""
    return _service(ctx).claims_for_address(chain, address)


@router.get("/sources/reliability")
def web_intel_source_reliability(ctx: Context) -> J:
    """Reliability priors used to weight external claims per source."""
    items = _service(ctx).source_reliability_overview()
    return {"count": len(items), "sources": items}

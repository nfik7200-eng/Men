"""Detective, Investor, and Trader intelligence endpoints (mounted at /api/v1/intel)."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Path as PathParam, Query
from pydantic import Field

from bip.api.deps import Context, WritableContext
from bip.api.errors import error_response
from bip.api.schemas import Body
from bip.discovery.outbound_hooks import dispatch_intel_alert
from bip.discovery.worthy_wallets import (
    WalletCandidateProfile,
    WalletTrade,
    discover_worthy_wallets,
    qualify_wallet_candidates,
)
from bip.intel.forensics import (
    RugRiskSnapshot,
    SwapEvent,
    TransferEvent,
    detect_wash_trading,
    score_rug_risk,
    trace_funding_clusters,
)
from bip.intel.investor import ThesisJournal, TokenomicsSnapshot, analyze_tokenomics
from bip.intel.trader import (
    SmartMoneyEvent,
    TradeSetupTracker,
    analyze_smart_money_flow,
    calculate_position_size,
)

router = APIRouter(prefix="/intel", tags=["intel"])
J = dict[str, Any]


def _intel_db_path(ctx: Context) -> Path:
    return ctx.settings.resolved_data_root / "intel" / "intel_journal.sqlite3"


def _thesis_journal(ctx: Context) -> ThesisJournal:
    return ThesisJournal(_intel_db_path(ctx))


def _setup_tracker(ctx: Context) -> TradeSetupTracker:
    return TradeSetupTracker(_intel_db_path(ctx))


# ------------------------------------------------------------------ Detective Lens


class RugRiskBody(Body):
    symbol: Annotated[str, Field(min_length=1, max_length=32)] = "TOKEN"
    chain: Annotated[str, Field(min_length=1, max_length=32)] = "ethereum"
    mint_authority_active: bool = False
    freeze_authority_active: bool = False
    top10_holder_pct: Annotated[float, Field(ge=0.0, le=100.0)] = 0.0
    lp_locked_or_burned_pct: Annotated[float, Field(ge=0.0, le=100.0)] = 100.0
    liquidity_drain_velocity_pct_per_hr: Annotated[float, Field(ge=0.0, le=1000.0)] = 0.0
    wash_trade_ratio: Annotated[float, Field(ge=0.0, le=1.0)] = 0.0
    insider_cluster_count: Annotated[int, Field(ge=0, le=1000)] = 0
    contract_unverified: bool = False
    sell_tax_pct: Annotated[float, Field(ge=0.0, le=100.0)] = 0.0


@router.post("/forensics/rug-risk")
def forensics_rug_risk(body: RugRiskBody, ctx: Context) -> J:
    """Compute an explainable 0-100 rug-pull / liquidity-drain risk assessment."""
    assessment = score_rug_risk(
        RugRiskSnapshot(
            mint_authority_active=body.mint_authority_active,
            freeze_authority_active=body.freeze_authority_active,
            top10_holder_pct=body.top10_holder_pct,
            lp_locked_or_burned_pct=body.lp_locked_or_burned_pct,
            liquidity_drain_velocity_pct_per_hr=body.liquidity_drain_velocity_pct_per_hr,
            wash_trade_ratio=body.wash_trade_ratio,
            insider_cluster_count=body.insider_cluster_count,
            contract_unverified=body.contract_unverified,
            sell_tax_pct=body.sell_tax_pct,
        )
    )
    alert_dispatched = False
    if assessment.tier == "CRITICAL":
        report = dispatch_intel_alert(
            ctx.settings.alerts,
            alert_key=f"rug:{body.chain.lower()}:{body.symbol.upper()}",
            severity="critical",
            title=(
                f"CRITICAL rug risk ({assessment.score:.0f}/100) for "
                f"{body.symbol.upper()} on {body.chain.lower()}"
            ),
        )
        alert_dispatched = bool(report is not None and not report.deduplicated)
    out = assessment.to_dict()
    out["symbol"] = body.symbol.upper()
    out["chain"] = body.chain.lower()
    out["alert_dispatched"] = alert_dispatched
    return out


class TransferIn(Body):
    tx_hash: Annotated[str, Field(min_length=1, max_length=128)] = "tx"
    from_address: Annotated[str, Field(min_length=1, max_length=128)]
    to_address: Annotated[str, Field(min_length=1, max_length=128)]
    amount: Annotated[float, Field(ge=0.0)] = 0.0
    timestamp_s: float = 0.0
    asset: Annotated[str, Field(min_length=1, max_length=32)] = "NATIVE"


class SwapIn(Body):
    tx_hash: Annotated[str, Field(min_length=1, max_length=128)] = "swap"
    trader: Annotated[str, Field(min_length=1, max_length=128)]
    token_in: Annotated[str, Field(min_length=1, max_length=32)]
    token_out: Annotated[str, Field(min_length=1, max_length=32)]
    amount_usd: Annotated[float, Field(ge=0.0)]
    timestamp_s: float = 0.0
    counterparty: Annotated[str, Field(min_length=1, max_length=128)] | None = None


class ClusterForensicsBody(Body):
    transfers: Annotated[list[TransferIn], Field(max_length=5000)] = Field(default_factory=list)
    swaps: Annotated[list[SwapIn], Field(max_length=5000)] = Field(default_factory=list)
    min_cluster_size: Annotated[int, Field(ge=2, le=50)] = 3
    sync_window_s: Annotated[float, Field(ge=1.0, le=86400.0)] = 600.0
    wash_window_s: Annotated[float, Field(ge=1.0, le=86400.0)] = 1800.0


@router.post("/forensics/clusters")
def forensics_clusters(body: ClusterForensicsBody, ctx: Context) -> J:
    """Trace funding clusters, peel chains, and optional wash-trading loops."""
    _ = ctx
    clusters = trace_funding_clusters(
        [
            TransferEvent(
                tx_hash=t.tx_hash,
                from_address=t.from_address,
                to_address=t.to_address,
                amount=t.amount,
                timestamp_s=t.timestamp_s,
                asset=t.asset,
            )
            for t in body.transfers
        ],
        min_cluster_size=body.min_cluster_size,
        sync_window_s=body.sync_window_s,
    )
    wash = detect_wash_trading(
        [
            SwapEvent(
                tx_hash=s.tx_hash,
                trader=s.trader,
                token_in=s.token_in,
                token_out=s.token_out,
                amount_usd=s.amount_usd,
                timestamp_s=s.timestamp_s,
                counterparty=s.counterparty,
            )
            for s in body.swaps
        ],
        window_s=body.wash_window_s,
    )
    return {
        "cluster_count": len(clusters),
        "clusters": [c.to_dict() for c in clusters],
        "wash_trading": wash.to_dict(),
    }


# ------------------------------------------------------------------ Investor Lens


class TokenomicsBody(Body):
    symbol: Annotated[str, Field(min_length=1, max_length=32)]
    circulating_supply: Annotated[float, Field(gt=0.0)]
    total_supply: Annotated[float, Field(gt=0.0)]
    price_usd: Annotated[float, Field(gt=0.0)]
    unlock_12m_tokens: Annotated[float, Field(ge=0.0)] = 0.0
    tvl_usd: Annotated[float, Field(ge=0.0)] = 0.0
    annualized_revenue_usd: Annotated[float, Field(ge=0.0)] = 0.0
    treasury_runway_months: Annotated[float, Field(ge=0.0)] | None = None


@router.post("/investor/tokenomics")
def investor_tokenomics(body: TokenomicsBody, ctx: Context) -> Any:
    """Analyze circulating float, FDV/MCap, 12m dilution overhang, TVL/FDV, and revenue yield."""
    _ = ctx
    try:
        analysis = analyze_tokenomics(
            TokenomicsSnapshot(
                symbol=body.symbol,
                circulating_supply=body.circulating_supply,
                total_supply=body.total_supply,
                price_usd=body.price_usd,
                unlock_12m_tokens=body.unlock_12m_tokens,
                tvl_usd=body.tvl_usd,
                annualized_revenue_usd=body.annualized_revenue_usd,
                treasury_runway_months=body.treasury_runway_months,
            )
        )
    except ValueError as exc:
        return error_response(422, "invalid_tokenomics", str(exc))
    return analysis.to_dict()


class ThesisCreateBody(Body):
    asset_symbol: Annotated[str, Field(min_length=1, max_length=32)]
    chain: Annotated[str, Field(min_length=1, max_length=32)] = "ethereum"
    entry_thesis: Annotated[str, Field(min_length=3, max_length=4000)]
    invalidation_criteria: Annotated[str, Field(min_length=3, max_length=2000)]
    catalyst_timeline: Annotated[str, Field(max_length=1000)] = ""
    conviction: Annotated[int, Field(ge=1, le=5)] = 3
    outcome_notes: Annotated[str, Field(max_length=2000)] = ""


class ThesisUpdateBody(Body):
    entry_thesis: Annotated[str, Field(min_length=3, max_length=4000)] | None = None
    invalidation_criteria: Annotated[str, Field(min_length=3, max_length=2000)] | None = None
    catalyst_timeline: Annotated[str, Field(max_length=1000)] | None = None
    conviction: Annotated[int, Field(ge=1, le=5)] | None = None
    status: Literal["OPEN", "VALIDATED", "INVALIDATED", "CLOSED"] | None = None
    outcome_notes: Annotated[str, Field(max_length=2000)] | None = None


@router.get("/investor/theses")
def list_theses(
    ctx: Context,
    status: Annotated[str | None, Query(max_length=32)] = None,
    asset_symbol: Annotated[str | None, Query(max_length=32)] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> J:
    """List persisted investment theses along with win-rate summary statistics."""
    journal = _thesis_journal(ctx)
    return {
        "items": journal.list(status=status, asset_symbol=asset_symbol, limit=limit),
        "summary": journal.summary_stats(),
    }


@router.post("/investor/theses", status_code=201)
def create_thesis(body: ThesisCreateBody, ctx: WritableContext) -> J:
    """Create a new persisted investment thesis."""
    journal = _thesis_journal(ctx)
    created = journal.create(
        asset_symbol=body.asset_symbol,
        chain=body.chain,
        entry_thesis=body.entry_thesis,
        invalidation_criteria=body.invalidation_criteria,
        catalyst_timeline=body.catalyst_timeline,
        conviction=body.conviction,
        outcome_notes=body.outcome_notes,
    )
    if body.conviction >= 5:
        dispatch_intel_alert(
            ctx.settings.alerts,
            alert_key=f"thesis:{created['id']}:{created['asset_symbol']}",
            severity="high",
            title=(
                f"High-conviction (5/5) thesis opened for "
                f"{created['asset_symbol']} on {created['chain']}"
            ),
        )
    return created


@router.patch("/investor/theses/{thesis_id}")
def update_thesis(
    thesis_id: Annotated[int, PathParam(ge=1)],
    body: ThesisUpdateBody,
    ctx: WritableContext,
) -> Any:
    """Update or close an existing investment thesis."""
    journal = _thesis_journal(ctx)
    updated = journal.update(
        thesis_id,
        entry_thesis=body.entry_thesis,
        invalidation_criteria=body.invalidation_criteria,
        catalyst_timeline=body.catalyst_timeline,
        conviction=body.conviction,
        status=body.status,
        outcome_notes=body.outcome_notes,
    )
    if updated is None:
        return error_response(404, "thesis_not_found", f"Thesis {thesis_id} not found.")
    return updated


# ------------------------------------------------------------------ Trader Lens


class PositionSizeBody(Body):
    equity_usd: Annotated[float, Field(gt=0.0)]
    entry_price: Annotated[float, Field(gt=0.0)]
    stop_price: Annotated[float, Field(gt=0.0)]
    win_rate: Annotated[float, Field(ge=0.0, le=1.0)]
    avg_rr: Annotated[float, Field(gt=0.0)]
    max_risk_pct: Annotated[float, Field(gt=0.0, le=1.0)] = 0.02
    kelly_fraction: Annotated[float, Field(gt=0.0, le=1.0)] = 0.25
    pool_liquidity_usd: Annotated[float, Field(ge=0.0)] | None = None
    max_slippage_bps: Annotated[float, Field(gt=0.0, le=5000.0)] = 100.0


@router.post("/trader/position-size")
def trader_position_size(body: PositionSizeBody, ctx: Context) -> Any:
    """Calculate fractional-Kelly position sizing capped by risk % and DEX liquidity."""
    _ = ctx
    try:
        result = calculate_position_size(
            equity_usd=body.equity_usd,
            entry_price=body.entry_price,
            stop_price=body.stop_price,
            win_rate=body.win_rate,
            avg_rr=body.avg_rr,
            max_risk_pct=body.max_risk_pct,
            kelly_fraction=body.kelly_fraction,
            pool_liquidity_usd=body.pool_liquidity_usd,
            max_slippage_bps=body.max_slippage_bps,
        )
    except ValueError as exc:
        return error_response(422, "invalid_position_params", str(exc))
    return result.to_dict()


class FlowEventIn(Body):
    wallet: Annotated[str, Field(min_length=1, max_length=128)]
    side: Literal["BUY", "SELL"]
    amount_usd: Annotated[float, Field(ge=0.0)]
    is_smart_money: bool = True
    timestamp_s: float = 0.0


class SmartMoneyFlowBody(Body):
    events: Annotated[list[FlowEventIn], Field(max_length=5000)]
    pool_liquidity_usd: Annotated[float, Field(ge=0.0)]
    order_size_usd: Annotated[float, Field(ge=0.0)] = 0.0


@router.post("/trader/flow")
def trader_flow(body: SmartMoneyFlowBody, ctx: Context) -> J:
    """Analyze smart-money accumulation vs distribution, whale divergence, and DEX slippage."""
    _ = ctx
    result = analyze_smart_money_flow(
        [
            SmartMoneyEvent(
                wallet=e.wallet,
                side=e.side,
                amount_usd=e.amount_usd,
                is_smart_money=e.is_smart_money,
                timestamp_s=e.timestamp_s,
            )
            for e in body.events
        ],
        pool_liquidity_usd=body.pool_liquidity_usd,
        order_size_usd=body.order_size_usd,
    )
    return result.to_dict()


class SetupCreateBody(Body):
    symbol: Annotated[str, Field(min_length=1, max_length=32)]
    chain: Annotated[str, Field(min_length=1, max_length=32)] = "ethereum"
    direction: Literal["LONG", "SHORT", "WATCH"]
    entry_price: Annotated[float, Field(gt=0.0)]
    stop_price: Annotated[float, Field(gt=0.0)]
    target_price: Annotated[float, Field(gt=0.0)]
    status: Literal["PLANNED", "ACTIVE", "CLOSED_WIN", "CLOSED_LOSS", "CANCELLED"] = "PLANNED"
    realized_r: float | None = None
    notes: Annotated[str, Field(max_length=2000)] = ""


class SetupUpdateBody(Body):
    status: Literal["PLANNED", "ACTIVE", "CLOSED_WIN", "CLOSED_LOSS", "CANCELLED"] | None = None
    realized_r: float | None = None
    notes: Annotated[str, Field(max_length=2000)] | None = None
    entry_price: Annotated[float, Field(gt=0.0)] | None = None
    stop_price: Annotated[float, Field(gt=0.0)] | None = None
    target_price: Annotated[float, Field(gt=0.0)] | None = None


@router.get("/trader/setups")
def list_setups(
    ctx: Context,
    status: Annotated[str | None, Query(max_length=32)] = None,
    symbol: Annotated[str | None, Query(max_length=32)] = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
) -> J:
    """List persisted trade setups along with R-multiple expectancy metrics."""
    tracker = _setup_tracker(ctx)
    return {
        "items": tracker.list(status=status, symbol=symbol, limit=limit),
        "metrics": tracker.performance_metrics(),
    }


@router.post("/trader/setups", status_code=201)
def create_setup(body: SetupCreateBody, ctx: WritableContext) -> J:
    """Log a new trade setup."""
    tracker = _setup_tracker(ctx)
    return tracker.create(
        symbol=body.symbol,
        chain=body.chain,
        direction=body.direction,
        entry_price=body.entry_price,
        stop_price=body.stop_price,
        target_price=body.target_price,
        status=body.status,
        realized_r=body.realized_r,
        notes=body.notes,
    )


@router.patch("/trader/setups/{setup_id}")
def update_setup(
    setup_id: Annotated[int, PathParam(ge=1)],
    body: SetupUpdateBody,
    ctx: WritableContext,
) -> Any:
    """Update a trade setup or record its realized R-multiple."""
    tracker = _setup_tracker(ctx)
    updated = tracker.update(
        setup_id,
        status=body.status,
        realized_r=body.realized_r,
        notes=body.notes,
        entry_price=body.entry_price,
        stop_price=body.stop_price,
        target_price=body.target_price,
    )
    if updated is None:
        return error_response(404, "setup_not_found", f"Trade setup {setup_id} not found.")
    return updated


# ------------------------------------------------------------------ Worthy Wallets Lens


class WalletTradeItem(Body):
    token: Annotated[str, Field(min_length=1, max_length=128)]
    side: Literal["buy", "sell"] = "buy"
    amount_usd: Annotated[float, Field(ge=0.0)] = 0.0
    timestamp: float = 0.0
    token_first_seen_ts: float | None = None
    pnl_usd: float | None = None
    is_win: bool | None = None
    hold_seconds: Annotated[float, Field(ge=0.0)] | None = None
    tx_hash: str = ""
    counterparty: str = ""


class WalletCandidateItem(Body):
    chain: Annotated[str, Field(min_length=1, max_length=32)] = "ethereum"
    address: Annotated[str, Field(min_length=3, max_length=128)]
    trades: list[WalletTradeItem] = Field(default_factory=list)
    total_tx_count: Annotated[int, Field(ge=0)] = 0
    contract_creations: Annotated[int, Field(ge=0)] = 0
    distinct_counterparties: Annotated[int, Field(ge=0)] = 0
    is_smart_contract: bool = False
    active_span_seconds: Annotated[float, Field(ge=0.0)] = 0.0
    swap_events: list[SwapIn] = Field(default_factory=list)
    rug_risk_snapshots: list[RugRiskBody] = Field(default_factory=list)


class WorthyWalletQualifyBody(Body):
    candidates: list[WalletCandidateItem] = Field(default_factory=list, max_length=500)
    funding_transfers: list[TransferIn] = Field(default_factory=list, max_length=2000)
    min_score: Annotated[float, Field(ge=0.0, le=100.0)] = 0.0


@router.get("/wallets/worthy")
def intel_worthy_wallets(
    ctx: Context,
    chain: Annotated[str | None, Query(max_length=32)] = None,
    min_score: Annotated[float, Query(ge=0.0, le=100.0)] = 0.0,
    limit: Annotated[int, Query(ge=1, le=200)] = 25,
    include_free_feeds: bool = False,
    include_excluded: bool = False,
) -> J:
    """Rank worthy smart-money wallets after excluding CEX/DEX/MEV/wash/contract/rug noise."""
    return discover_worthy_wallets(
        ctx.repo,
        chain=chain,
        min_score=min_score,
        limit=limit,
        include_free_feeds=include_free_feeds,
        include_excluded=include_excluded,
    )


@router.post("/wallets/worthy/qualify")
def intel_qualify_worthy_wallets(body: WorthyWalletQualifyBody, ctx: Context) -> J:
    """Qualify and score a custom batch of candidate wallets with noise & forensic filtering."""
    profiles: list[WalletCandidateProfile] = []
    for c in body.candidates:
        profiles.append(
            WalletCandidateProfile(
                chain=c.chain,
                address=c.address,
                trades=[
                    WalletTrade(
                        token=t.token,
                        side=t.side,
                        amount_usd=t.amount_usd,
                        timestamp=t.timestamp,
                        token_first_seen_ts=t.token_first_seen_ts,
                        pnl_usd=t.pnl_usd,
                        is_win=t.is_win,
                        hold_seconds=t.hold_seconds,
                        tx_hash=t.tx_hash,
                        counterparty=t.counterparty,
                    )
                    for t in c.trades
                ],
                total_tx_count=c.total_tx_count,
                contract_creations=c.contract_creations,
                distinct_counterparties=c.distinct_counterparties,
                is_smart_contract=c.is_smart_contract,
                active_span_seconds=c.active_span_seconds,
                swap_events=[
                    SwapEvent(
                        tx_hash=s.tx_hash,
                        trader=s.trader,
                        token_in=s.token_in,
                        token_out=s.token_out,
                        amount_usd=s.amount_usd,
                        timestamp_s=s.timestamp_s,
                        counterparty=s.counterparty,
                    )
                    for s in c.swap_events
                ],
                rug_risk_snapshots=[
                    RugRiskSnapshot(
                        mint_authority_active=r.mint_authority_active,
                        freeze_authority_active=r.freeze_authority_active,
                        top10_holder_pct=r.top10_holder_pct,
                        lp_locked_or_burned_pct=r.lp_locked_or_burned_pct,
                        liquidity_drain_velocity_pct_per_hr=r.liquidity_drain_velocity_pct_per_hr,
                        wash_trade_ratio=r.wash_trade_ratio,
                        insider_cluster_count=r.insider_cluster_count,
                        contract_unverified=r.contract_unverified,
                        sell_tax_pct=r.sell_tax_pct,
                    )
                    for r in c.rug_risk_snapshots
                ],
                sources=["custom"],
            )
        )
    funding = [
        TransferEvent(
            tx_hash=t.tx_hash,
            from_address=t.from_address,
            to_address=t.to_address,
            amount=t.amount,
            timestamp_s=t.timestamp_s,
            asset=t.asset,
        )
        for t in body.funding_transfers
    ]
    return qualify_wallet_candidates(profiles, funding_transfers=funding, min_score=body.min_score)


# ------------------------------------------------------------------ Source-Wallet Tracer


class TraceSourceIn(Body):
    chain: Annotated[str, Field(min_length=1, max_length=32)] = "ethereum"
    address: Annotated[str, Field(min_length=1, max_length=100)]
    max_hops: Annotated[int, Field(ge=1, le=6)] = 4
    persist: bool = True
    use_external: bool = True


class BatchHighVolumeTraceIn(Body):
    chain: Annotated[str, Field(min_length=1, max_length=32)] = "ethereum"
    min_tx_count: Annotated[int, Field(ge=0, le=100_000_000)] = 10_000
    max_wallets: Annotated[int, Field(ge=1, le=50)] = 16
    max_hops: Annotated[int, Field(ge=1, le=6)] = 4
    persist: bool = True
    use_external: bool = True
    only_untraced: bool = False


@router.post("/trace-source")
def trace_source_wallet(body: TraceSourceIn, ctx: WritableContext) -> J:
    """Classify a high-volume wallet (bot vs exchange) and trace backward to its source wallet."""
    from bip.intel.source_tracer import SourceWalletTracer

    tracer = SourceWalletTracer(ctx.repo, ctx.settings)
    trace = tracer.trace_wallet(
        body.chain,
        body.address,
        max_hops=body.max_hops,
        persist=body.persist,
        use_external=body.use_external,
    )
    return trace.to_dict()


@router.get("/high-volume-traces")
def list_high_volume_traces(
    ctx: Context,
    chain: Annotated[str, Query(min_length=1, max_length=32)] = "ethereum",
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> J:
    """Return persisted high-volume wallet classifications, source traces, and clusters."""
    from bip.intel.source_tracer import SourceWalletTracer

    tracer = SourceWalletTracer(ctx.repo, ctx.settings)
    return tracer.list_persisted_traces(chain=chain, limit=limit)


@router.post("/high-volume-traces/run")
def run_high_volume_watchlist_traces(body: BatchHighVolumeTraceIn, ctx: WritableContext) -> J:
    """Run bounded bot-vs-exchange classification and source-wallet tracing on high-volume watchlist EOAs."""
    from bip.intel.source_tracer import SourceWalletTracer

    tracer = SourceWalletTracer(ctx.repo, ctx.settings)
    return tracer.trace_watchlist_high_volume(
        chain=body.chain,
        min_tx_count=body.min_tx_count,
        max_wallets=body.max_wallets,
        max_hops=body.max_hops,
        persist=body.persist,
        use_external=body.use_external,
        only_untraced=body.only_untraced,
    )

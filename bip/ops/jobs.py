"""The scheduler's jobs.

``discovery``, ``maintenance`` and ``backup`` touch only the local database and files.
``watchlist_refresh`` and ``chain_scan`` are the jobs that contact providers. Each is registered
only when ``workers.watchlist_refresh_enabled`` / ``workers.collector_enabled`` is set, goes
through a bounded path (call budget, disk guard, single-run lock), and says so in its
description.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import delete, func, select

from bip.core.exceptions import StorageLimitError
from bip.db import schema
from bip.ops.backup import BackupService
from bip.ops.scheduler import Job

if TYPE_CHECKING:
    from bip.api.deps import AppContext

CLOSED_ERROR_RETENTION_DAYS = 180
DISCOVERY_RUNS_KEPT = 200


def build_jobs(ctx: AppContext, backups: BackupService) -> list[Job]:
    w = ctx.settings.workers
    jobs = [
        Job(
            "discovery",
            timedelta(minutes=w.discovery_interval_minutes),
            lambda: _discovery(ctx),
            "Run every detector over stored data. Reads the local database only.",
        ),
        Job(
            "relationships",
            timedelta(minutes=w.discovery_interval_minutes),
            lambda: _relationships(ctx),
            "Rebuild evidence-backed relationships from stored data. Local database only.",
        ),
        Job(
            "maintenance",
            timedelta(hours=w.maintenance_interval_hours),
            lambda: _maintenance(ctx),
            "Apply retention to audit, signals, runs and history; checkpoint the WAL.",
        ),
    ]
    if w.backup_enabled:
        jobs.append(
            Job(
                "backup",
                timedelta(hours=w.backup_interval_hours),
                lambda: _backup(backups, w.backup_keep),
                "Verified SQLite online backup, then keep the newest few.",
            )
        )
    dispatcher = ctx.dispatcher
    if dispatcher is not None:
        jobs.append(
            Job(
                "alert_delivery",
                timedelta(minutes=ctx.settings.alerts.delivery_interval_minutes),
                lambda: str(dispatcher.dispatch()),
                "Send queued alerts to Telegram. CONTACTS TELEGRAM.",
                contacts_providers=True,
            )
        )
    if w.watchlist_refresh_enabled:
        jobs.append(
            Job(
                "watchlist_refresh",
                timedelta(minutes=w.watchlist_refresh_interval_minutes),
                lambda: _refresh(ctx),
                "Re-ingest the least recently refreshed watchlist wallets. CONTACTS PROVIDERS.",
                contacts_providers=True,
            )
        )
    if w.collector_enabled:
        jobs.append(
            Job(
                "chain_scan",
                timedelta(minutes=w.collector_interval_minutes),
                lambda: _chain_scan(ctx),
                "Read the next few finalized Ethereum blocks for contract creations and large "
                "native transfers. CONTACTS PROVIDERS.",
                contacts_providers=True,
                lane="scan:ethereum",
            )
        )
    if w.solana_collector_enabled:
        jobs.append(
            Job(
                "solana_scan",
                timedelta(minutes=w.solana_collector_interval_minutes),
                lambda: _solana_scan(ctx),
                "Read the next few finalized Solana slots for new mints, programs, pools and "
                "large SOL transfers. CONTACTS PROVIDERS.",
                contacts_providers=True,
                lane="scan:solana",
            )
        )
    if w.memory_enabled:
        jobs.append(
            Job(
                "memory_refresh",
                timedelta(minutes=w.memory_interval_minutes),
                lambda: _memory(ctx),
                "Fold newly stored data into intelligence memory. Local database only.",
            )
        )
    if w.expansion_enabled:
        jobs.append(
            Job(
                "discovery_expansion",
                timedelta(minutes=w.expansion_interval_minutes),
                lambda: _expand(ctx),
                "Bounded relationship expansion from seeds BIP chose. Local database only.",
            )
        )
    if w.prices_enabled:
        jobs.append(
            Job(
                "price_refresh",
                timedelta(minutes=w.prices_interval_minutes),
                lambda: _prices(ctx),
                "Refresh native and configured token prices from CoinGecko. CONTACTS COINGECKO.",
                contacts_providers=True,
            )
        )
    if w.dune_enabled and ctx.settings.sources.dune_query_ids:
        jobs.append(
            Job(
                "dune_refresh",
                timedelta(minutes=w.dune_interval_minutes),
                lambda: _dune(ctx),
                "Fetch the latest results of the configured Dune queries. CONTACTS DUNE (paid).",
                contacts_providers=True,
            )
        )
    if w.lake_export_enabled:
        jobs.append(
            Job(
                "lake_export",
                timedelta(minutes=w.lake_export_interval_minutes),
                lambda: _lake_export(ctx),
                "Copy newly stored transactions and transfers into Silver Parquet partitions. "
                "Local files only.",
            )
        )
    if w.web_intel_enabled:
        jobs.append(
            Job(
                "web_intel_crawl",
                timedelta(minutes=w.web_intel_interval_minutes),
                lambda: _web_intel_crawl(ctx),
                "Crawl due Web Intelligence sources (robots.txt + rate-limited, separate from RPC). CONTACTS EXTERNAL SITES.",
                contacts_providers=True,
            )
        )
    if w.web_feeds_enabled and ctx.settings.web.feeds:
        jobs.append(
            Job(
                "web_feeds",
                timedelta(minutes=w.web_feeds_interval_minutes),
                lambda: _web_feeds(ctx),
                "Fetch the configured RSS/Atom feeds (robots.txt honoured, per-domain rate). "
                "CONTACTS EXTERNAL SITES.",
                contacts_providers=True,
            )
        )
    if w.classification_refresh_enabled:
        jobs.append(
            Job(
                'classification_refresh',
                timedelta(hours=w.classification_refresh_interval_hours),
                lambda: _classification_refresh(ctx),
                'Seed taxonomy labels and refresh the additive classification & unknown-discovery tables. Local database only.',
            )
        )
    if ctx.settings.ml.continuous_training_enabled:
        jobs.append(
            Job(
                "ml_continuous_training",
                timedelta(hours=ctx.settings.ml.continuous_interval_hours),
                lambda: _continuous_training(ctx),
                "Retrain a challenger wallet classifier when enough new reviewed labels exist and "
                "promote it only if it is not worse than the served model. Local database only.",
            )
        )
    # Historical work is registered after the live collectors, so on a shared tick the live
    # jobs run first; backfill and recovery also wait while live is running or behind.
    for chain, enabled in (
        ("ethereum", w.ethereum_backfill_enabled),
        ("solana", w.solana_backfill_enabled),
    ):
        if enabled:
            jobs.append(
                Job(
                    f"{chain}_backfill",
                    timedelta(minutes=w.backfill_interval_minutes),
                    lambda c=chain: _bounded(ctx, lambda: ctx.backfill.run(c)),
                    f"Read one bounded window of {chain} history backward. CONTACTS PROVIDERS.",
                    contacts_providers=True,
                )
            )
    if w.gap_recovery_enabled:
        for chain in ("ethereum", "solana"):
            if chain not in ctx.settings.enabled_chains:
                continue
            jobs.append(
                Job(
                    f"{chain}_gap_recovery",
                    timedelta(minutes=w.gap_recovery_interval_minutes),
                    lambda c=chain: _bounded_chain(ctx, c, lambda: ctx.gap_recovery.run(c)),
                    f"Re-read a few positions of unresolved {chain} coverage gaps. "
                    "CONTACTS PROVIDERS.",
                    contacts_providers=True,
                    lane=f"scan:{chain}",
                )
            )
    if w.auto_promote_enabled:
        jobs.append(
            Job(
                "auto_promote",
                timedelta(minutes=w.auto_promote_interval_minutes),
                lambda: _auto_promote(ctx),
                "Promote high-confidence open signals into the autonomous watchlist. Local database only.",
            )
        )
    if w.auto_research_enabled:
        jobs.append(
            Job(
                "auto_research",
                timedelta(minutes=w.auto_research_interval_minutes),
                lambda: _auto_research(ctx),
                "Run bounded local-AI/deterministic research on top unresearched signals.",
            )
        )
    if w.provider_health_enabled:
        jobs.append(
            Job(
                "provider_health",
                timedelta(minutes=w.provider_health_interval_minutes),
                lambda: _provider_health(ctx),
                "Probe configured RPC providers for identity and head health. CONTACTS PROVIDERS.",
                contacts_providers=True,
            )
        )
    if w.freshness_watchdog_enabled:
        jobs.append(
            Job(
                "freshness_watchdog",
                timedelta(minutes=w.freshness_watchdog_interval_minutes),
                lambda: _freshness_watchdog(ctx),
                "Check chain data freshness and raise deduplicated alerts when stale. Local database only.",
            )
        )
    if w.gap_backfill_enabled:
        bf_chains = ["ethereum"]
        if w.extra_evm_scan_enabled:
            for c in w.extra_evm_chains:
                if c not in bf_chains and c in ctx.settings.enabled_chains:
                    bf_chains.append(c)
        for bf_chain in bf_chains:
            jobs.append(
                Job(
                    f"{bf_chain}_gap_backfill",
                    timedelta(minutes=w.gap_backfill_interval_minutes),
                    lambda c=bf_chain: _gap_backfill(ctx, c),
                    f"Low-priority spare-budget fill of recorded {bf_chain} block gaps. CONTACTS PROVIDERS.",
                    contacts_providers=True,
                    lane=f"scan:{bf_chain}",
                )
            )
    if w.extra_evm_scan_enabled:
        for extra_chain in w.extra_evm_chains:
            jobs.append(
                Job(
                    f"{extra_chain}_scan",
                    timedelta(minutes=w.collector_interval_minutes),
                    lambda c=extra_chain: _extra_evm_scan(ctx, c),
                    f"Bounded finalized {extra_chain} block scan with jump-to-head lag protection. CONTACTS PROVIDERS.",
                    contacts_providers=True,
                    lane=f"scan:{extra_chain}",
                )
            )
    if w.worthy_wallets_enabled:
        jobs.append(
            Job(
                "worthy_wallets_refresh",
                timedelta(minutes=w.worthy_wallets_interval_minutes),
                lambda: _worthy_wallets_refresh(ctx),
                "Qualify worthy smart-money wallets (excluding CEX/DEX/MEV/wash/rug noise) and refresh opportunity leads.",
            )
        )
    if w.free_data_enrichment_enabled:
        jobs.append(
            Job(
                "free_data_enrichment",
                timedelta(minutes=w.free_data_enrichment_interval_minutes),
                lambda: _free_data_enrichment(ctx),
                "Fetch and persist zero-key non-RPC blockchain data (Ethplorer, Sourcify, GoPlus, "
                "DefiLlama, GeckoTerminal, DexScreener, RugCheck) into SQLite for unseen ML training.",
                contacts_providers=True,
            )
        )
    if w.catalyst_brief_enabled:
        jobs.append(
            Job(
                "catalyst_brief",
                timedelta(minutes=w.catalyst_brief_interval_minutes),
                lambda: _catalyst_brief(ctx),
                "Correlate zero-key off-chain catalysts with on-chain signals via local Ollama.",
            )
        )
    if w.free_data_enrichment_enabled:
        jobs.append(
            Job(
                "intel_market_refresh",
                timedelta(minutes=max(30, w.free_data_enrichment_interval_minutes)),
                lambda: _intel_market_refresh(ctx),
                "Refresh tracked new memecoins (DexScreener/GeckoTerminal) and wallet PnL "
                "snapshots with bounded retention. Separate intel DB; never blocks RPC ingestion. "
                "CONTACTS EXTERNAL SITES.",
                contacts_providers=True,
            )
        )
    return jobs


def _prices(ctx: AppContext) -> str:
    from bip.sources.client import SourceError

    if ctx.sources is None:
        return "skipped: sources are not set up"
    try:
        out = ctx.sources.refresh_prices(tuple(ctx.settings.enabled_chains))
    except SourceError as exc:
        return f"failed: {exc.code}"
    return f"{out['stored']} price(s) stored, {out['missing']} missing"


def _dune(ctx: AppContext) -> str:
    if ctx.sources is None:
        return "skipped: sources are not set up"
    out = ctx.sources.refresh_dune()["queries"]
    return (
        ", ".join(f"{q['query_id']}: {'ok' if q['ok'] else 'failed'}" for q in out) or "no queries"
    )


def _lake_export(ctx: AppContext) -> str:
    from bip.storage.lake.runtime import lake_runtime

    if not lake_runtime().available:
        return "skipped: pyarrow and duckdb are not installed"
    from bip.storage.lake.export import LakeExportBusyError, LakeExporter
    from bip.storage.paths import StorageRoot

    exporter = LakeExporter(ctx.repo, StorageRoot(ctx.settings.resolved_data_root), ctx.disk_guard)
    try:
        out = exporter.run()
    except LakeExportBusyError:
        return "skipped: an export is in progress"
    return ", ".join(f"{d['dataset']}: +{d['rows']}" for d in out["datasets"])


def _web_feeds(ctx: AppContext) -> str:
    from bip.web.service import FeedBusyError

    if ctx.web is None:
        return "skipped: web feeds are not configured"
    try:
        result = ctx.web.refresh()
    except FeedBusyError:
        return "skipped: a feed refresh is in progress"
    parts = [f"{f['outcome']} (+{f['new_items']})" for f in result["feeds"]]
    return f"{len(parts)} feed(s): " + ", ".join(parts)


def _processing_chains(ctx: AppContext) -> list[str]:
    """Chains whose stored data the local analysis jobs (memory, expansion) fold in.

    Ethereum and Solana as before, plus extra EVM chains (Base, Arbitrum, BNB) once their scan
    is switched on or once BIP already stores transactions or transfers for them.
    """
    out = ["ethereum", "solana"]
    w = ctx.settings.workers
    extra = [c for c in w.extra_evm_chains if c not in out]
    if not extra:
        return out
    if w.extra_evm_scan_enabled:
        return [*out, *extra]
    with ctx.repo.transaction() as conn:
        have = {
            str(c)
            for (c,) in conn.execute(
                select(schema.transactions.c.chain)
                .where(schema.transactions.c.chain.in_(extra))
                .distinct()
            ).all()
        } | {
            str(c)
            for (c,) in conn.execute(
                select(schema.transfers.c.chain)
                .where(schema.transfers.c.chain.in_(extra))
                .distinct()
            ).all()
        }
    return [*out, *(c for c in extra if c in have)]


def _memory(ctx: AppContext) -> str:
    from bip.intel.memory import MemoryBusyError

    parts: list[str] = []
    for chain in _processing_chains(ctx):
        if chain in ("ethereum", "solana") and chain not in ctx.settings.enabled_chains:
            continue
        try:  # one chain failing must not stop the other
            r = ctx.memory.refresh(chain)
        except MemoryBusyError:
            return "skipped: a memory refresh is in progress"
        except Exception as exc:  # noqa: BLE001 - reported in the job detail
            parts.append(f"{chain}: failed ({type(exc).__name__})")
            continue
        parts.append(
            f"{chain}: {r['entities_touched']} entities, {r['facts_new']} new, "
            f"{r['facts_changed']} changed facts"
        )
    return "; ".join(parts)


def _continuous_training(ctx: AppContext) -> str:
    from bip.ml.continuous import ContinuousTraining
    from bip.ml.runtime import MLUnavailableError

    run = ContinuousTraining(ctx.repo, ctx.settings, ctx.trainer, ctx.classifier, ctx.ranking)
    from sqlalchemy import func, select
    from bip.db import schema as _schema
    configured = ctx.settings.ml.continuous_training_chains
    chains = [c for c in configured if c in ctx.settings.enabled_chains]
    parts: list[str] = []
    # the same locks as the manual training and ranking routes
    if not ctx.train_lock.acquire(blocking=False):
        return "skipped: a training run is in progress"
    try:
        trained_chains: list[str] = []
        for chain in chains:
            with ctx.repo.transaction() as _conn:
                _n = int(_conn.execute(select(func.count(_schema.wallet_labels.c.id)).where(_schema.wallet_labels.c.chain == chain)).scalar() or 0)
            if _n < ctx.settings.ml.min_labelled_wallets:
                parts.append(f"{chain}: skipped (unlabelled: {_n} labels)")
                continue
            trained_chains.append(chain)
            try:  # one chain failing must not stop the other
                parts.append(f"{chain}: {run.run_wallet(chain)['decision']}")
            except MLUnavailableError:
                return "skipped: the ML runtime is not installed"
            except Exception as exc:  # noqa: BLE001 - reported in the job detail
                parts.append(f"{chain}: failed ({type(exc).__name__})")
    finally:
        ctx.train_lock.release()
    if ctx.analysis_lock.acquire(blocking=False):
        try:
            decisions = run.run_ranking(trained_chains or chains)
            parts.append(f"ranking: {', '.join(d['decision'] for d in decisions)}")
        finally:
            ctx.analysis_lock.release()
    else:
        parts.append("ranking: skipped (an analysis is running)")
    # 5-role Unseen ML Suite: local data only, ~1 minute, artifacts overwritten in place.
    if not ctx.train_lock.acquire(blocking=False):
        parts.append("unseen_suite: skipped (a training run is in progress)")
    else:
        try:
            from bip.ml.unseen_trainer import UnseenMLSuite

            suite = UnseenMLSuite(ctx.repo, ctx.settings).train_all("ethereum")
            statuses = [str(r.get("status")) for r in suite["roles"].values()]
            parts.append(
                f"unseen_suite: {statuses.count('trained')}/{len(statuses)} role(s) trained"
            )
        except MLUnavailableError:
            parts.append("unseen_suite: skipped (the ML runtime is not installed)")
        except Exception as exc:  # noqa: BLE001 - reported in the job detail
            parts.append(f"unseen_suite: failed ({type(exc).__name__})")
        finally:
            ctx.train_lock.release()
    return "; ".join(parts)


def _expand(ctx: AppContext) -> str:
    if not ctx.discovery_lock.acquire(blocking=False):
        return "skipped: a discovery pass is in progress"
    try:
        parts: list[str] = []
        for chain in _processing_chains(ctx):
            if chain in ("ethereum", "solana") and chain not in ctx.settings.enabled_chains:
                continue
            for policy in ("shared_neighbourhood", "deployer_network"):
                r = ctx.expansion.run(policy, chain)
                stats = next(iter(r["detectors"].values()))
                parts.append(f"{chain}/{policy}: {stats['created']} new candidate(s)")
        return "; ".join(parts)
    finally:
        ctx.discovery_lock.release()


def _bounded(ctx: AppContext, run: Callable[[], dict[str, Any]]) -> str:
    from bip.api.deps import INGEST_RESERVE_BYTES

    try:
        ctx.disk_guard.require(INGEST_RESERVE_BYTES)
    except StorageLimitError as exc:
        return f"skipped: storage guard refused ({exc})"
    if not ctx.ingest_lock.acquire(blocking=False):
        return "skipped: an ingestion run is in progress"
    try:
        m = run()
    finally:
        ctx.ingest_lock.release()
    return f"{m['chain']} {m['worker']} {m['status']}: {m['message']}"[:300]


def _bounded_chain(ctx: AppContext, chain: str, run: Callable[[], dict[str, Any]]) -> str:
    from bip.api.deps import INGEST_RESERVE_BYTES

    try:
        ctx.disk_guard.require(INGEST_RESERVE_BYTES)
    except StorageLimitError as exc:
        return f"skipped: storage guard refused ({exc})"
    lock = ctx.chain_lock(chain)
    if not lock.acquire(blocking=False):
        return f"skipped: a {chain} ingestion run is in progress"
    try:
        m = run()
    finally:
        lock.release()
    return f"{m['chain']} {m['worker']} {m['status']}: {m['message']}"[:300]


def _discovery(ctx: AppContext) -> str:
    if not ctx.discovery_lock.acquire(blocking=False):
        return "skipped: a discovery pass is already running"
    try:
        result = ctx.discovery.run()
    finally:
        ctx.discovery_lock.release()
    created = sum(d["created"] for d in result["detectors"].values())
    merged = sum(d["merged"] for d in result["detectors"].values())
    return (
        f"{result['status']}: {created} new, {merged} merged, {result['expired']} expired, "
        f"{result['alerts_created']} alerts"
    )


def _relationships(ctx: AppContext) -> str:
    # the same lock as the rebuild route and discovery: never two rebuilds, nor a rebuild while
    # discovery or expansion reads the relationships it rewrites
    if not ctx.discovery_lock.acquire(blocking=False):
        return "skipped: a discovery task is already running"
    try:
        summary = ctx.relationships.rebuild()
    finally:
        ctx.discovery_lock.release()
    totals = {"created": 0, "updated": 0, "invalidated": 0}
    for per_kind in summary["chains"].values():
        for stats in per_kind.values():
            for key in totals:
                totals[key] += stats[key]
    capped = sum(
        1
        for per_kind in summary["chains"].values()
        for s in per_kind.values()
        if s["row_cap_reached"]
    )
    return (
        f"{totals['created']} new, {totals['updated']} refreshed, {totals['invalidated']} "
        f"invalidated; {capped} scan(s) hit the row cap"
    )


def _maintenance(ctx: AppContext) -> str:
    w = ctx.settings.workers
    now = ctx.discovery.now()
    parts: list[str] = []
    parts.append(f"audit -{ctx.auth.prune_audit()}")
    pruned = ctx.discovery.prune(older_than_days=w.closed_signal_retention_days)
    parts.append(f"signals -{pruned['signals_deleted']}")
    runs, ie, se = schema.discovery_runs, schema.ingestion_errors, schema.sessions
    jr = schema.job_runs
    with ctx.repo.transaction() as conn:
        keep = select(runs.c.id).order_by(runs.c.id.desc()).limit(DISCOVERY_RUNS_KEPT)
        parts.append(
            f"discovery_runs -{conn.execute(delete(runs).where(runs.c.id.not_in(keep))).rowcount}"
        )
        old_errors = conn.execute(
            delete(ie).where(ie.c.occurred_at < now - timedelta(days=CLOSED_ERROR_RETENTION_DAYS))
        ).rowcount
        parts.append(f"ingestion_errors -{old_errors}")
        parts.append(f"sessions -{conn.execute(delete(se).where(se.c.expires_at < now)).rowcount}")
        history = conn.execute(
            delete(jr).where(jr.c.started_at < now - timedelta(days=w.job_history_days))
        ).rowcount
        parts.append(f"job_runs -{history}")
    with ctx.repo.engine.connect() as conn:
        conn.exec_driver_sql("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.exec_driver_sql("PRAGMA optimize")
    parts.append("wal checkpointed")
    return "; ".join(parts)


def _backup(backups: BackupService, keep: int) -> str:
    info = backups.create()
    removed = backups.prune(keep)
    return f"{info.name} ({info.size_bytes} bytes); pruned {len(removed)}"


def _chain_scan(ctx: AppContext) -> str:
    from bip.api.deps import INGEST_RESERVE_BYTES

    try:
        ctx.disk_guard.require(INGEST_RESERVE_BYTES)
    except StorageLimitError as exc:
        return f"skipped: storage guard refused ({exc})"
    lock = ctx.chain_lock("ethereum")
    if not lock.acquire(blocking=False):
        return "skipped: an ethereum ingestion run is in progress"
    try:
        m = ctx.collector.run()
    finally:
        lock.release()
    return (
        f"{m['status']}: {m['blocks_scanned']} block(s), {m['contract_creations_stored']} "
        f"creation(s), {m['large_transfers_stored']} large transfer(s)"
    )


def _solana_scan(ctx: AppContext) -> str:
    from bip.api.deps import INGEST_RESERVE_BYTES

    try:
        ctx.disk_guard.require(INGEST_RESERVE_BYTES)
    except StorageLimitError as exc:
        return f"skipped: storage guard refused ({exc})"
    lock = ctx.chain_lock("solana")
    if not lock.acquire(blocking=False):
        return "skipped: a solana ingestion run is in progress"
    try:
        m = ctx.solana_collector.run()
    finally:
        lock.release()
    return (
        f"{m['status']}: {m['slots_scanned']} slot(s), {m['mints_found']} mint(s), "
        f"{m['programs_found']} program(s), {m['pools_found']} pool(s)"
    )


def _refresh(ctx: AppContext) -> str:
    from bip.api.deps import INGEST_RESERVE_BYTES

    try:
        ctx.disk_guard.require(INGEST_RESERVE_BYTES)
    except StorageLimitError as exc:
        return f"skipped: storage guard refused ({exc})"
    if not ctx.ingest_lock.acquire(blocking=False):
        return "skipped: an ingestion run is in progress"
    try:
        we, ir = schema.watchlist_entries, schema.ingestion_runs
        last = (
            select(ir.c.chain, ir.c.address, func.max(ir.c.started_at).label("last"))
            .group_by(ir.c.chain, ir.c.address)
            .subquery()
        )
        with ctx.repo.transaction() as conn:
            targets = conn.execute(
                select(we.c.chain, we.c.address)
                .distinct()
                .outerjoin(last, (last.c.chain == we.c.chain) & (last.c.address == we.c.address))
                .order_by(last.c.last.asc().nulls_first())
                .limit(ctx.settings.workers.watchlist_refresh_wallets_per_tick)
            ).all()
        outcomes = [
            str(ctx.ingestor.store.get_run(ctx.ingestor.run(str(c), str(a), None))["status"])  # type: ignore[index]
            for c, a in targets
        ]
    finally:
        ctx.ingest_lock.release()
    return f"{len(outcomes)} wallet(s): {', '.join(outcomes) or 'none on any watchlist'}"


def _auto_promote(ctx: AppContext) -> str:
    from bip.ops.autonomy import run_auto_promote

    r = run_auto_promote(ctx)
    if r.get("skipped_cap"):
        return f"skipped: watchlist at cap ({r['total_entries']} entries)"
    return (
        f"promoted {r['promoted']}, skipped_existing {r['skipped_existing']}, "
        f"total_entries {r['total_entries']}"
    )


def _auto_research(ctx: AppContext) -> str:
    from bip.ops.autonomy import run_auto_research

    r = run_auto_research(ctx)
    mode = "llm" if r["use_llm"] else "deterministic"
    suffix = " (busy)" if r["busy"] else ""
    return (
        f"{mode}: started {r['started']}, completed {r['completed']}, "
        f"cooldown {r['skipped_cooldown']}{suffix}"
    )


def _provider_health(ctx: AppContext) -> str:
    from bip.ops.autonomy import run_provider_health

    r = run_provider_health(ctx)
    return (
        f"checked {r['checked']}: {r['healthy']} healthy, "
        f"{r['failed']} failed, {r['skipped']} skipped"
    )


def _freshness_watchdog(ctx: AppContext) -> str:
    from bip.ops.autonomy import run_freshness_watchdog

    r = run_freshness_watchdog(ctx)
    stale = ", ".join(r["stale_chains"]) or "none"
    return (
        f"checked {r['checked_chains']} chain(s), stale: {stale}, "
        f"alerts_created: {r['alerts_created']}"
    )


def _gap_backfill(ctx: AppContext, chain: str = 'ethereum') -> str:
    from bip.ingest.gap_backfill import LowPriorityGapBackfill

    lock = ctx.chain_lock(chain)
    if not lock.acquire(blocking=False):
        return f"skipped: a {chain} ingestion run is in progress"
    try:
        w = ctx.settings.workers
        worker = LowPriorityGapBackfill(
            ctx.router,
            ctx.repo,
            ctx.settings,
            chain=chain,
            max_blocks_per_run=w.gap_backfill_max_blocks_per_run,
            max_rpc_calls_per_run=w.gap_backfill_max_rpc_calls_per_run,
            min_spare_budget_ratio=w.gap_backfill_min_spare_budget_ratio,
        )
        return worker.run().summary()
    finally:
        lock.release()


def _extra_evm_scan(ctx: AppContext, chain: str) -> str:
    from bip.api.deps import INGEST_RESERVE_BYTES
    from bip.ingest.collector import ChainCollector

    try:
        ctx.disk_guard.require(INGEST_RESERVE_BYTES)
    except StorageLimitError as exc:
        return f"skipped: storage guard refused ({exc})"
    lock = ctx.chain_lock(chain)
    if not lock.acquire(blocking=False):
        return f"skipped: a {chain} ingestion run is in progress"
    try:
        res = ChainCollector(ctx.router, ctx.repo, ctx.settings, chain=chain).run()
    finally:
        lock.release()
    return f"{chain}: status={res.get('status')} blocks={res.get('blocks_scanned', 0)}"


def _catalyst_brief(ctx: AppContext) -> str:
    from bip.research.catalyst_brief import CatalystBriefPipeline
    from bip.research.llm import build_provider
    from bip.sources.free_data import FreeDataHub

    hub = FreeDataHub()
    llm = build_provider(ctx.settings.ai)
    pipeline = CatalystBriefPipeline(hub, llm)
    brief = pipeline.generate_brief([])
    return f"brief model={brief.model_used} catalysts={brief.catalysts_considered} leads={len(brief.correlated_leads)}"


def _worthy_wallets_refresh(ctx: AppContext) -> str:
    from bip.ops.autonomy import run_worthy_wallets_refresh

    r = run_worthy_wallets_refresh(ctx)
    return (
        f"qualified={r['qualified_wallets']}, excluded={r['excluded_noise']}, "
        f"promoted={r['promoted']}, opps={r['opportunities_persisted']}"
    )


def _free_data_enrichment(ctx: AppContext) -> str:
    from bip.sources.free_data_store import FreeDataStore

    store = FreeDataStore(ctx.repo, ctx.settings)
    mkt = store.ingest_market_and_token_snapshots(max_tokens=16)
    wal = store.enrich_wallets(
        chain="ethereum",
        limit=ctx.settings.workers.free_data_enrichment_wallets_per_run,
        try_blockscout=False,
        write_wallet_labels=True,
    )
    traced_count = 0
    try:
        from bip.intel.source_tracer import SourceWalletTracer

        tracer = SourceWalletTracer(ctx.repo, ctx.settings)
        tr_res = tracer.trace_watchlist_high_volume(
            chain="ethereum",
            min_tx_count=10_000,
            max_wallets=4,
            max_hops=3,
            persist=True,
            use_external=True,
            only_untraced=True,
        )
        traced_count = int(tr_res.get("high_volume_traced") or 0)
    except Exception:
        traced_count = 0
    pruned = store.prune_old_snapshots()
    return (
        f"snapshots={mkt['snapshots']}, token_samples={mkt['token_samples']}, "
        f"wallets_enriched={wal['enriched']} (contracts={wal['contracts_found']}, eoas={wal['eoas_found']}), "
        f"high_vol_traced={traced_count}, pruned={pruned['snapshots_pruned']}"
    )


def _web_intel_crawl(ctx: AppContext) -> str:
    if ctx.web_intel is None:
        return "skipped: web_intel service unavailable"
    res = ctx.web_intel.crawl_due_sources(
        max_sources=ctx.settings.workers.web_intel_sources_per_run,
    )
    return f"crawled {res['sources_crawled']} source(s)"


def _intel_market_refresh(ctx: AppContext) -> str:
    from bip.intel.memecoin_tracker import MemecoinTracker, operational_db_path
    from bip.intel.wallet_pnl import WalletPnlEngine

    root = ctx.settings.resolved_data_root
    bip_db = operational_db_path(ctx.settings)
    parts: list[str] = []
    try:
        m = MemecoinTracker(root, bip_db).refresh()
        parts.append(f"memecoins={m.get('stored', m.get('status'))}")
    except Exception as exc:  # noqa: BLE001 - reported in the job detail
        parts.append(f"memecoins failed ({type(exc).__name__})")
    try:
        p = WalletPnlEngine(root, bip_db).refresh_leaderboard()
        parts.append(f"pnl_wallets={p.get('wallets_computed', p.get('status'))}")
    except Exception as exc:  # noqa: BLE001 - reported in the job detail
        parts.append(f"pnl failed ({type(exc).__name__})")
    try:
        from bip.intel.market_overview import MarketOverview
        from bip.intel.wallet_activity import WalletActivity
        from bip.intel.whale_positions import WhalePositions

        a = WalletActivity(root, bip_db).refresh_cache()
        parts.append(f"wallet_activity={a.get('wallets_cached')}")
        w = WhalePositions(root, bip_db).snapshot()
        parts.append(f"whales={w.get('whales')}")
        MarketOverview(root, bip_db).overview(record=True)
        parts.append("market_history=recorded")
    except Exception as exc:  # noqa: BLE001 - reported in the job detail
        parts.append(f"tracking failed ({type(exc).__name__})")
    return ", ".join(parts)


def _classification_refresh(ctx: AppContext) -> str:
    from bip.classification.pipeline import refresh

    stats = refresh(ctx.repo.engine)
    return (
        f"subjects={stats.get('subjects_created', 0)} "
        f"evidence={stats.get('evidence_items', 0)} "
        f"unknowns={stats.get('unknown_observations', 0)}"
    )

"""Autonomous intelligence jobs (Phase 2): auto-promotion, local-AI triage,
scheduled provider health probes, and data-freshness watchdog.

Every job is bounded by explicit settings (per-run caps, cooldowns, entry limits),
off by default, and registered by build_jobs() when enabled.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

from sqlalchemy import func, select

from bip.chains.common import integer
from bip.chains.ethereum.parse import quantity
from bip.chains.identity import EXPECTED_IDENTITY, identity_matches
from bip.contracts.blockchain import is_evm_chain
from bip.core.exceptions import BIPError
from bip.core.logging import get_logger
from bip.db import schema
from bip.db.errors import InvalidRecordError
from bip.db.types import utcnow
from bip.discovery.detectors import DetectorInfo, DetectorOutput, RawCandidate
from bip.discovery.worthy_wallets import discover_worthy_wallets, is_known_noise_address
from bip.intel import opportunities
from bip.providers.state import HealthCheckRecord
from bip.research.engine import BusyError, ResearchRequest
from bip.router.router import NoEligibleProviderError
from bip.security.secrets import redact_text

if TYPE_CHECKING:
    from bip.api.deps import AppContext

log = get_logger("bip.ops.autonomy")

WATCHDOG_DETECTOR_ID = "freshness_watchdog"
WATCHDOG_VERSION = "1"
WATCHDOG_RULE_NAME = "autonomous-freshness-watchdog"


class _WatchdogProducer:
    """Detector-shaped wrapper so freshness alerts reuse DiscoveryService storage and alerting."""

    def __init__(self) -> None:
        self.info = DetectorInfo(
            id=WATCHDOG_DETECTOR_ID,
            version=WATCHDOG_VERSION,
            family="wallet_activity",
            title="Chain data freshness watchdog",
            method="Checks latest stored block timestamp and live collector checkpoint age per chain.",
            data_required="blocks and ingestion_checkpoints tables",
            coverage="all enabled chains in settings.enabled_chains",
            limitations="only checks local database freshness and collector checkpoints",
            refresh="scheduled by the freshness_watchdog job",
            cost="local database only",
            confidence_cap=1.0,
            chains=("ethereum", "solana"),
            as_of_capable=False,
        )


def _ensure_watchlist(ctx: AppContext, name: str) -> int:
    for wl in ctx.repo.list_watchlists():
        if wl.name == name:
            return wl.id
    created = ctx.repo.create_watchlist(
        name,
        "System-managed watchlist of high-confidence autonomous discovery signals.",
    )
    return created.id


def _prune_contract_entries(ctx: AppContext, watchlist_id: int) -> int:
    """Drop automatically added entries later verified to be smart contracts."""
    t = schema.wallet_labels
    with ctx.repo.transaction() as conn:
        contracts = {
            (str(r.chain), str(r.address).lower())
            for r in conn.execute(
                select(t.c.chain, t.c.address).where(
                    t.c.label == "smart_contract", t.c.value.is_(True)
                )
            )
        }
    pruned = 0
    for entry in ctx.repo.get_watchlist(watchlist_id).entries:
        automatic = (entry.note or "").startswith(("auto-promoted", "worthy-wallet"))
        if automatic and (entry.chain, entry.address.lower()) in contracts:
            ctx.repo.remove_watchlist_entry(watchlist_id, entry.id)
            pruned += 1
    return pruned


def run_auto_promote(ctx: AppContext) -> dict[str, Any]:
    """Promote high-confidence unpromoted open signals into the autonomous watchlist."""
    w = ctx.settings.workers
    wl_id = _ensure_watchlist(ctx, w.auto_promote_watchlist_name)
    pruned = _prune_contract_entries(ctx, wl_id)
    wl = ctx.repo.get_watchlist(wl_id)
    existing = {(e.chain, e.address.lower()) for e in wl.entries}
    total_entries = len(wl.entries)
    remaining = max(0, w.auto_promote_max_watchlist_entries - total_entries)
    if remaining == 0:
        # Rotate out oldest stale auto-promoted entries (>14d) so the watchlist does not stall.
        cutoff = (datetime.now(timezone.utc) - timedelta(days=14)).isoformat()
        stale = sorted([e for e in wl.entries if (e.note or '').startswith(('auto-promoted', 'from signal ')) and str(getattr(e, 'added_at', getattr(e, 'created_at', ''))) < cutoff], key=lambda e: str(getattr(e, 'added_at', getattr(e, 'created_at', ''))))[: w.auto_promote_max_per_run]
        if stale:
            with ctx.repo.transaction() as conn:
                conn.execute(schema.watchlist_entries.delete().where(schema.watchlist_entries.c.id.in_([e.id for e in stale])))
            wl = ctx.repo.get_watchlist(wl_id)
            existing = {(e.chain, e.address.lower()) for e in wl.entries}
            total_entries = len(wl.entries)
            remaining = max(0, w.auto_promote_max_watchlist_entries - total_entries)
    if remaining == 0:
        return {
            "watchlist_id": wl_id,
            "promoted": 0,
            "skipped_existing": 0,
            "skipped_invalid": 0,
            "skipped_cap": True,
            "pruned_contracts": pruned,
            "total_entries": total_entries,
        }

    s = schema.signals
    with ctx.repo.transaction() as conn:
        rows = (
            conn.execute(
                select(
                    s.c.id,
                    s.c.chain,
                    s.c.subject_kind,
                    s.c.subject_ref,
                    s.c.score,
                    s.c.confidence,
                    s.c.title,
                )
                .where(
                    s.c.status == "open",
                    s.c.promoted_to.is_(None),
                    s.c.subject_kind == "wallet",
                    s.c.detector_id != WATCHDOG_DETECTOR_ID,
                    s.c.score >= w.auto_promote_min_score,
                    s.c.confidence >= w.auto_promote_min_confidence,
                )
                .order_by(s.c.score.desc(), s.c.id.asc())
                .limit(w.auto_promote_max_per_run * 4)
            )
            .mappings()
            .all()
        )

    promoted = 0
    skipped_existing = 0
    skipped_invalid = 0
    limit = min(w.auto_promote_max_per_run, remaining)

    for row in rows:
        if promoted >= limit:
            break
        chain = str(row["chain"])
        ref = str(row["subject_ref"])
        key = (chain, ref.lower())
        if key in existing:
            skipped_existing += 1
            continue
        if is_known_noise_address(chain, ref) is not None:
            skipped_invalid += 1
            continue
        with ctx.repo.transaction() as conn:
            is_contract = conn.execute(
                select(schema.wallet_labels.c.id).where(
                    schema.wallet_labels.c.chain == chain,
                    func.lower(schema.wallet_labels.c.address) == ref.lower(),
                    schema.wallet_labels.c.label == "smart_contract",
                    schema.wallet_labels.c.value.is_(True),
                ).limit(1)
            ).first()
        if is_contract is not None:
            skipped_invalid += 1
            continue
        note = (
            f"auto-promoted (score={float(row['score']):.1f}, "
            f"conf={float(row['confidence']):.2f}): {row['title']}"
        )[:500]
        try:
            ctx.discovery.promote_to_watchlist(int(row["id"]), wl_id, note)
        except (InvalidRecordError, BIPError):
            skipped_invalid += 1
            continue
        existing.add(key)
        promoted += 1
        total_entries += 1

    return {
        "watchlist_id": wl_id,
        "promoted": promoted,
        "skipped_existing": skipped_existing,
        "skipped_invalid": skipped_invalid,
        "skipped_cap": False,
        "pruned_contracts": pruned,
        "total_entries": total_entries,
    }


def run_auto_research(ctx: AppContext, *, now: datetime | None = None) -> dict[str, Any]:
    """Run bounded local-AI (or deterministic) research on top unresearched signals."""
    w = ctx.settings.workers
    ts = now or utcnow()
    cutoff = ts - timedelta(hours=w.auto_research_cooldown_hours)
    use_llm = ctx.settings.ai.provider != "none"

    s = schema.signals
    rr = schema.research_runs
    with ctx.repo.transaction() as conn:
        candidates = (
            conn.execute(
                select(
                    s.c.id,
                    s.c.chain,
                    s.c.subject_kind,
                    s.c.subject_ref,
                    s.c.detector_id,
                    s.c.score,
                    s.c.title,
                )
                .where(
                    s.c.status.in_(("open", "promoted")),
                    s.c.subject_kind != "asset",
                    s.c.detector_id != WATCHDOG_DETECTOR_ID,
                    s.c.score >= w.auto_research_min_score,
                )
                .order_by(s.c.score.desc(), s.c.last_seen_at.desc(), s.c.id.asc())
                .limit(w.auto_research_max_per_run * 6)
            )
            .mappings()
            .all()
        )
        recent_rows = conn.execute(
            select(rr.c.chain, rr.c.address).where(
                (rr.c.created_at >= cutoff) | (rr.c.state.in_(("queued", "running")))
            )
        ).all()

    cooled = {(str(c), str(a).lower()) for c, a in recent_rows}
    started = 0
    completed = 0
    skipped_cooldown = 0
    skipped_invalid = 0
    busy = False
    run_keys: list[str] = []

    for row in candidates:
        if started >= w.auto_research_max_per_run:
            break
        chain = str(row["chain"])
        ref = str(row["subject_ref"])
        key = (chain, ref.lower())
        if key in cooled:
            skipped_cooldown += 1
            continue
        question = (
            f"Autonomous triage for signal #{row['id']} ({row['detector_id']}, "
            f"score {float(row['score']):.1f}): {row['title']}. "
            "Summarize observed evidence, wallet behaviour, counterparties, and key risks."
        )[:1000]
        try:
            req = ResearchRequest(
                chain=chain,
                address=ref,
                question=question,
                use_llm=use_llm,
            )
            run_key = ctx.research.start(req, wait=True)
        except BusyError:
            busy = True
            break
        except (InvalidRecordError, ValueError):
            skipped_invalid += 1
            continue
        started += 1
        cooled.add(key)
        run_keys.append(run_key)
        try:
            run_info = ctx.research.get(run_key, detail=False)
            if run_info.get("state") in ("completed", "completed_with_limitations"):
                completed += 1
        except BIPError:
            pass

    return {
        "started": started,
        "completed": completed,
        "skipped_cooldown": skipped_cooldown,
        "skipped_invalid": skipped_invalid,
        "busy": busy,
        "use_llm": use_llm,
        "run_keys": run_keys,
    }


def run_provider_health(ctx: AppContext) -> dict[str, Any]:
    """Probe all configured RPC providers (network identity + head position) and refresh state."""
    checked = 0
    healthy = 0
    failed = 0
    skipped = 0
    results: dict[str, str] = {}

    for spec in ctx.registry.all():
        if not spec.has_adapter or not spec.chains:
            skipped += 1
            continue
        chain = spec.chains[0]
        if chain not in ctx.settings.enabled_chains or chain not in EXPECTED_IDENTITY:
            skipped += 1
            continue
        started = time.monotonic()
        ok, outcome, detail = False, "error", None
        head_block = head_slot = None
        observed = None
        try:
            identity = ctx.router.call(
                chain, EXPECTED_IDENTITY[chain].method, [], provider_id=spec.id
            )
            observed = str(identity.result)[:100]
            if not identity_matches(chain, identity.result):
                outcome, detail = "network_mismatch", f"expected {EXPECTED_IDENTITY[chain].label}"
            elif is_evm_chain(chain):
                head = ctx.router.call(chain, "eth_blockNumber", [], provider_id=spec.id)
                head_block = quantity(head.result, "eth_blockNumber")
                ok, outcome = True, "ok"
            else:
                head = ctx.router.call(
                    chain, "getSlot", [{"commitment": "finalized"}], provider_id=spec.id
                )
                head_slot = integer(head.result, "getSlot")
                ok, outcome = True, "ok"
        except NoEligibleProviderError as exc:
            reason = exc.reasons.get(spec.id, "not usable")
            if reason in ("unconfigured", "disabled", "not configured"):
                skipped += 1
                continue
            outcome, detail = "not_usable", redact_text(f"{spec.id}: {reason}")[:300]
        except BIPError as exc:
            outcome, detail = type(exc).__name__, redact_text(str(exc))[:300]

        record = HealthCheckRecord(
            provider_id=spec.id,
            checked_at=utcnow(),
            ok=ok,
            latency_ms=int((time.monotonic() - started) * 1000),
            outcome=outcome,
            detail=detail,
            observed_network=observed,
            head_block=head_block,
            head_slot=head_slot,
        )
        ctx.provider_state.record_health_check(record)
        if ok:
            healthy += 1
            ctx.ingestor.store.record_network_observation(
                chain=chain,
                network=spec.network or "",
                provider_id=spec.id,
                identity=EXPECTED_IDENTITY[chain].label,
                head_block=head_block,
                head_slot=head_slot,
                commitment="finalized" if chain == "solana" else None,
            )
        else:
            failed += 1
        checked += 1
        results[spec.id] = outcome

    return {
        "checked": checked,
        "healthy": healthy,
        "failed": failed,
        "skipped": skipped,
        "results": results,
    }


def _ensure_watchdog_rule(ctx: AppContext) -> None:
    existing = [r for r in ctx.discovery.list_rules() if r["name"] == WATCHDOG_RULE_NAME]
    if not existing:
        ctx.discovery.create_rule(
            WATCHDOG_RULE_NAME,
            min_severity="high",
            min_score=65.0,
            families=(),
            chains=(),
            enabled=True,
        )


def run_freshness_watchdog(ctx: AppContext, *, now: datetime | None = None) -> dict[str, Any]:
    """Check stored chain freshness and collector health; raise deduplicated alerts when stale."""
    w = ctx.settings.workers
    ts = now or utcnow()
    stale_limit = timedelta(hours=w.freshness_stale_hours)
    cooldown = timedelta(hours=w.freshness_alert_cooldown_hours)
    cooldown_s = max(3600, w.freshness_alert_cooldown_hours * 3600)
    bucket = int(ts.timestamp() // cooldown_s)

    b = schema.blocks
    ic = schema.ingestion_checkpoints
    sig = schema.signals
    al = schema.alerts

    stale_chains: list[str] = []
    status_by_chain: dict[str, dict[str, Any]] = {}
    alerts_created = 0
    producer = _WatchdogProducer()

    for chain in ctx.settings.enabled_chains:
        with ctx.repo.transaction() as conn:
            latest_block_at = conn.execute(
                select(func.max(b.c.stored_at)).where(b.c.chain == chain)
            ).scalar_one()
            cp = (
                conn.execute(
                    select(
                        ic.c.status,
                        ic.c.last_committed_at,
                        ic.c.last_error_category,
                        ic.c.cursor,
                    ).where(
                        ic.c.chain == chain,
                        ic.c.stream == "collector",
                        ic.c.direction == "live",
                    )
                )
                .mappings()
                .first()
            )
            recent_alert = conn.execute(
                select(func.count(al.c.id))
                .select_from(al.join(sig, al.c.signal_id == sig.c.id))
                .where(
                    sig.c.detector_id == WATCHDOG_DETECTOR_ID,
                    sig.c.chain == chain,
                    al.c.created_at >= ts - cooldown,
                )
            ).scalar_one()

        cp_committed = cp["last_committed_at"] if cp is not None else None
        cp_status = str(cp["status"]) if cp is not None else "missing"
        cp_error = str(cp["last_error_category"]) if (cp and cp["last_error_category"]) else None

        timestamps = [t for t in (latest_block_at, cp_committed) if t is not None]
        latest_ts = max(timestamps) if timestamps else None
        age_hours = round((ts - latest_ts).total_seconds() / 3600.0, 2) if latest_ts else None

        is_stale = (
            latest_ts is None
            or (ts - latest_ts) > stale_limit
            or cp_status in ("blocked", "error", "failed")
        )
        status_by_chain[chain] = {
            "stale": is_stale,
            "age_hours": age_hours,
            "checkpoint_status": cp_status,
            "last_error": cp_error,
        }
        if not is_stale:
            continue

        stale_chains.append(chain)
        if int(recent_alert or 0) > 0:
            status_by_chain[chain]["alert"] = "cooldown"
            continue

        _ensure_watchdog_rule(ctx)
        reason = (
            f"no stored blocks or collector commits for {chain}"
            if latest_ts is None
            else (
                f"{chain} collector status={cp_status} ({cp_error})"
                if cp_status in ("blocked", "error", "failed")
                else f"{chain} data is {age_hours:.1f}h old (threshold {w.freshness_stale_hours}h)"
            )
        )
        candidate = RawCandidate(
            detector_id=WATCHDOG_DETECTOR_ID,
            detector_version=WATCHDOG_VERSION,
            family="wallet_activity",
            chain=chain,
            subject_kind="asset",
            subject_ref=chain,
            title=f"Stale {chain} data: {reason}"[:180],
            key=f"freshness:{chain}:{bucket}",
            observed_at=ts,
            tx_ids=[],
            magnitude=0.95,
            baseline_reliability=1.0,
            confidence_cap=1.0,
            explanation={
                "reason": reason,
                "age_hours": age_hours,
                "threshold_hours": w.freshness_stale_hours,
                "checkpoint_status": cp_status,
                "last_error": cp_error,
            },
            evidence_finalized=True,
        )
        res = ctx.discovery.run_producer(
            producer,
            DetectorOutput([candidate], rows_scanned=1, truncated=False),
            chain,
            {"producer": WATCHDOG_DETECTOR_ID, "reason": reason},
        )
        created_n = int(res.get("alerts_created", 0))
        alerts_created += created_n
        status_by_chain[chain]["alert"] = "created" if created_n else "signal_only"

    return {
        "checked_chains": len(ctx.settings.enabled_chains),
        "stale_chains": stale_chains,
        "alerts_created": alerts_created,
        "status_by_chain": status_by_chain,
    }


def run_worthy_wallets_refresh(ctx: AppContext, *, include_free_feeds: bool = False) -> dict[str, Any]:
    """Qualify worthy wallets from stored data and refresh opportunity research leads."""
    report = discover_worthy_wallets(
        ctx.repo,
        min_score=55.0,
        limit=25,
        include_free_feeds=include_free_feeds,
    )
    opp_persisted: dict[str, int] = {}
    for chain in ctx.settings.enabled_chains:
        try:
            ev = opportunities.evaluate(ctx.repo, chain)
            cands = ev.get("candidates") or []
            opp_persisted[chain] = opportunities.persist(ctx.repo, chain, cands) if cands else 0
        except Exception as exc:
            log.warning("opportunities_refresh_failed", chain=chain, error=str(exc))
            opp_persisted[chain] = 0

    w = ctx.settings.workers
    wl_id = _ensure_watchlist(ctx, w.auto_promote_watchlist_name)
    wl = ctx.repo.get_watchlist(wl_id)
    existing = {(e.chain, e.address.lower()) for e in wl.entries}
    remaining = max(0, w.auto_promote_max_watchlist_entries - len(wl.entries))
    promoted = 0
    for item in report.get("wallets", []):
        if promoted >= min(w.auto_promote_max_per_run, remaining):
            break
        if item.get("tier") not in ("ELITE", "WORTHY"):
            continue
        chain = str(item["chain"])
        addr = str(item["address"])
        key = (chain, addr.lower())
        if key in existing or is_known_noise_address(chain, addr) is not None:
            continue
        note = (
            f"worthy-wallet ({item['tier']}, score={float(item['score']):.1f}, "
            f"tokens={item['metrics'].get('distinct_tokens', 0)})"
        )[:500]
        try:
            ctx.repo.add_watchlist_entry(wl_id, chain, addr, note)
            existing.add(key)
            promoted += 1
        except (InvalidRecordError, BIPError):
            continue

    return {
        "qualified_wallets": report["stats"]["qualified_count"],
        "excluded_noise": report["stats"]["excluded_count"],
        "tier_counts": report["tier_counts"],
        "promoted": promoted,
        "opportunities_persisted": opp_persisted,
    }

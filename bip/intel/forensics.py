"""Detective lens: deterministic, explainable on-chain forensic analyzers.

Computes funding-lineage / Sybil clusters, peel chains, wash-trading loops, and an
explainable 0-100 rug-pull / liquidity-drain risk score purely from supplied observations.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

Severity = Literal["LOW", "MODERATE", "HIGH", "CRITICAL"]
ClusterKind = Literal["common_funder", "peel_chain", "synchronized_launch"]


@dataclass(frozen=True, slots=True)
class TransferEvent:
    tx_hash: str
    from_address: str
    to_address: str
    amount: float
    timestamp_s: float
    asset: str = "NATIVE"


@dataclass(frozen=True, slots=True)
class SwapEvent:
    tx_hash: str
    trader: str
    token_in: str
    token_out: str
    amount_usd: float
    timestamp_s: float
    counterparty: str | None = None


@dataclass(frozen=True, slots=True)
class WalletCluster:
    cluster_id: str
    kind: ClusterKind
    root_address: str
    members: tuple[str, ...]
    severity: Severity
    window_seconds: float
    total_amount: float
    evidence: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "cluster_id": self.cluster_id,
            "kind": self.kind,
            "root_address": self.root_address,
            "members": list(self.members),
            "member_count": len(self.members),
            "severity": self.severity,
            "window_seconds": round(self.window_seconds, 2),
            "total_amount": round(self.total_amount, 6),
            "evidence": list(self.evidence),
        }


@dataclass(frozen=True, slots=True)
class WashTradeLoop:
    wallets: tuple[str, ...]
    tx_hashes: tuple[str, ...]
    volume_usd: float
    window_seconds: float
    evidence: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "wallets": list(self.wallets),
            "tx_hashes": list(self.tx_hashes),
            "volume_usd": round(self.volume_usd, 2),
            "window_seconds": round(self.window_seconds, 2),
            "evidence": self.evidence,
        }


@dataclass(frozen=True, slots=True)
class WashTradeReport:
    total_volume_usd: float
    wash_volume_usd: float
    wash_volume_ratio: float
    suspect_loops: tuple[WashTradeLoop, ...]
    suspect_wallets: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_volume_usd": round(self.total_volume_usd, 2),
            "wash_volume_usd": round(self.wash_volume_usd, 2),
            "wash_volume_ratio": round(self.wash_volume_ratio, 4),
            "suspect_loop_count": len(self.suspect_loops),
            "suspect_loops": [loop.to_dict() for loop in self.suspect_loops],
            "suspect_wallets": list(self.suspect_wallets),
        }


@dataclass(frozen=True, slots=True)
class RugRiskSnapshot:
    mint_authority_active: bool = False
    freeze_authority_active: bool = False
    top10_holder_pct: float = 0.0
    lp_locked_or_burned_pct: float = 100.0
    liquidity_drain_velocity_pct_per_hr: float = 0.0
    wash_trade_ratio: float = 0.0
    insider_cluster_count: int = 0
    contract_unverified: bool = False
    sell_tax_pct: float = 0.0


@dataclass(frozen=True, slots=True)
class RugRiskAssessment:
    score: float
    tier: Severity
    evidence_flags: tuple[str, ...]
    component_scores: dict[str, float]

    def to_dict(self) -> dict[str, Any]:
        return {
            "score": round(self.score, 2),
            "tier": self.tier,
            "evidence_flags": list(self.evidence_flags),
            "component_scores": {k: round(v, 2) for k, v in self.component_scores.items()},
        }


def _coerce_transfer(item: TransferEvent | Mapping[str, Any]) -> TransferEvent:
    if isinstance(item, TransferEvent):
        return item
    return TransferEvent(
        tx_hash=str(item.get("tx_hash", "")),
        from_address=str(item["from_address"]).strip().lower(),
        to_address=str(item["to_address"]).strip().lower(),
        amount=float(item.get("amount", 0.0)),
        timestamp_s=float(item.get("timestamp_s", 0.0)),
        asset=str(item.get("asset", "NATIVE")),
    )


def _coerce_swap(item: SwapEvent | Mapping[str, Any]) -> SwapEvent:
    if isinstance(item, SwapEvent):
        return SwapEvent(
            tx_hash=item.tx_hash,
            trader=item.trader.strip().lower(),
            token_in=item.token_in.strip().upper(),
            token_out=item.token_out.strip().upper(),
            amount_usd=float(item.amount_usd),
            timestamp_s=float(item.timestamp_s),
            counterparty=item.counterparty.strip().lower() if item.counterparty else None,
        )
    cp = item.get("counterparty")
    return SwapEvent(
        tx_hash=str(item.get("tx_hash", "")),
        trader=str(item["trader"]).strip().lower(),
        token_in=str(item["token_in"]).strip().upper(),
        token_out=str(item["token_out"]).strip().upper(),
        amount_usd=float(item.get("amount_usd", 0.0)),
        timestamp_s=float(item.get("timestamp_s", 0.0)),
        counterparty=str(cp).strip().lower() if cp else None,
    )


def _coerce_rug_snapshot(snapshot: RugRiskSnapshot | Mapping[str, Any]) -> RugRiskSnapshot:
    if isinstance(snapshot, RugRiskSnapshot):
        return snapshot
    return RugRiskSnapshot(
        mint_authority_active=bool(snapshot.get("mint_authority_active", False)),
        freeze_authority_active=bool(snapshot.get("freeze_authority_active", False)),
        top10_holder_pct=float(snapshot.get("top10_holder_pct", 0.0)),
        lp_locked_or_burned_pct=float(snapshot.get("lp_locked_or_burned_pct", 100.0)),
        liquidity_drain_velocity_pct_per_hr=float(
            snapshot.get("liquidity_drain_velocity_pct_per_hr", 0.0)
        ),
        wash_trade_ratio=float(snapshot.get("wash_trade_ratio", 0.0)),
        insider_cluster_count=int(snapshot.get("insider_cluster_count", 0)),
        contract_unverified=bool(snapshot.get("contract_unverified", False)),
        sell_tax_pct=float(snapshot.get("sell_tax_pct", 0.0)),
    )


def trace_funding_clusters(
    transfers: Sequence[TransferEvent | Mapping[str, Any]],
    *,
    min_cluster_size: int = 3,
    sync_window_s: float = 600.0,
    peel_min_hops: int = 3,
    peel_window_s: float = 3600.0,
) -> list[WalletCluster]:
    """Identify common-funder clusters, synchronized launches, and peel chains."""
    norm = [
        TransferEvent(
            tx_hash=t.tx_hash,
            from_address=t.from_address.strip().lower(),
            to_address=t.to_address.strip().lower(),
            amount=max(0.0, float(t.amount)),
            timestamp_s=float(t.timestamp_s),
            asset=t.asset,
        )
        for t in (_coerce_transfer(raw) for raw in transfers)
        if t.from_address.strip() and t.to_address.strip() and t.from_address.strip().lower() != t.to_address.strip().lower()
    ]
    if not norm:
        return []

    norm.sort(key=lambda x: (x.timestamp_s, x.tx_hash))
    clusters: list[WalletCluster] = []
    by_sender: dict[str, list[TransferEvent]] = defaultdict(list)
    for ev in norm:
        by_sender[ev.from_address].append(ev)

    # 1. Common-funder and synchronized fresh-wallet launch clusters
    for sender, events in sorted(by_sender.items()):
        # Keep earliest funding per distinct recipient
        first_by_recipient: dict[str, TransferEvent] = {}
        for ev in events:
            if ev.to_address not in first_by_recipient:
                first_by_recipient[ev.to_address] = ev
        if len(first_by_recipient) < min_cluster_size:
            continue

        ordered = sorted(first_by_recipient.values(), key=lambda x: x.timestamp_s)
        best_slice: list[TransferEvent] = []
        left = 0
        for right in range(len(ordered)):
            while ordered[right].timestamp_s - ordered[left].timestamp_s > sync_window_s:
                left += 1
            if (right - left + 1) > len(best_slice):
                best_slice = ordered[left : right + 1]

        if len(best_slice) >= min_cluster_size:
            span = best_slice[-1].timestamp_s - best_slice[0].timestamp_s
            total_amt = sum(e.amount for e in best_slice)
            members = tuple(e.to_address for e in best_slice)
            severity: Severity = "CRITICAL" if len(members) >= 6 else "HIGH"
            clusters.append(
                WalletCluster(
                    cluster_id=f"sync:{sender[:12]}:{len(members)}",
                    kind="synchronized_launch",
                    root_address=sender,
                    members=members,
                    severity=severity,
                    window_seconds=span,
                    total_amount=total_amt,
                    evidence=(
                        f"Common funder {sender} funded {len(members)} distinct wallets within {span:.0f}s (threshold <= {sync_window_s:.0f}s)",
                        f"Aggregate initial funding across burst: {total_amt:.4f}",
                    ),
                )
            )
        else:
            span = ordered[-1].timestamp_s - ordered[0].timestamp_s
            total_amt = sum(e.amount for e in ordered)
            members = tuple(e.to_address for e in ordered)
            severity = "HIGH" if len(members) >= 6 else "MODERATE"
            clusters.append(
                WalletCluster(
                    cluster_id=f"funder:{sender[:12]}:{len(members)}",
                    kind="common_funder",
                    root_address=sender,
                    members=members,
                    severity=severity,
                    window_seconds=span,
                    total_amount=total_amt,
                    evidence=(
                        f"Common funder {sender} distributed funds to {len(members)} distinct wallets over {span:.0f}s",
                    ),
                )
            )

    # 2. Peel-chain detection: linear sequential forwarding A -> B -> C -> D with decaying amounts
    seen_peel_edges: set[tuple[str, str]] = set()
    for start_ev in norm:
        edge = (start_ev.from_address, start_ev.to_address)
        if edge in seen_peel_edges:
            continue
        chain_wallets = [start_ev.from_address, start_ev.to_address]
        chain_events = [start_ev]
        visited = {start_ev.from_address, start_ev.to_address}
        cur_ev = start_ev

        while True:
            candidates = [
                nxt
                for nxt in by_sender.get(cur_ev.to_address, ())
                if nxt.to_address not in visited
                and 0.0 <= (nxt.timestamp_s - cur_ev.timestamp_s) <= peel_window_s
                and nxt.amount > 0
                and nxt.amount <= cur_ev.amount * 1.05
            ]
            if not candidates:
                break
            nxt_ev = candidates[0]
            chain_events.append(nxt_ev)
            chain_wallets.append(nxt_ev.to_address)
            visited.add(nxt_ev.to_address)
            cur_ev = nxt_ev

        hops = len(chain_events)
        if hops >= peel_min_hops:
            for ev in chain_events:
                seen_peel_edges.add((ev.from_address, ev.to_address))
            span = chain_events[-1].timestamp_s - chain_events[0].timestamp_s
            severity = "HIGH" if hops >= 5 else "MODERATE"
            clusters.append(
                WalletCluster(
                    cluster_id=f"peel:{chain_wallets[0][:12]}:{hops}",
                    kind="peel_chain",
                    root_address=chain_wallets[0],
                    members=tuple(chain_wallets),
                    severity=severity,
                    window_seconds=span,
                    total_amount=chain_events[0].amount,
                    evidence=(
                        f"Sequential {hops}-hop peel chain from {chain_wallets[0]} to {chain_wallets[-1]} within {span:.0f}s",
                        f"Amount decayed from {chain_events[0].amount:.4f} to {chain_events[-1].amount:.4f}",
                    ),
                )
            )

    return clusters


def detect_wash_trading(
    swaps: Sequence[SwapEvent | Mapping[str, Any]],
    *,
    window_s: float = 1800.0,
) -> WashTradeReport:
    """Detect A->B->A token round-trips and circular wallet wash-trading loops."""
    norm = [
        _coerce_swap(raw)
        for raw in swaps
    ]
    norm = [s for s in norm if s.amount_usd > 0 and s.trader]
    if not norm:
        return WashTradeReport(
            total_volume_usd=0.0,
            wash_volume_usd=0.0,
            wash_volume_ratio=0.0,
            suspect_loops=(),
            suspect_wallets=(),
        )

    norm.sort(key=lambda x: (x.timestamp_s, x.tx_hash))
    total_vol = sum(s.amount_usd for s in norm)
    loops: list[WashTradeLoop] = []
    flagged_tx_indices: set[int] = set()
    suspect_wallets: set[str] = set()

    # 1. Same-wallet rapid A -> B -> A round-trips (self-churning volume)
    by_trader: dict[str, list[tuple[int, SwapEvent]]] = defaultdict(list)
    for idx, sw in enumerate(norm):
        by_trader[sw.trader].append((idx, sw))

    for trader, items in by_trader.items():
        used_local: set[int] = set()
        for i in range(len(items)):
            idx1, s1 = items[i]
            if idx1 in used_local:
                continue
            for j in range(i + 1, len(items)):
                idx2, s2 = items[j]
                if idx2 in used_local:
                    continue
                dt = s2.timestamp_s - s1.timestamp_s
                if dt > window_s:
                    break
                if s1.token_in == s2.token_out and s1.token_out == s2.token_in:
                    ratio = min(s1.amount_usd, s2.amount_usd) / max(s1.amount_usd, s2.amount_usd)
                    if ratio >= 0.70:
                        used_local.add(idx1)
                        used_local.add(idx2)
                        flagged_tx_indices.add(idx1)
                        flagged_tx_indices.add(idx2)
                        suspect_wallets.add(trader)
                        loop_vol = s1.amount_usd + s2.amount_usd
                        loops.append(
                            WashTradeLoop(
                                wallets=(trader,),
                                tx_hashes=(s1.tx_hash, s2.tx_hash),
                                volume_usd=loop_vol,
                                window_seconds=dt,
                                evidence=(
                                    f"Wallet {trader} executed {s1.token_in}->{s1.token_out}->{s1.token_in} "
                                    f"round-trip of ${loop_vol:,.2f} within {dt:.0f}s"
                                ),
                            )
                        )
                        break

    # 2. Counterparty circular loops (W1 -> W2 -> W1) within window_s
    edge_events: list[tuple[int, SwapEvent]] = [
        (idx, sw) for idx, sw in enumerate(norm) if sw.counterparty and sw.counterparty != sw.trader
    ]
    used_pair: set[int] = set()
    for i in range(len(edge_events)):
        idx1, s1 = edge_events[i]
        if idx1 in used_pair:
            continue
        for j in range(i + 1, len(edge_events)):
            idx2, s2 = edge_events[j]
            if idx2 in used_pair:
                continue
            dt = s2.timestamp_s - s1.timestamp_s
            if dt > window_s:
                break
            if s1.trader == s2.counterparty and s1.counterparty == s2.trader:
                used_pair.add(idx1)
                used_pair.add(idx2)
                flagged_tx_indices.add(idx1)
                flagged_tx_indices.add(idx2)
                suspect_wallets.add(s1.trader)
                if s1.counterparty:
                    suspect_wallets.add(s1.counterparty)
                loop_vol = s1.amount_usd + s2.amount_usd
                loops.append(
                    WashTradeLoop(
                        wallets=(s1.trader, s1.counterparty or ""),
                        tx_hashes=(s1.tx_hash, s2.tx_hash),
                        volume_usd=loop_vol,
                        window_seconds=dt,
                        evidence=(
                            f"Circular wallet loop {s1.trader} <-> {s1.counterparty} "
                            f"cycled ${loop_vol:,.2f} within {dt:.0f}s"
                        ),
                    )
                )
                break

    wash_vol = sum(norm[idx].amount_usd for idx in flagged_tx_indices)
    ratio = min(1.0, wash_vol / total_vol) if total_vol > 0 else 0.0
    return WashTradeReport(
        total_volume_usd=total_vol,
        wash_volume_usd=wash_vol,
        wash_volume_ratio=ratio,
        suspect_loops=tuple(loops),
        suspect_wallets=tuple(sorted(suspect_wallets)),
    )


def score_rug_risk(snapshot: RugRiskSnapshot | Mapping[str, Any]) -> RugRiskAssessment:
    """Explainable 0-100 rug-pull, honeypot, and liquidity-drain risk scorer."""
    s = _coerce_rug_snapshot(snapshot)
    flags: list[str] = []
    components: dict[str, float] = {}

    # 1. Mint authority
    if s.mint_authority_active:
        components["mint_authority"] = 20.0
        flags.append("Active mint authority allows unlimited token supply inflation (+20)")
    else:
        components["mint_authority"] = 0.0

    # 2. Freeze authority
    if s.freeze_authority_active:
        components["freeze_authority"] = 15.0
        flags.append("Active freeze authority can blacklist or lock holder transfers (+15)")
    else:
        components["freeze_authority"] = 0.0

    # 3. Top-10 holder concentration
    top10 = max(0.0, min(100.0, s.top10_holder_pct))
    if top10 >= 80.0:
        components["holder_concentration"] = 20.0
        flags.append(f"Extreme top-10 holder concentration ({top10:.1f}%) (+20)")
    elif top10 >= 60.0:
        components["holder_concentration"] = 14.0
        flags.append(f"High top-10 holder concentration ({top10:.1f}%) (+14)")
    elif top10 >= 40.0:
        components["holder_concentration"] = 8.0
        flags.append(f"Elevated top-10 holder concentration ({top10:.1f}%) (+8)")
    elif top10 >= 25.0:
        components["holder_concentration"] = 3.0
        flags.append(f"Moderate top-10 holder concentration ({top10:.1f}%) (+3)")
    else:
        components["holder_concentration"] = 0.0

    # 4. LP locked or burned %
    lp_locked = max(0.0, min(100.0, s.lp_locked_or_burned_pct))
    if lp_locked < 20.0:
        components["lp_lock"] = 18.0
        flags.append(f"Critically low LP locked/burned ({lp_locked:.1f}%) (+18)")
    elif lp_locked < 50.0:
        components["lp_lock"] = 12.0
        flags.append(f"Insufficient LP locked/burned ({lp_locked:.1f}%) (+12)")
    elif lp_locked < 80.0:
        components["lp_lock"] = 5.0
        flags.append(f"Partial LP locked/burned ({lp_locked:.1f}%) (+5)")
    else:
        components["lp_lock"] = 0.0

    # 5. Liquidity drain velocity (%/hr)
    drain = max(0.0, s.liquidity_drain_velocity_pct_per_hr)
    if drain >= 30.0:
        components["liquidity_drain"] = 20.0
        flags.append(f"Rapid liquidity drain detected ({drain:.1f}%/hr) (+20)")
    elif drain >= 15.0:
        components["liquidity_drain"] = 13.0
        flags.append(f"Elevated liquidity outflow velocity ({drain:.1f}%/hr) (+13)")
    elif drain >= 5.0:
        components["liquidity_drain"] = 6.0
        flags.append(f"Notable liquidity drain velocity ({drain:.1f}%/hr) (+6)")
    else:
        components["liquidity_drain"] = 0.0

    # 6. Wash-trade ratio
    wash = max(0.0, min(1.0, s.wash_trade_ratio))
    if wash >= 0.50:
        components["wash_trading"] = 12.0
        flags.append(f"Heavy wash-trading ratio ({wash * 100:.1f}% of volume) (+12)")
    elif wash >= 0.25:
        components["wash_trading"] = 7.0
        flags.append(f"Suspicious wash-trading ratio ({wash * 100:.1f}% of volume) (+7)")
    elif wash >= 0.10:
        components["wash_trading"] = 3.0
        flags.append(f"Minor wash-trading activity ({wash * 100:.1f}% of volume) (+3)")
    else:
        components["wash_trading"] = 0.0

    # 7. Insider cluster count
    clusters = max(0, s.insider_cluster_count)
    if clusters >= 3:
        components["insider_clusters"] = 12.0
        flags.append(f"Multiple coordinated insider/Sybil clusters ({clusters}) (+12)")
    elif clusters >= 1:
        components["insider_clusters"] = 6.0
        flags.append(f"Coordinated insider/Sybil cluster detected ({clusters}) (+6)")
    else:
        components["insider_clusters"] = 0.0

    # 8. Optional honeypot / unverified contract signals
    extra = 0.0
    if s.sell_tax_pct >= 20.0:
        extra += 15.0
        flags.append(f"Honeypot-level sell tax ({s.sell_tax_pct:.1f}%) (+15)")
    elif s.sell_tax_pct >= 10.0:
        extra += 6.0
        flags.append(f"High sell tax ({s.sell_tax_pct:.1f}%) (+6)")
    if s.contract_unverified:
        extra += 5.0
        flags.append("Contract source code unverified (+5)")
    if extra > 0:
        components["contract_hygiene"] = extra

    score = min(100.0, sum(components.values()))
    tier: Severity
    if score >= 75.0:
        tier = "CRITICAL"
    elif score >= 50.0:
        tier = "HIGH"
    elif score >= 25.0:
        tier = "MODERATE"
    else:
        tier = "LOW"

    return RugRiskAssessment(
        score=score,
        tier=tier,
        evidence_flags=tuple(flags),
        component_scores=components,
    )

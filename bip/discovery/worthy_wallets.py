"""Worthy Wallet Discovery & Qualification Engine.

Separates genuinely worthy smart-money wallets from on-chain noise (CEX hot wallets,
DEX routers, bridges, smart contracts, spam/repeat contract deployers, MEV/sandwich
bots, wash-trade loops, Sybil funding farms, and rug deployers) using explainable,
multi-factor scoring (0-100) over stored observations and optional zero-key free feeds.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Sequence

from sqlalchemy import select

from bip.contracts.blockchain import KNOWN_CHAINS
from bip.db import schema
from bip.db.repository import Repository
from bip.db.types import utcnow
from bip.intel.forensics import (
    RugRiskSnapshot,
    SwapEvent,
    TransferEvent,
    detect_wash_trading,
    score_rug_risk,
    trace_funding_clusters,
)
from bip.sources.free_data import FreeDataError, FreeDataHub

# ------------------------------------------------------------------ Noise Registry

KNOWN_NOISE_ETHEREUM: dict[str, str] = {
    # Null / burn / system
    "0x0000000000000000000000000000000000000000": "null_burn_address",
    "0x000000000000000000000000000000000000dead": "burn_address",
    "0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2": "system_weth_contract",
    # Major CEX hot wallets
    "0x28c6c06298d514db089934071355e5743bf21d60": "cex_binance_14",
    "0x21a31ee1afc51d94c2efccaa2092ad1028285549": "cex_binance_15",
    "0xdfd5293d8e347dfe59e90efd55b2956a1343963d": "cex_binance_16",
    "0xf977814e90da44bfa03b6295a0616a897441acec": "cex_binance_8",
    "0xa9d1e08c7793af67e9d92fe308d5697fb81d3e43": "cex_coinbase_10",
    "0x71660c4005ba85c37ccec55d0c4493e66fe775d3": "cex_coinbase_1",
    "0x503828976d22510aad0201ac7ec88293211d23da": "cex_coinbase_2",
    "0x2910543af39aba0cd09dbb2d50200b3e800a63d2": "cex_kraken_13",
    "0x6cc5f688a315f3dc28a7781717a9a798a59fda7b": "cex_okx",
    "0x98ec059dc3adfbdd63429454aeb0c990fba4a128": "cex_okx_hot",
    "0xf89d7b9c864f589bbf53a82105107622b35eaa40": "cex_bybit_hot",
    "0x0d0707963952f2fba59dd06f2b425ace40b492fe": "cex_gateio_hot",
    "0xd6216fc19db775df9774a6e33526131da7d19a2c": "cex_kucoin",
    "0x1ab4973a48dc892cd9971ece8e01dcc7688f8f23": "cex_bitget",
    "0xab5c66752a9e8167967685f1450532fb96d5d24f": "cex_htx",
    "0x75e89d5979e4f6fba9f97c104c2f0afb3f1dcb88": "cex_mexc",
    "0x6262998ced04146fa42253a5c0af90ca02dfd2a3": "cex_cryptocom",
    "0xd24400ae8bfebb18ca49be86258a3c749cf46853": "cex_gemini",
    # DEX routers, aggregators & pool managers
    "0x7a250d5630b4cf539739df2c5dacb4c659f2488d": "dex_uniswap_v2_router",
    "0xe592427a0aece92de3edee1f18e0157c05861564": "dex_uniswap_v3_router",
    "0x68b3465833fb72a70ecdf485e0e4c7bd8665fc45": "dex_uniswap_v3_router2",
    "0x3fc91a3afd70395cd496c647d5a6cc9d4b2b7fad": "dex_uniswap_universal_router",
    "0xef1c6e67703c7bd7107eed8303fbe6ec2554bf6b": "dex_uniswap_universal_old",
    "0x000000000004444c5dc75cb358380d2e3de08a90": "dex_uniswap_v4_pool_manager",
    "0x1111111254eeb25477b68fb85ed929f73a960582": "dex_1inch_v5_router",
    "0x111111125421ca6dc452d289314280a0f8842a65": "dex_1inch_v6_router",
    "0xdef1c0ded9bec7f1a1670819833240f027b25eff": "dex_0x_exchange_proxy",
    "0xd9e1ce17f2641f24ae83637ab66a2cca9c378b9f": "dex_sushiswap_router",
    "0xdef171fe48cf0115b1d80b88dc8eab59176fee57": "dex_paraswap_v5",
    "0x9008d19f58aabd9ed0d60971565aa8510560ab41": "dex_cow_protocol_settlement",
    # Bridges
    "0x3ee18b2214aff97000d974cf647e7c347e8fa585": "bridge_wormhole_token",
    "0x4dbd4fc535ac27206064b68ffcf827b0a60bab3f": "bridge_arbitrum_inbox",
    "0x99c9fc46f92e8a1c0dec1b1747d010903e884be1": "bridge_optimism_gateway",
    "0x3154cf16ccdb4c6d9226297441fc60c1aaab6c16": "bridge_base_portal",
    "0x5c7bcd6e7de5423a257d81b442095a1a6ced35c5": "bridge_across_spokepool",
}

KNOWN_NOISE_SOLANA: dict[str, str] = {
    "11111111111111111111111111111111": "system_program",
    "tokenkegqfezyinwajbnbgkpfxcwubvf9ss623vq5da": "spl_token_program",
    "tokenzqdbnblq57ve1i5n6k4v4l1x6w8u3p2h1n1": "spl_token_2022_program",
    "computebudget111111111111111111111111111111": "compute_budget_program",
    "atokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL".lower(): "associated_token_program",
    "so11111111111111111111111111111111111111112": "wrapped_sol_mint",
    "JUP6LkbZbjS1jKKwapdHNy74zcZ3tLUZoi5QNyVTaV4".lower(): "dex_jupiter_v6_router",
    "675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8".lower(): "dex_raydium_amm_v4",
    "CAMMCzo5YL8w4VFF8KVHrK22GGUsp5VTaW7grrKgrWqK".lower(): "dex_raydium_clmm",
    "whirLbMiicVdio4qvUfM5KAg6Ct8VwpYzGff3uctyCc".lower(): "dex_orca_whirlpool",
    "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P".lower(): "dex_pumpfun_program",
    "5Q544fKrFoe6tsEbD7S8EmxGTJYAKtTVhAW5Q5pge4j1".lower(): "dex_raydium_authority",
}


def is_known_noise_address(chain: str, address: str) -> str | None:
    """Return a noise label if the address is a known CEX, DEX router, bridge, or system address."""
    norm = address.strip().lower()
    if not norm:
        return "empty_address"
    c = chain.strip().lower()
    if c == "solana":
        return KNOWN_NOISE_SOLANA.get(norm)
    return KNOWN_NOISE_ETHEREUM.get(norm)


# ------------------------------------------------------------------ Data Models


@dataclass(frozen=True)
class WalletTrade:
    token: str
    side: str = "buy"  # "buy" | "sell"
    amount_usd: float = 0.0
    timestamp: float = 0.0
    token_first_seen_ts: float | None = None
    pnl_usd: float | None = None
    is_win: bool | None = None
    hold_seconds: float | None = None
    tx_hash: str = ""
    counterparty: str = ""


@dataclass
class WalletCandidateProfile:
    chain: str
    address: str
    trades: list[WalletTrade] = field(default_factory=list)
    total_tx_count: int = 0
    contract_creations: int = 0
    distinct_counterparties: int = 0
    is_smart_contract: bool = False
    active_span_seconds: float = 0.0
    swap_events: list[SwapEvent] = field(default_factory=list)
    rug_risk_snapshots: list[RugRiskSnapshot] = field(default_factory=list)
    sources: list[str] = field(default_factory=lambda: ["stored_db"])


@dataclass
class WorthyWalletScore:
    chain: str
    address: str
    score: float
    tier: str  # ELITE | WORTHY | WATCH | NOISE
    qualified: bool
    excluded: bool
    exclusion_reasons: list[str]
    score_breakdown: dict[str, float]
    metrics: dict[str, Any]
    evidence: list[str]
    sources: list[str]

    def to_dict(self) -> dict[str, Any]:
        return {
            "chain": self.chain,
            "address": self.address,
            "score": round(self.score, 2),
            "tier": self.tier,
            "qualified": self.qualified,
            "excluded": self.excluded,
            "exclusion_reasons": list(self.exclusion_reasons),
            "score_breakdown": {k: round(v, 2) for k, v in self.score_breakdown.items()},
            "metrics": dict(self.metrics),
            "evidence": list(self.evidence),
            "sources": list(self.sources),
        }


# ------------------------------------------------------------------ Qualification Engine


def _median(values: Sequence[float]) -> float | None:
    if not values:
        return None
    s = sorted(values)
    n = len(s)
    mid = n // 2
    if n % 2 == 1:
        return float(s[mid])
    return float((s[mid - 1] + s[mid]) / 2.0)


def _tier_for(score: float, excluded: bool) -> str:
    if excluded or score < 45.0:
        return "NOISE"
    if score >= 80.0:
        return "ELITE"
    if score >= 65.0:
        return "WORTHY"
    return "WATCH"


def qualify_wallet_candidates(
    candidates: Sequence[WalletCandidateProfile],
    *,
    funding_transfers: Sequence[TransferEvent] = (),
    min_score: float = 0.0,
) -> dict[str, Any]:
    """Filter noise and score candidate wallets on an explainable 0-100 scale.

    Two-pass algorithm:
    - Pass 1: apply noise exclusions (CEX/router/bridge/burn, smart contracts, repeat
      contract deployers, MEV/sandwich bots, wash-trade loops, rug deployers) and compute
      individual wallet base scores (Early-Entry Edge, Realized Win Rate & Profit Factor,
      Hold Discipline, Clean Forensics & Diversity).
    - Pass 2: compute Smart-Money Co-Occurrence across qualified wallets while stripping
      Sybil common-funder cluster mates identified by trace_funding_clusters.
    """
    sybil_group_by_wallet: dict[str, int] = {}
    if funding_transfers:
        clusters = trace_funding_clusters(list(funding_transfers), min_cluster_size=2)
        for idx, cl in enumerate(clusters):
            for member in cl.members:
                sybil_group_by_wallet[member.lower()] = idx

    token_earliest_ts: dict[str, float] = {}
    for cand in candidates:
        for tr in cand.trades:
            tok = tr.token.lower()
            if tr.token_first_seen_ts is not None and tr.token_first_seen_ts > 0:
                prev = token_earliest_ts.get(tok)
                if prev is None or tr.token_first_seen_ts < prev:
                    token_earliest_ts[tok] = tr.token_first_seen_ts
            elif tr.timestamp > 0:
                prev = token_earliest_ts.get(tok)
                if prev is None or tr.timestamp < prev:
                    token_earliest_ts[tok] = tr.timestamp

    prelim: list[tuple[WalletCandidateProfile, list[str], dict[str, float], dict[str, Any], list[str]]] = []
    excluded_counts: dict[str, int] = defaultdict(int)

    for cand in candidates:
        addr_norm = cand.address.strip().lower()
        exclusions: list[str] = []
        evidence: list[str] = []

        # 1. Known CEX / DEX router / bridge / burn / system address
        noise_label = is_known_noise_address(cand.chain, cand.address)
        if noise_label is not None:
            exclusions.append(f"known_noise:{noise_label}")
            excluded_counts["known_noise"] += 1

        # 2. Smart contract
        if cand.is_smart_contract:
            exclusions.append("smart_contract")
            excluded_counts["smart_contract"] += 1

        # 3. Repeat / spam contract deployer
        tx_total = max(cand.total_tx_count, len(cand.trades))
        if cand.contract_creations >= 3 and (cand.contract_creations / max(tx_total, 1)) >= 0.4:
            exclusions.append("repeat_contract_deployer")
            excluded_counts["repeat_contract_deployer"] += 1

        # 4. MEV / sandwich bot detection
        hold_times = [t.hold_seconds for t in cand.trades if t.hold_seconds is not None and t.hold_seconds >= 0]
        med_hold = _median(hold_times)
        tx_per_min = (tx_total / max(cand.active_span_seconds / 60.0, 1.0)) if cand.active_span_seconds > 0 else 0.0
        if (med_hold is not None and len(hold_times) >= 2 and med_hold < 30.0) or (
            tx_total >= 40 and cand.active_span_seconds > 0 and tx_per_min >= 15.0
        ):
            exclusions.append("mev_sandwich_bot")
            excluded_counts["mev_sandwich_bot"] += 1

        # 5. Wash-trade loop detection (reuse bip.intel.forensics.detect_wash_trading)
        wash_ratio = 0.0
        wash_loops = 0
        if cand.swap_events:
            wrep = detect_wash_trading(cand.swap_events)
            wash_ratio = float(wrep.wash_volume_ratio)
            wash_loops = len(wrep.suspect_loops)
            if wash_ratio >= 0.35 or (wash_loops >= 2 and wash_ratio >= 0.25):
                exclusions.append(f"wash_trading(ratio={wash_ratio:.2f})")
                excluded_counts["wash_trading"] += 1

        # 6. Rug deployer check (reuse bip.intel.forensics.score_rug_risk)
        max_rug_score = 0.0
        for snap in cand.rug_risk_snapshots:
            assessment = score_rug_risk(snap)
            if assessment.score > max_rug_score:
                max_rug_score = float(assessment.score)
        if max_rug_score >= 65.0:
            exclusions.append(f"rug_deployer(score={max_rug_score:.0f})")
            excluded_counts["rug_deployer"] += 1

        # --- Multi-factor scoring ---
        distinct_tokens = sorted({t.token.lower() for t in cand.trades if t.token})
        n_tokens = len(distinct_tokens)
        n_trades = len(cand.trades)

        # Factor 1: Early-Entry Edge (0..25)
        early_hits = 0
        early_checked = 0
        for tr in cand.trades:
            if tr.side != "buy" or tr.timestamp <= 0:
                continue
            ref_ts = (
                tr.token_first_seen_ts
                if (tr.token_first_seen_ts and tr.token_first_seen_ts > 0)
                else token_earliest_ts.get(tr.token.lower())
            )
            if ref_ts is None or ref_ts <= 0:
                continue
            early_checked += 1
            delta = tr.timestamp - ref_ts
            if delta <= 6 * 3600:
                early_hits += 1
        if early_checked > 0:
            early_ratio = early_hits / early_checked
            early_score = 25.0 * early_ratio * min(1.0, math.sqrt(early_checked / 2.0))
            if early_hits > 0:
                evidence.append(f"Early entry on {early_hits}/{early_checked} observed token buys")
        else:
            early_score = min(10.0, n_tokens * 2.0)

        # Factor 2: Realized Win Rate & Profit Factor across Multiple Tokens (0..30)
        pnl_trades = [t for t in cand.trades if t.pnl_usd is not None or t.is_win is not None]
        win_rate: float | None = None
        profit_factor: float | None = None
        if pnl_trades:
            wins = sum(1 for t in pnl_trades if (t.is_win is True) or (t.pnl_usd is not None and t.pnl_usd > 0))
            win_rate = wins / len(pnl_trades)
            gross_profit = sum(t.pnl_usd for t in pnl_trades if t.pnl_usd is not None and t.pnl_usd > 0)
            gross_loss = abs(sum(t.pnl_usd for t in pnl_trades if t.pnl_usd is not None and t.pnl_usd < 0))
            if gross_profit > 0 or gross_loss > 0:
                profit_factor = gross_profit / max(gross_loss, 1.0)
            else:
                profit_factor = 1.5 if win_rate >= 0.5 else 0.5
            wr_component = 16.0 * win_rate
            pf_component = 14.0 * min(profit_factor / 3.0, 1.0)
            raw_perf = wr_component + pf_component
            consistency_mult = 0.55 if n_tokens <= 1 else (0.85 if n_tokens == 2 else 1.0)
            perf_score = raw_perf * consistency_mult
            evidence.append(
                f"Realized win rate {win_rate * 100:.0f}% across {n_tokens} token(s) (PF {profit_factor:.2f})"
            )
        else:
            token_div = min(n_tokens / 5.0, 1.0)
            activity_depth = min(n_trades / 12.0, 1.0)
            consistency_mult = 0.55 if n_tokens <= 1 else 1.0
            perf_score = (13.0 * token_div + 8.0 * activity_depth) * consistency_mult
            if n_tokens >= 2:
                evidence.append(f"Active across {n_tokens} distinct tokens ({n_trades} transfers/trades)")

        # Factor 3: Conviction / Hold Discipline (0..15)
        if med_hold is not None:
            if med_hold < 30.0:
                hold_score = 0.0
            elif med_hold < 300.0:
                hold_score = 5.0
            elif med_hold < 3600.0:
                hold_score = 10.0
            elif med_hold <= 14 * 86400:
                hold_score = 15.0
            else:
                hold_score = 13.0
            evidence.append(f"Median hold {med_hold / 60.0:.1f} min")
        else:
            if cand.active_span_seconds >= 3600:
                hold_score = 12.0
            elif cand.active_span_seconds >= 300:
                hold_score = 8.0
            else:
                hold_score = 4.0

        # Factor 5: Clean Forensics & Diversity (0..15)
        forensics_score = 15.0
        if wash_ratio > 0:
            forensics_score -= min(8.0, wash_ratio * 20.0)
        if max_rug_score > 20.0:
            forensics_score -= min(7.0, (max_rug_score - 20.0) / 10.0)
        if cand.distinct_counterparties >= 3:
            evidence.append(f"Clean forensics; {cand.distinct_counterparties} distinct counterparties")
        elif cand.distinct_counterparties <= 1 and n_trades >= 4:
            forensics_score = max(0.0, forensics_score - 5.0)
        forensics_score = max(0.0, forensics_score)

        breakdown = {
            "early_entry_edge": early_score,
            "win_rate_profit_factor": perf_score,
            "hold_discipline": hold_score,
            "smart_money_cooccurrence": 0.0,
            "clean_forensics_diversity": forensics_score,
        }
        metrics = {
            "distinct_tokens": n_tokens,
            "trade_count": n_trades,
            "total_tx_count": tx_total,
            "distinct_counterparties": cand.distinct_counterparties,
            "win_rate": round(win_rate, 3) if win_rate is not None else None,
            "profit_factor": round(profit_factor, 2) if profit_factor is not None else None,
            "median_hold_seconds": round(med_hold, 1) if med_hold is not None else None,
            "wash_trade_ratio": round(wash_ratio, 3),
            "max_rug_risk_score": round(max_rug_score, 1),
            "sybil_cluster_id": sybil_group_by_wallet.get(addr_norm),
            "tokens": distinct_tokens[:10],
        }
        prelim.append((cand, exclusions, breakdown, metrics, evidence))

    # Pass 2: Smart-Money Co-Occurrence (0..15) excluding Sybil cluster mates
    token_to_good_wallets: dict[str, set[str]] = defaultdict(set)
    for cand, exclusions, breakdown, metrics, _ in prelim:
        if exclusions:
            continue
        base_sum = (
            breakdown["early_entry_edge"]
            + breakdown["win_rate_profit_factor"]
            + breakdown["hold_discipline"]
            + breakdown["clean_forensics_diversity"]
        )
        if base_sum >= 42.0:
            addr_norm = cand.address.strip().lower()
            for tok in metrics["tokens"]:
                token_to_good_wallets[tok].add(addr_norm)

    results: list[WorthyWalletScore] = []
    for cand, exclusions, breakdown, metrics, evidence in prelim:
        addr_norm = cand.address.strip().lower()
        my_sybil = sybil_group_by_wallet.get(addr_norm)
        co_peers: set[str] = set()
        for tok in metrics["tokens"]:
            for peer in token_to_good_wallets.get(tok, ()):
                if peer == addr_norm:
                    continue
                peer_sybil = sybil_group_by_wallet.get(peer)
                if my_sybil is not None and peer_sybil == my_sybil:
                    continue
                co_peers.add(peer)

        co_score = min(15.0, len(co_peers) * 5.0) if not exclusions else 0.0
        breakdown["smart_money_cooccurrence"] = co_score
        metrics["cooccurrence_peers"] = len(co_peers)
        if co_peers and not exclusions:
            evidence.append(f"Co-occurs on tokens with {len(co_peers)} independent high-signal wallet(s)")

        total_score = 0.0 if exclusions else min(100.0, sum(breakdown.values()))
        excluded = bool(exclusions)
        tier = _tier_for(total_score, excluded)
        qualified = (not excluded) and total_score >= 55.0

        results.append(
            WorthyWalletScore(
                chain=cand.chain,
                address=cand.address,
                score=total_score,
                tier=tier,
                qualified=qualified,
                excluded=excluded,
                exclusion_reasons=exclusions,
                score_breakdown=breakdown,
                metrics=metrics,
                evidence=evidence,
                sources=list(dict.fromkeys(cand.sources)),
            )
        )

    results.sort(key=lambda w: (not w.excluded, w.score, w.metrics["distinct_tokens"]), reverse=True)
    tier_counts = {
        "ELITE": sum(1 for w in results if w.tier == "ELITE"),
        "WORTHY": sum(1 for w in results if w.tier == "WORTHY"),
        "WATCH": sum(1 for w in results if w.tier == "WATCH"),
        "NOISE": sum(1 for w in results if w.tier == "NOISE"),
    }
    filtered = [w for w in results if (not w.excluded and w.score >= min_score)]
    excluded_list = [w for w in results if w.excluded]

    return {
        "generated_at": utcnow().isoformat(),
        "wallets": [w.to_dict() for w in filtered],
        "excluded_wallets": [w.to_dict() for w in excluded_list],
        "excluded_summary": dict(excluded_counts),
        "tier_counts": tier_counts,
        "stats": {
            "total_evaluated": len(results),
            "qualified_count": sum(1 for w in results if w.qualified),
            "returned_count": len(filtered),
            "excluded_count": len(excluded_list),
            "sybil_wallets_detected": len(sybil_group_by_wallet),
        },
    }


# ------------------------------------------------------------------ Repository & Free-Feed Discovery


def _ts(dt: datetime | str | None) -> float:
    if dt is None:
        return 0.0
    if isinstance(dt, datetime):
        return dt.timestamp()
    try:
        return datetime.fromisoformat(str(dt).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return 0.0


def _collect_candidates_from_repo(
    repo: Repository,
    *,
    chain: str | None = None,
    max_rows: int = 8000,
) -> tuple[list[WalletCandidateProfile], list[TransferEvent]]:
    """Assemble candidate wallet profiles from stored transfers, transactions, and labels."""
    tr = schema.transfers
    tx = schema.transactions
    wl = schema.wallet_labels

    chains_filter = [chain.lower()] if chain else list(KNOWN_CHAINS)
    by_key: dict[tuple[str, str], WalletCandidateProfile] = {}
    counterparties: dict[tuple[str, str], set[str]] = defaultdict(set)
    timestamps: dict[tuple[str, str], list[float]] = defaultdict(list)
    funding_events: list[TransferEvent] = []

    def _get(c: str, addr: str) -> WalletCandidateProfile:
        key = (c, addr.lower())
        prof = by_key.get(key)
        if prof is None:
            prof = WalletCandidateProfile(chain=c, address=addr, sources=["stored_db"])
            by_key[key] = prof
        return prof

    with repo.transaction() as conn:
        contract_keys: set[tuple[str, str]] = set()
        for r in conn.execute(
            select(wl.c.chain, wl.c.address, wl.c.label).where(
                wl.c.chain.in_(chains_filter),
                wl.c.label == "smart_contract",
                # value False is a confirmed EOA (negative example), not a contract
                wl.c.value.is_(True),
            )
        ).all():
            contract_keys.add((str(r.chain).lower(), str(r.address).lower()))

        transfer_rows = conn.execute(
            select(
                tr.c.chain,
                tr.c.token,
                tr.c.from_address,
                tr.c.to_address,
                tr.c.amount_raw,
                tr.c.block_time,
                tr.c.tx_id,
            )
            .where(tr.c.chain.in_(chains_filter))
            .order_by(tr.c.id.desc())
            .limit(max_rows)
        ).all()

        for r in transfer_rows:
            c = str(r.chain).lower()
            tok = str(r.token or "native")
            ts_val = _ts(r.block_time)
            try:
                amt = float(r.amount_raw) if r.amount_raw is not None else 0.0
            except (ValueError, TypeError):
                amt = 0.0
            f_addr = str(r.from_address) if r.from_address else ""
            t_addr = str(r.to_address) if r.to_address else ""

            if f_addr:
                p = _get(c, f_addr)
                p.trades.append(
                    WalletTrade(
                        token=tok,
                        side="sell",
                        amount_usd=amt,
                        timestamp=ts_val,
                        tx_hash=str(r.tx_id or ""),
                        counterparty=t_addr,
                    )
                )
                if t_addr:
                    counterparties[(c, f_addr.lower())].add(t_addr.lower())
                if ts_val > 0:
                    timestamps[(c, f_addr.lower())].append(ts_val)
            if t_addr:
                p = _get(c, t_addr)
                p.trades.append(
                    WalletTrade(
                        token=tok,
                        side="buy",
                        amount_usd=amt,
                        timestamp=ts_val,
                        tx_hash=str(r.tx_id or ""),
                        counterparty=f_addr,
                    )
                )
                if f_addr:
                    counterparties[(c, t_addr.lower())].add(f_addr.lower())
                if ts_val > 0:
                    timestamps[(c, t_addr.lower())].append(ts_val)

            if f_addr and t_addr and amt > 0:
                funding_events.append(
                    TransferEvent(
                        tx_hash=str(r.tx_id or ""),
                        from_address=f_addr,
                        to_address=t_addr,
                        amount=amt,
                        timestamp_s=int(ts_val),
                        asset=tok,
                    )
                )

        tx_rows = conn.execute(
            select(
                tx.c.chain,
                tx.c.from_address,
                tx.c.to_address,
                tx.c.block_time,
            )
            .where(tx.c.chain.in_(chains_filter), tx.c.from_address.is_not(None))
            .order_by(tx.c.id.desc())
            .limit(max_rows)
        ).all()

        for r in tx_rows:
            c = str(r.chain).lower()
            f_addr = str(r.from_address)
            t_addr = str(r.to_address) if r.to_address else ""
            ts_val = _ts(r.block_time)
            p = _get(c, f_addr)
            p.total_tx_count += 1
            if not t_addr:
                p.contract_creations += 1
            else:
                counterparties[(c, f_addr.lower())].add(t_addr.lower())
            if ts_val > 0:
                timestamps[(c, f_addr.lower())].append(ts_val)

    candidates: list[WalletCandidateProfile] = []
    for key, prof in by_key.items():
        if key in contract_keys:
            prof.is_smart_contract = True
        prof.distinct_counterparties = len(counterparties.get(key, ()))
        ts_list = timestamps.get(key, [])
        if len(ts_list) >= 2:
            prof.active_span_seconds = max(ts_list) - min(ts_list)
        if len(prof.trades) >= 2 or prof.total_tx_count >= 2:
            candidates.append(prof)

    return candidates, funding_events


def discover_from_free_feeds(
    hub: FreeDataHub | None = None,
    *,
    chain: str | None = None,
    max_pools: int = 4,
) -> tuple[list[WalletCandidateProfile], dict[str, Any]]:
    """Pull live active traders on trending pools from zero-key free feeds (GeckoTerminal/DexScreener).

    Degrades gracefully on network errors or rate limits without raising.
    """
    client = hub or FreeDataHub()
    networks = [("ethereum", "eth"), ("solana", "solana")]
    if chain:
        c = chain.lower()
        networks = [n for n in networks if n[0] == c]

    by_key: dict[tuple[str, str], WalletCandidateProfile] = {}
    meta: dict[str, Any] = {"pools_scanned": 0, "trades_seen": 0, "errors": []}

    for bip_chain, gt_net in networks:
        try:
            pools = client.get_geckoterminal_trending(gt_net)[:max_pools]
        except (FreeDataError, Exception) as exc:
            meta["errors"].append(f"geckoterminal_trending({gt_net}): {exc}")
            continue

        for pool in pools:
            pool_addr = str(pool.get("address") or "").strip()
            if not pool_addr:
                continue
            meta["pools_scanned"] += 1
            try:
                trades = client.get_geckoterminal_pool_trades(gt_net, pool_addr, limit=25)
            except (FreeDataError, Exception) as exc:
                meta["errors"].append(f"geckoterminal_trades({gt_net}/{pool_addr[:10]}): {exc}")
                continue
            for tr in trades:
                trader = str(tr.get("tx_from_address") or "").strip()
                if not trader:
                    continue
                meta["trades_seen"] += 1
                key = (bip_chain, trader.lower())
                prof = by_key.get(key)
                if prof is None:
                    prof = WalletCandidateProfile(
                        chain=bip_chain,
                        address=trader,
                        sources=["free_feeds:geckoterminal"],
                    )
                    by_key[key] = prof
                side = "buy" if str(tr.get("kind") or "").lower() == "buy" else "sell"
                vol = float(tr.get("volume_in_usd") or 0.0)
                ts_val = _ts(tr.get("block_timestamp"))
                tok = str(pool.get("name") or pool_addr)
                prof.trades.append(
                    WalletTrade(
                        token=tok,
                        side=side,
                        amount_usd=vol,
                        timestamp=ts_val,
                        tx_hash=str(tr.get("tx_hash") or ""),
                    )
                )
                prof.total_tx_count += 1
                prof.distinct_counterparties = max(
                    prof.distinct_counterparties, len({t.token for t in prof.trades})
                )

    return list(by_key.values()), meta


def discover_worthy_wallets(
    repo: Repository,
    *,
    chain: str | None = None,
    min_score: float = 0.0,
    limit: int = 25,
    include_free_feeds: bool = False,
    include_excluded: bool = False,
    free_data_hub: FreeDataHub | None = None,
) -> dict[str, Any]:
    """End-to-end Worthy Wallet Discovery & Qualification over stored DB + optional zero-key feeds."""
    candidates, funding_events = _collect_candidates_from_repo(repo, chain=chain)
    feed_meta: dict[str, Any] = {
        "enabled": include_free_feeds,
        "pools_scanned": 0,
        "trades_seen": 0,
        "errors": [],
    }

    if include_free_feeds:
        feed_cands, fm = discover_from_free_feeds(free_data_hub, chain=chain)
        feed_meta.update(fm)
        existing = {(c.chain, c.address.lower()): c for c in candidates}
        for fc in feed_cands:
            key = (fc.chain, fc.address.lower())
            if key in existing:
                existing[key].trades.extend(fc.trades)
                existing[key].total_tx_count += fc.total_tx_count
                existing[key].sources.extend(fc.sources)
            else:
                candidates.append(fc)

    report = qualify_wallet_candidates(
        candidates,
        funding_transfers=funding_events,
        min_score=min_score,
    )
    report["chain"] = chain or "all"
    report["wallets"] = report["wallets"][:limit]
    if not include_excluded:
        report["excluded_wallets"] = report["excluded_wallets"][:10]
    report["free_feeds"] = feed_meta
    return report


"""Bot-vs-Exchange classification and multi-hop backward source-wallet cluster tracing.

Designed for high-volume EOAs (e.g., >10k or >100k sent transactions) kept on BIP's watchlist
that do not fit ordinary retail trader categories. Rather than filtering them out, this module:

1. Classifies operational role heuristically with explicit confidence scores and evidence
   ('exchange_hot_wallet', 'exchange_sweeper', 'mev_arb_bot', 'trading_bot',
   'bridge_or_relayer', 'whale_or_treasury', or 'unknown_high_volume').
2. Traces incoming funding and sweep relationships backward across multiple hops (cycle-safe)
   using BIP's SQLite transfers/relationships first (0 external cost), then free non-RPC
   Ethplorer history, and bounded batch JSON-RPC nonce/balance/code checks.
3. Clusters co-funded and shared-source wallets and persists inferred labels, observed
   'funded_by' edges, and full trace snapshots back into BIP's SQLite database.

All heuristic role labels are persisted with status='inferred' -- never 'verified' --
clearly distinguishing behavioural hypotheses from independently verified attributions.
"""

from __future__ import annotations

import json
import statistics
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal

from sqlalchemy import func, select
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from bip.config.settings import Settings
from bip.core.logging import get_logger
from bip.db import schema
from bip.db.repository import Repository, canonical_address
from bip.ml.labels import LabelIn, LabelStore
from bip.sources.free_data import FreeDataError, FreeDataHub
from bip.sources.free_data_store import FreeDataStore

log = get_logger("bip.intel.source_tracer")

OperationalRole = Literal[
    "exchange_hot_wallet",
    "exchange_sweeper",
    "mev_arb_bot",
    "trading_bot",
    "bridge_or_relayer",
    "whale_or_treasury",
    "unknown_high_volume",
]

# Well-known Ethereum DEX routers, aggregators, and MEV infrastructure (behavioural signal only).
KNOWN_DEX_ROUTERS_ETH: frozenset[str] = frozenset(
    {
        "0x7a250d5630b4cf539739df2c5dacb4c659f2488d",  # Uniswap V2 Router 02
        "0xe592427a0aece92de3edee1f18e0157c05861564",  # Uniswap V3 SwapRouter
        "0x68b3465833fb72a70ecdf485e0e4c7bd8665fc45",  # Uniswap V3 SwapRouter02
        "0x3fc91a3afd70395cd496c647d5a6cc9d4b2b7fad",  # Uniswap Universal Router
        "0xef1c6e67703c7bd7107eed8303fbe6ec2554bf6b",  # Uniswap Universal Router (old)
        "0x1111111254fb6c44bac0bed2854e76f90643097d",  # 1inch Aggregation Router v4
        "0x1111111254eeb25477b68fb85ed929f73a960582",  # 1inch Aggregation Router v5
        "0x111111125421ca6dc452d289314280a0f8842a65",  # 1inch Aggregation Router v6
        "0xdef1c0ded9bec7f1a1670819833240f027b25eff",  # 0x Exchange Proxy
        "0xd9e1ce17f2641f24ae83637ab66a2cca9c378b9f",  # SushiSwap Router
        "0x9008d19f58aabd9ed0d60971565aa8510560ab41",  # CoW Protocol Settlement
        "0xba12222222228d8ba445958a75a0704d566bf2c8",  # Balancer V2 Vault
        "0x99a58482bd75cbab83b27ec03ca68ff489b5788f",  # Curve Router
        "0x00000000000000adc04c56bf30ac9d3c0aaf14dc",  # Seaport 1.5
        "0x6131b5fae19ea4f9d964eac0408e4408b66337b5",  # KyberSwap MetaAggregationRouterV2
        "0xdef171fe48cf0115b1d80b88dc8eab59176fee57",  # ParaSwap v5 AugustusSwapper
    }
)

# Well-known Ethereum bridge / relayer / meta-tx infrastructure contracts.
KNOWN_BRIDGES_RELAYERS_ETH: frozenset[str] = frozenset(
    {
        "0x8315177ab297ba92a06054ce80a67ed4dbd7ed3a",  # Arbitrum One Bridge
        "0x4dbd4fc535ac27206064b68ffcf827b0a60bab3f",  # Arbitrum Delayed Inbox
        "0x99c9fc46f92e8a1c0dec1b1747d010903e884be1",  # Optimism Standard Bridge
        "0x3154cf16ccdb4c6d922629664174b904d80f2c35",  # Base Bridge
        "0xae0ee0a63a2ce6baeeffe56e7714fb4efe48d419",  # StarkGate ETH Bridge
        "0x3ee18b2214aff97000d974cf647e7c347e8fa585",  # Wormhole Token Bridge
        "0x8731d54e9d02c286767d56ac03e8037c07e01e98",  # Stargate Router
        "0x5c7bcd6e7de5423a257d81b442095a1a6ced35c5",  # Across SpokePool V3
        "0x3a23f943181408eac424116af7b7790c94cb97a5",  # Socket / Bungee Gateway
        "0x5ff137d4b0fdcd49dca30c7cf57e578a026d2789",  # ERC-4337 EntryPoint v0.6
        "0x0000000071727de22e5e9d8baf0edac6f37da032",  # ERC-4337 EntryPoint v0.7
        "0x32400084c286cf3e17e7b677ea9583e60a000324",  # zkSync Era Diamond Proxy
    }
)

ROLE_TO_TAXONOMY: dict[OperationalRole, tuple[str, ...]] = {
    "exchange_hot_wallet": ("exchange_hot_wallet", "high_frequency_activity"),
    "exchange_sweeper": ("exchange_deposit_wallet", "high_frequency_activity"),
    "mev_arb_bot": ("automated_bot", "mev_participant", "high_frequency_activity"),
    "trading_bot": ("automated_bot", "defi_trader", "high_frequency_activity"),
    "bridge_or_relayer": ("bridge_related", "high_frequency_activity"),
    "whale_or_treasury": ("high_value_participant", "treasury_wallet"),
    "unknown_high_volume": ("high_frequency_activity",),
}

ZERO_ADDRESS = "0x0000000000000000000000000000000000000000"


@dataclass(frozen=True, slots=True)
class ObservedTx:
    tx_hash: str
    from_address: str
    to_address: str
    value_native: float
    timestamp_s: float | None = None
    has_calldata: bool = False
    asset: str = "NATIVE"
    source: str = "sqlite"


@dataclass(frozen=True, slots=True)
class WalletObservation:
    chain: str
    address: str
    tx_count: int
    native_balance: float
    is_contract: bool = False
    token_holdings_count: int = 0
    incoming_txs: tuple[ObservedTx, ...] = ()
    outgoing_txs: tuple[ObservedTx, ...] = ()
    existing_labels: tuple[str, ...] = ()
    goplus_risk_flags: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class RoleClassification:
    role: OperationalRole
    taxonomy_labels: tuple[str, ...]
    confidence: float
    evidence: tuple[str, ...]
    metrics: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "role": self.role,
            "taxonomy_labels": list(self.taxonomy_labels),
            "confidence": round(self.confidence, 3),
            "evidence": list(self.evidence),
            "metrics": self.metrics,
        }


@dataclass(frozen=True, slots=True)
class FundingHop:
    hop: int
    child_address: str
    funder_address: str
    total_native_amount: float
    tx_count: int
    first_seen_ts: float | None
    sample_tx_hash: str | None
    source: str
    funder_role: str | None = None
    funder_native_balance: float | None = None
    funder_tx_count: int | None = None
    funder_known_label: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "hop": self.hop,
            "child_address": self.child_address,
            "funder_address": self.funder_address,
            "total_native_amount": round(self.total_native_amount, 6),
            "tx_count": self.tx_count,
            "first_seen_ts": self.first_seen_ts,
            "sample_tx_hash": self.sample_tx_hash,
            "source": self.source,
            "funder_role": self.funder_role,
            "funder_native_balance": (
                round(self.funder_native_balance, 4)
                if self.funder_native_balance is not None
                else None
            ),
            "funder_tx_count": self.funder_tx_count,
            "funder_known_label": self.funder_known_label,
        }


@dataclass(frozen=True, slots=True)
class SourceWalletTrace:
    chain: str
    address: str
    is_contract: bool
    tx_count: int
    native_balance: float
    classification: RoleClassification
    hops: tuple[FundingHop, ...]
    source_wallets: tuple[dict[str, Any], ...]
    cluster_id: str
    cluster_members: tuple[str, ...]
    traced_at: str
    limitations: tuple[str, ...] = field(
        default_factory=lambda: (
            "Role classification is behavioural/heuristic (stored as status=inferred), not a verified real-world identity.",
            "Backward funding hops reflect transfers visible in BIP SQLite and the recent Ethplorer window; older genesis funding may lie beyond the recent tx window.",
        )
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "chain": self.chain,
            "address": self.address,
            "is_contract": self.is_contract,
            "tx_count": self.tx_count,
            "native_balance": round(self.native_balance, 4),
            "classification": self.classification.to_dict(),
            "hops": [h.to_dict() for h in self.hops],
            "source_wallets": list(self.source_wallets),
            "cluster_id": self.cluster_id,
            "cluster_members": list(self.cluster_members),
            "cluster_size": len(self.cluster_members),
            "traced_at": self.traced_at,
            "limitations": list(self.limitations),
        }


def _is_round_native_amount(val: float) -> bool:
    if val <= 0:
        return False
    for step in (100.0, 50.0, 10.0, 5.0, 1.0, 0.5, 0.1, 0.05, 0.01):
        if val >= step * 0.999:
            rem = abs(val - round(val / step) * step)
            if rem <= max(1e-6, val * 1e-4):
                return True
    return False


def classify_high_volume_wallet(obs: WalletObservation) -> RoleClassification:
    """Deterministically classify a high-volume wallet operational role with explicit evidence."""
    in_txs = obs.incoming_txs
    out_txs = obs.outgoing_txs
    in_count = len(in_txs)
    out_count = len(out_txs)
    unique_in = len({t.from_address.lower() for t in in_txs if t.from_address})
    unique_out = len({t.to_address.lower() for t in out_txs if t.to_address})

    fan_in_ratio = (unique_in / in_count) if in_count else 0.0
    fan_out_ratio = (unique_out / out_count) if out_count else 0.0

    out_ts = sorted(t.timestamp_s for t in out_txs if t.timestamp_s is not None)
    deltas = [b - a for a, b in zip(out_ts, out_ts[1:]) if b >= a]
    median_inter_tx_s = float(statistics.median(deltas)) if deltas else None

    native_out = [t for t in out_txs if t.asset == "NATIVE" and t.value_native > 0]
    round_out_ratio = (
        sum(1 for t in native_out if _is_round_native_amount(t.value_native)) / len(native_out)
        if native_out
        else 0.0
    )
    avg_out_native = (
        sum(t.value_native for t in native_out) / len(native_out) if native_out else 0.0
    )
    total_in_native = sum(t.value_native for t in in_txs if t.asset == "NATIVE")
    total_out_native = sum(t.value_native for t in out_txs if t.asset == "NATIVE")

    all_counterparties = [t.to_address.lower() for t in out_txs if t.to_address] + [
        t.from_address.lower() for t in in_txs if t.from_address
    ]
    total_cp = len(all_counterparties)
    dex_hits = sum(1 for a in all_counterparties if a in KNOWN_DEX_ROUTERS_ETH)
    bridge_hits = sum(1 for a in all_counterparties if a in KNOWN_BRIDGES_RELAYERS_ETH)
    dex_ratio = (dex_hits / total_cp) if total_cp else 0.0
    bridge_ratio = (bridge_hits / total_cp) if total_cp else 0.0

    calldata_out_ratio = (
        sum(1 for t in out_txs if t.has_calldata) / out_count if out_count else 0.0
    )
    plain_eth_out_ratio = (
        sum(1 for t in out_txs if (not t.has_calldata) and t.value_native > 0) / out_count
        if out_count
        else 0.0
    )

    metrics: dict[str, Any] = {
        "tx_count": obs.tx_count,
        "native_balance": round(obs.native_balance, 4),
        "token_holdings_count": obs.token_holdings_count,
        "observed_in_txs": in_count,
        "observed_out_txs": out_count,
        "unique_in_senders": unique_in,
        "unique_out_receivers": unique_out,
        "fan_in_ratio": round(fan_in_ratio, 3),
        "fan_out_ratio": round(fan_out_ratio, 3),
        "median_inter_tx_s": round(median_inter_tx_s, 1) if median_inter_tx_s is not None else None,
        "round_value_out_ratio": round(round_out_ratio, 3),
        "plain_eth_out_ratio": round(plain_eth_out_ratio, 3),
        "calldata_out_ratio": round(calldata_out_ratio, 3),
        "dex_router_hits": dex_hits,
        "bridge_relayer_hits": bridge_hits,
        "total_in_native_window": round(total_in_native, 4),
        "total_out_native_window": round(total_out_native, 4),
    }

    scores: dict[OperationalRole, float] = {
        "exchange_hot_wallet": 0.0,
        "exchange_sweeper": 0.0,
        "mev_arb_bot": 0.0,
        "trading_bot": 0.0,
        "bridge_or_relayer": 0.0,
        "whale_or_treasury": 0.0,
        "unknown_high_volume": 0.0,
    }
    ev: dict[OperationalRole, list[str]] = {k: [] for k in scores}

    # --- 1. Exchange Hot Wallet signals ---
    if obs.tx_count >= 100_000 and obs.native_balance >= 50.0:
        scores["exchange_hot_wallet"] += 0.34
        ev["exchange_hot_wallet"].append(
            f"Very high lifetime nonce ({obs.tx_count:,}) paired with large liquid balance ({obs.native_balance:,.2f} ETH)"
        )
    elif obs.tx_count >= 25_000 and obs.native_balance >= 100.0:
        scores["exchange_hot_wallet"] += 0.24
        ev["exchange_hot_wallet"].append(
            f"High lifetime nonce ({obs.tx_count:,}) with substantial balance ({obs.native_balance:,.2f} ETH)"
        )

    if unique_out >= 8 and fan_out_ratio >= 0.55:
        scores["exchange_hot_wallet"] += 0.24
        ev["exchange_hot_wallet"].append(
            f"Broad withdrawal fan-out ({unique_out} distinct recipients across {out_count} recent outgoing txs, ratio={fan_out_ratio:.2f})"
        )
    elif unique_out >= 4 and out_count >= 5 and fan_out_ratio >= 0.50:
        scores["exchange_hot_wallet"] += 0.14
        ev["exchange_hot_wallet"].append(
            f"Multi-recipient payout fan-out ({unique_out}/{out_count} unique outgoing recipients)"
        )

    if obs.token_holdings_count >= 25:
        scores["exchange_hot_wallet"] += 0.14
        ev["exchange_hot_wallet"].append(
            f"Broad multi-token inventory ({obs.token_holdings_count} ERC-20 holdings)"
        )

    if plain_eth_out_ratio >= 0.55 and out_count >= 5:
        scores["exchange_hot_wallet"] += 0.12
        ev["exchange_hot_wallet"].append(
            f"Mostly direct ETH payouts ({plain_eth_out_ratio:.0%} plain value transfers without contract calldata)"
        )

    if round_out_ratio >= 0.35 and len(native_out) >= 4:
        scores["exchange_hot_wallet"] += 0.08
        ev["exchange_hot_wallet"].append(
            f"Round-number ETH disbursements ({round_out_ratio:.0%} of outgoing transfers)"
        )

    # --- 2. Exchange Sweeper / Deposit Collector signals ---
    if in_count >= 6 and unique_in >= 5 and fan_in_ratio >= 0.55 and unique_out <= 3:
        scores["exchange_sweeper"] += 0.48
        ev["exchange_sweeper"].append(
            f"High fan-in consolidation ({unique_in} unique senders -> {unique_out} destination(s))"
        )
    elif in_count >= 8 and in_count >= max(out_count * 2, 1) and unique_in >= 5:
        scores["exchange_sweeper"] += 0.32
        ev["exchange_sweeper"].append(
            f"Heavy deposit inflow ({in_count} incoming from {unique_in} senders vs {out_count} outgoing)"
        )
    if obs.tx_count >= 10_000 and obs.native_balance < 10.0 and in_count > out_count:
        scores["exchange_sweeper"] += 0.18
        ev["exchange_sweeper"].append(
            f"Low retained balance ({obs.native_balance:.3f} ETH) despite {obs.tx_count:,} lifetime txs (sweep-through profile)"
        )

    # --- 3. MEV / Arbitrage Bot & Trading Bot signals ---
    if dex_hits >= 3 or dex_ratio >= 0.25:
        scores["mev_arb_bot"] += 0.34
        scores["trading_bot"] += 0.30
        ev["mev_arb_bot"].append(
            f"Direct DEX router/aggregator traffic ({dex_hits} hits, {dex_ratio:.0%} of observed counterparties)"
        )
        ev["trading_bot"].append(
            f"Frequent DEX router/aggregator interactions ({dex_hits} hits)"
        )

    if calldata_out_ratio >= 0.70 and out_count >= 5:
        if unique_out <= max(3, int(out_count * 0.35)):
            scores["mev_arb_bot"] += 0.30
            ev["mev_arb_bot"].append(
                f"Concentrated smart-contract execution ({calldata_out_ratio:.0%} calldata txs to only {unique_out} target(s))"
            )
        else:
            scores["trading_bot"] += 0.22
            ev["trading_bot"].append(
                f"Contract-heavy automated execution ({calldata_out_ratio:.0%} calldata txs)"
            )

    if median_inter_tx_s is not None and median_inter_tx_s <= 60.0 and out_count >= 5:
        scores["mev_arb_bot"] += 0.18
        scores["trading_bot"] += 0.16
        ev["mev_arb_bot"].append(
            f"Tight machine cadence (median {median_inter_tx_s:.1f}s between outgoing txs)"
        )
        ev["trading_bot"].append(
            f"Rapid automated cadence (median {median_inter_tx_s:.1f}s between outgoing txs)"
        )

    if obs.tx_count >= 10_000 and obs.native_balance < 25.0 and dex_hits == 0 and bridge_hits == 0:
        if calldata_out_ratio >= 0.50:
            scores["trading_bot"] += 0.24
            ev["trading_bot"].append(
                f"High nonce ({obs.tx_count:,}) with low idle ETH ({obs.native_balance:.2f}) and contract-call profile"
            )
        elif unique_out <= 3 and out_count >= 4:
            scores["mev_arb_bot"] += 0.22
            ev["mev_arb_bot"].append(
                f"High nonce ({obs.tx_count:,}), low idle ETH ({obs.native_balance:.2f}), concentrated target set ({unique_out})"
            )

    # --- 4. Bridge or Gas Relayer signals ---
    if bridge_hits >= 2 or bridge_ratio >= 0.20:
        scores["bridge_or_relayer"] += 0.48
        ev["bridge_or_relayer"].append(
            f"Repeated bridge/relayer contract interactions ({bridge_hits} hits, {bridge_ratio:.0%} of counterparties)"
        )
    if (
        obs.tx_count >= 10_000
        and obs.native_balance < 15.0
        and avg_out_native > 0
        and avg_out_native < 0.05
        and unique_out >= 5
    ):
        scores["bridge_or_relayer"] += 0.26
        ev["bridge_or_relayer"].append(
            f"Small gas-sized disbursements (avg {avg_out_native:.4f} ETH) to {unique_out} recipients with low idle balance"
        )

    # --- 5. Whale or Treasury signals ---
    if obs.native_balance >= 500.0 and obs.tx_count < 25_000:
        scores["whale_or_treasury"] += 0.46
        ev["whale_or_treasury"].append(
            f"Large persistent ETH treasury ({obs.native_balance:,.2f} ETH) with moderate lifetime tx count ({obs.tx_count:,})"
        )
    elif obs.native_balance >= 10_000.0 and unique_out <= 5 and out_count > 0:
        scores["whale_or_treasury"] += 0.34
        ev["whale_or_treasury"].append(
            f"Massive ETH reserve ({obs.native_balance:,.2f} ETH) with low counterparty entropy ({unique_out} recipients)"
        )

    # Existing DB labels boost confidence transparently
    for lbl in obs.existing_labels:
        low = lbl.lower()
        if "exchange_hot" in low:
            scores["exchange_hot_wallet"] += 0.25
            ev["exchange_hot_wallet"].append(f"Corroborated by existing label: {lbl}")
        elif "exchange_deposit" in low or "sweeper" in low:
            scores["exchange_sweeper"] += 0.25
            ev["exchange_sweeper"].append(f"Corroborated by existing label: {lbl}")
        elif "mev" in low or "arbitrage" in low:
            scores["mev_arb_bot"] += 0.25
            ev["mev_arb_bot"].append(f"Corroborated by existing label: {lbl}")
        elif "bridge" in low:
            scores["bridge_or_relayer"] += 0.25
            ev["bridge_or_relayer"].append(f"Corroborated by existing label: {lbl}")
        elif "treasury" in low or "cold_wallet" in low:
            scores["whale_or_treasury"] += 0.25
            ev["whale_or_treasury"].append(f"Corroborated by existing label: {lbl}")

    best_role: OperationalRole = "unknown_high_volume"
    best_score = 0.0
    for role, sc in scores.items():
        if role == "unknown_high_volume":
            continue
        if sc > best_score:
            best_score = sc
            best_role = role

    if best_score < 0.34:
        missing = []
        if in_count == 0 and out_count == 0:
            missing.append("no recent incoming/outgoing transfer history observed in SQLite or Ethplorer")
        if obs.tx_count == 0:
            missing.append("live nonce unavailable")
        reason = "; ".join(missing) if missing else "mixed behavioural signals below confidence threshold"
        return RoleClassification(
            role="unknown_high_volume",
            taxonomy_labels=ROLE_TO_TAXONOMY["unknown_high_volume"],
            confidence=round(max(0.15, best_score), 3),
            evidence=(f"Insufficient discriminating evidence ({reason})",),
            metrics=metrics,
        )

    confidence = min(0.95, max(0.35, best_score))
    return RoleClassification(
        role=best_role,
        taxonomy_labels=ROLE_TO_TAXONOMY[best_role],
        confidence=round(confidence, 3),
        evidence=tuple(ev[best_role]),
        metrics=metrics,
    )


def _default_eth_rpc_batch(
    addresses: Sequence[str],
    rpc_url: str = "https://ethereum-rpc.publicnode.com",
    timeout_s: float = 15.0,
) -> dict[str, tuple[int, float, bool]]:
    """Fetch (nonce, eth_balance, is_contract) for a batch of Ethereum addresses in 1 HTTP call."""
    out: dict[str, tuple[int, float, bool]] = {}
    unique = list(dict.fromkeys(a.lower() for a in addresses if a and a.startswith("0x") and len(a) == 42))
    for i in range(0, len(unique), 15):
        chunk = unique[i : i + 15]
        batch = []
        for idx, addr in enumerate(chunk):
            base = idx * 3
            batch.append({"jsonrpc": "2.0", "id": base + 1, "method": "eth_getTransactionCount", "params": [addr, "latest"]})
            batch.append({"jsonrpc": "2.0", "id": base + 2, "method": "eth_getBalance", "params": [addr, "latest"]})
            batch.append({"jsonrpc": "2.0", "id": base + 3, "method": "eth_getCode", "params": [addr, "latest"]})
        req = urllib.request.Request(
            rpc_url,
            data=json.dumps(batch).encode("utf-8"),
            headers={"Content-Type": "application/json", "User-Agent": "bip-source-tracer/1.0"},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout_s) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            if isinstance(data, list):
                by_id = {item.get("id"): item.get("result") for item in data if isinstance(item, dict)}
                for idx, addr in enumerate(chunk):
                    base = idx * 3
                    nonce = int(by_id.get(base + 1) or "0x0", 16)
                    bal = int(by_id.get(base + 2) or "0x0", 16) / 1e18
                    code = by_id.get(base + 3) or "0x"
                    out[addr] = (nonce, bal, len(code) > 2)
        except Exception as exc:
            log.warning("eth_rpc_batch_failed", extra={"error": str(exc), "count": len(chunk)})
    return out


class SourceWalletTracer:
    """Multi-hop backward funding tracer, role classifier, and cluster builder."""

    def __init__(
        self,
        repo: Repository,
        settings: Settings,
        *,
        hub: FreeDataHub | None = None,
        rpc_batch_fn: Callable[[Sequence[str]], dict[str, tuple[int, float, bool]]] | None = None,
        ethplorer_pace_s: float = 0.55,
    ) -> None:
        self._repo = repo
        self._settings = settings
        self._hub = hub or FreeDataHub()
        self._store = FreeDataStore(repo, settings, hub=self._hub)
        self._labels = LabelStore(repo)
        self._rpc_batch_fn = rpc_batch_fn or _default_eth_rpc_batch
        self._pace_s = ethplorer_pace_s
        self._last_ext_call = 0.0
        self._state_cache: dict[str, tuple[int, float, bool]] = {}
        self._tx_cache: dict[str, tuple[list[ObservedTx], list[ObservedTx]]] = {}

    def _pace(self) -> None:
        if self._pace_s <= 0:
            return
        elapsed = time.monotonic() - self._last_ext_call
        if elapsed < self._pace_s:
            time.sleep(self._pace_s - elapsed)
        self._last_ext_call = time.monotonic()

    # ------------------------------------------------------------------ state & tx loading

    def _load_chain_states(self, chain: str, addresses: Sequence[str], *, use_external: bool) -> None:
        if chain.lower() != "ethereum" or not use_external:
            return
        missing = [a.lower() for a in addresses if a.lower() not in self._state_cache]
        if not missing:
            return
        fetched = self._rpc_batch_fn(missing)
        self._state_cache.update(fetched)

    def _load_db_labels(self, chain: str, address: str) -> list[str]:
        t = schema.wallet_labels
        with self._repo.transaction() as conn:
            rows = conn.execute(
                select(t.c.label, t.c.status).where(
                    t.c.chain == chain.lower(),
                    func.lower(t.c.address) == address.lower(),
                    t.c.value.is_(True),
                )
            ).all()
        return [f"{r[0]}({r[1]})" for r in rows]

    def _load_snapshot_metrics(self, chain: str, address: str) -> tuple[float, int, int, tuple[str, ...]]:
        t = schema.external_intel_snapshots
        with self._repo.transaction() as conn:
            row = conn.execute(
                select(t.c.features_json, t.c.payload_json)
                .where(
                    t.c.chain == chain.lower(),
                    func.lower(t.c.subject) == address.lower(),
                    t.c.kind == "address_profile",
                )
                .order_by(t.c.fetched_at.desc())
                .limit(1)
            ).first()
        if not row:
            return 0.0, 0, 0, ()
        feats = json.loads(row[0] or "{}")
        pay = json.loads(row[1] or "{}")
        gp = pay.get("goplus") or {}
        flags = tuple(str(f) for f in (gp.get("risk_flags") or []))
        return (
            float(feats.get("native_balance") or 0.0),
            int(feats.get("token_holdings_count") or 0),
            int(feats.get("external_tx_count") or 0),
            flags,
        )

    def _load_sqlite_txs(self, chain: str, address: str) -> tuple[list[ObservedTx], list[ObservedTx]]:
        addr = address.lower()
        tr = schema.transfers
        er = schema.entity_relationships
        incoming: list[ObservedTx] = []
        outgoing: list[ObservedTx] = []

        with self._repo.transaction() as conn:
            in_rows = conn.execute(
                select(
                    tr.c.tx_id,
                    tr.c.from_address,
                    tr.c.to_address,
                    tr.c.amount_raw,
                    tr.c.decimals,
                    tr.c.block_time,
                    tr.c.standard,
                )
                .where(tr.c.chain == chain.lower(), func.lower(tr.c.to_address) == addr)
                .order_by(tr.c.id.desc())
                .limit(120)
            ).all()
            out_rows = conn.execute(
                select(
                    tr.c.tx_id,
                    tr.c.from_address,
                    tr.c.to_address,
                    tr.c.amount_raw,
                    tr.c.decimals,
                    tr.c.block_time,
                    tr.c.standard,
                )
                .where(tr.c.chain == chain.lower(), func.lower(tr.c.from_address) == addr)
                .order_by(tr.c.id.desc())
                .limit(120)
            ).all()
            rel_rows = conn.execute(
                select(er.c.source_ref, er.c.target_ref, er.c.kind, er.c.weight, er.c.first_seen_at)
                .where(
                    er.c.chain == chain.lower(),
                    er.c.status == "active",
                    er.c.kind == "funded_by",
                    func.lower(er.c.source_ref) == addr,
                )
                .limit(40)
            ).all()

        def _scale(raw: Any, dec: Any, std: Any) -> tuple[float, str]:
            try:
                d = int(dec) if dec is not None else (18 if chain.lower() == "ethereum" else 9)
                val = float(int(str(raw))) / (10 ** d)
            except (TypeError, ValueError, OverflowError):
                val = 0.0
            asset = "NATIVE" if str(std or "").lower() in ("native", "", "eth", "sol") else str(std)
            return val, asset

        def _ts(dt: Any) -> float | None:
            if dt is None:
                return None
            if isinstance(dt, datetime):
                return dt.timestamp()
            try:
                return float(dt)
            except (TypeError, ValueError):
                return None

        for r in in_rows:
            val, asset = _scale(r[3], r[4], r[6])
            incoming.append(
                ObservedTx(
                    tx_hash=str(r[0] or ""),
                    from_address=str(r[1] or "").lower(),
                    to_address=str(r[2] or "").lower(),
                    value_native=val if asset == "NATIVE" else 0.0,
                    timestamp_s=_ts(r[5]),
                    has_calldata=asset != "NATIVE",
                    asset=asset,
                    source="sqlite_transfers",
                )
            )
        for r in out_rows:
            val, asset = _scale(r[3], r[4], r[6])
            outgoing.append(
                ObservedTx(
                    tx_hash=str(r[0] or ""),
                    from_address=str(r[1] or "").lower(),
                    to_address=str(r[2] or "").lower(),
                    value_native=val if asset == "NATIVE" else 0.0,
                    timestamp_s=_ts(r[5]),
                    has_calldata=asset != "NATIVE",
                    asset=asset,
                    source="sqlite_transfers",
                )
            )
        for r in rel_rows:
            funder = str(r[1] or "").lower()
            if funder and funder != addr and funder != ZERO_ADDRESS:
                incoming.append(
                    ObservedTx(
                        tx_hash="",
                        from_address=funder,
                        to_address=addr,
                        value_native=0.0,
                        timestamp_s=_ts(r[4]),
                        has_calldata=False,
                        asset="NATIVE",
                        source="sqlite_relationships",
                    )
                )
        return incoming, outgoing

    def _load_txs(
        self,
        chain: str,
        address: str,
        *,
        use_external: bool = True,
        ethplorer_limit: int = 50,
    ) -> tuple[list[ObservedTx], list[ObservedTx]]:
        addr = address.lower()
        if addr in self._tx_cache:
            return self._tx_cache[addr]

        incoming, outgoing = self._load_sqlite_txs(chain, addr)
        seen_hashes = {t.tx_hash for t in incoming if t.tx_hash} | {t.tx_hash for t in outgoing if t.tx_hash}

        if use_external and chain.lower() == "ethereum":
            self._pace()
            try:
                ep_txs = self._hub.get_ethplorer_address_transactions(addr, limit=ethplorer_limit)
                for tx in ep_txs:
                    h = str(tx.get("hash") or "")
                    if h and h in seen_hashes:
                        continue
                    frm = str(tx.get("from_address") or "").lower()
                    to = str(tx.get("to_address") or "").lower()
                    val = float(tx.get("value_eth") or 0.0)
                    ts = tx.get("timestamp")
                    ts_f = float(ts) if ts is not None else None
                    inp = str(tx.get("input") or "")
                    has_cd = len(inp) > 2 and inp != "0x"
                    obs_tx = ObservedTx(
                        tx_hash=h,
                        from_address=frm,
                        to_address=to,
                        value_native=val,
                        timestamp_s=ts_f,
                        has_calldata=has_cd,
                        asset="NATIVE",
                        source="ethplorer",
                    )
                    if to == addr and frm and frm != addr:
                        incoming.append(obs_tx)
                    elif frm == addr and to and to != addr:
                        outgoing.append(obs_tx)
                    if h:
                        seen_hashes.add(h)
            except FreeDataError as exc:
                log.debug("ethplorer_txs_unavailable", extra={"address": addr, "error": str(exc)})

        self._tx_cache[addr] = (incoming, outgoing)
        return incoming, outgoing

    def _build_observation(
        self, chain: str, address: str, *, use_external: bool = True
    ) -> WalletObservation:
        addr = address.lower()
        self._load_chain_states(chain, [addr], use_external=use_external)
        snap_bal, snap_toks, snap_txs, gp_flags = self._load_snapshot_metrics(chain, addr)
        if addr in self._state_cache:
            nonce, bal, is_c = self._state_cache[addr]
        else:
            nonce, bal, is_c = snap_txs, snap_bal, False

        incoming, outgoing = self._load_txs(chain, addr, use_external=use_external)
        labels = self._load_db_labels(chain, addr)
        return WalletObservation(
            chain=chain.lower(),
            address=addr,
            tx_count=max(nonce, snap_txs),
            native_balance=bal if addr in self._state_cache else snap_bal,
            is_contract=is_c,
            token_holdings_count=snap_toks,
            incoming_txs=tuple(incoming),
            outgoing_txs=tuple(outgoing),
            existing_labels=tuple(labels),
            goplus_risk_flags=gp_flags,
        )

    # ------------------------------------------------------------------ backward tracing

    def _rank_funders(self, incoming: Sequence[ObservedTx], child: str) -> list[dict[str, Any]]:
        agg: dict[str, dict[str, Any]] = {}
        child_low = child.lower()
        for tx in incoming:
            frm = tx.from_address.lower()
            if not frm or frm == child_low or frm == ZERO_ADDRESS:
                continue
            slot = agg.setdefault(
                frm,
                {
                    "address": frm,
                    "total_native": 0.0,
                    "tx_count": 0,
                    "first_ts": None,
                    "sample_tx_hash": None,
                    "sources": set(),
                },
            )
            slot["total_native"] += float(tx.value_native or 0.0)
            slot["tx_count"] += 1
            if tx.timestamp_s is not None:
                if slot["first_ts"] is None or tx.timestamp_s < slot["first_ts"]:
                    slot["first_ts"] = tx.timestamp_s
            if not slot["sample_tx_hash"] and tx.tx_hash:
                slot["sample_tx_hash"] = tx.tx_hash
            slot["sources"].add(tx.source)

        ranked = list(agg.values())
        ranked.sort(
            key=lambda x: (
                1 if x["total_native"] > 0 else 0,
                x["total_native"],
                x["tx_count"],
            ),
            reverse=True,
        )
        return ranked

    def trace_wallet(
        self,
        chain: str,
        address: str,
        *,
        max_hops: int = 4,
        max_branch_per_hop: int = 2,
        persist: bool = True,
        use_external: bool = True,
    ) -> SourceWalletTrace:
        """Classify a wallet and trace its funding lineage backward up to max_hops."""
        chain_low = chain.lower()
        target = canonical_address(chain_low, address).address.lower()
        root_obs = self._build_observation(chain_low, target, use_external=use_external)
        classification = classify_high_volume_wallet(root_obs)

        hops: list[FundingHop] = []
        source_wallets: list[dict[str, Any]] = []
        visited: set[str] = {target}
        frontier: list[tuple[str, int, WalletObservation]] = [(target, 0, root_obs)]

        while frontier:
            current_addr, depth, current_obs = frontier.pop(0)
            if depth >= max_hops:
                if current_addr != target:
                    source_wallets.append(
                        {
                            "address": current_addr,
                            "hop_depth": depth,
                            "reason": "max_hops_reached",
                            "native_balance": round(current_obs.native_balance, 4),
                            "tx_count": current_obs.tx_count,
                            "is_contract": current_obs.is_contract,
                        }
                    )
                continue

            ranked = self._rank_funders(current_obs.incoming_txs, current_addr)
            if not ranked:
                if current_addr != target:
                    source_wallets.append(
                        {
                            "address": current_addr,
                            "hop_depth": depth,
                            "reason": "earliest_observable_funder",
                            "native_balance": round(current_obs.native_balance, 4),
                            "tx_count": current_obs.tx_count,
                            "is_contract": current_obs.is_contract,
                        }
                    )
                continue

            candidates = ranked[:max_branch_per_hop]
            self._load_chain_states(
                chain_low, [c["address"] for c in candidates], use_external=use_external
            )

            expanded_any = False
            for cand in candidates:
                funder_addr = cand["address"]
                f_nonce, f_bal, f_is_c = self._state_cache.get(funder_addr, (0, 0.0, False))
                f_labels = self._load_db_labels(chain_low, funder_addr)
                f_known = f_labels[0] if f_labels else None

                f_role = None
                if f_is_c:
                    f_role = "contract_or_router"
                elif f_bal >= 5_000.0 and f_nonce < max(current_obs.tx_count, 50_000):
                    f_role = "cold_wallet_or_treasury"
                elif f_nonce >= 50_000 and f_bal >= 100.0:
                    f_role = "exchange_hot_wallet"

                src_label = "+".join(sorted(cand["sources"]))
                hops.append(
                    FundingHop(
                        hop=depth + 1,
                        child_address=current_addr,
                        funder_address=funder_addr,
                        total_native_amount=cand["total_native"],
                        tx_count=cand["tx_count"],
                        first_seen_ts=cand["first_ts"],
                        sample_tx_hash=cand["sample_tx_hash"],
                        source=src_label,
                        funder_role=f_role,
                        funder_native_balance=f_bal if funder_addr in self._state_cache else None,
                        funder_tx_count=f_nonce if funder_addr in self._state_cache else None,
                        funder_known_label=f_known,
                    )
                )

                if funder_addr in visited:
                    continue
                visited.add(funder_addr)
                expanded_any = True

                if f_role == "cold_wallet_or_treasury":
                    source_wallets.append(
                        {
                            "address": funder_addr,
                            "hop_depth": depth + 1,
                            "reason": "cold_wallet_or_treasury",
                            "native_balance": round(f_bal, 4),
                            "tx_count": f_nonce,
                            "is_contract": f_is_c,
                            "known_label": f_known,
                        }
                    )
                elif f_is_c:
                    source_wallets.append(
                        {
                            "address": funder_addr,
                            "hop_depth": depth + 1,
                            "reason": "smart_contract_funder",
                            "native_balance": round(f_bal, 4),
                            "tx_count": f_nonce,
                            "is_contract": True,
                            "known_label": f_known,
                        }
                    )
                elif depth + 1 >= max_hops:
                    source_wallets.append(
                        {
                            "address": funder_addr,
                            "hop_depth": depth + 1,
                            "reason": "max_hops_reached",
                            "native_balance": round(f_bal, 4),
                            "tx_count": f_nonce,
                            "is_contract": f_is_c,
                            "known_label": f_known,
                        }
                    )
                else:
                    next_obs = self._build_observation(
                        chain_low, funder_addr, use_external=use_external
                    )
                    frontier.append((funder_addr, depth + 1, next_obs))

            if not expanded_any and current_addr != target:
                source_wallets.append(
                    {
                        "address": current_addr,
                        "hop_depth": depth,
                        "reason": "cycle_or_visited_stop",
                        "native_balance": round(current_obs.native_balance, 4),
                        "tx_count": current_obs.tx_count,
                        "is_contract": current_obs.is_contract,
                    }
                )

        seen_src: set[str] = set()
        dedup_sources: list[dict[str, Any]] = []
        for sw in source_wallets:
            a = sw["address"]
            if a not in seen_src:
                seen_src.add(a)
                dedup_sources.append(sw)

        primary_root = dedup_sources[0]["address"] if dedup_sources else target
        cluster_id = f"src:{chain_low}:{primary_root[:12]}"
        cluster_members = self._discover_cluster_siblings(chain_low, target, primary_root, hops)

        trace = SourceWalletTrace(
            chain=chain_low,
            address=target,
            is_contract=root_obs.is_contract,
            tx_count=root_obs.tx_count,
            native_balance=root_obs.native_balance,
            classification=classification,
            hops=tuple(hops),
            source_wallets=tuple(dedup_sources),
            cluster_id=cluster_id,
            cluster_members=tuple(sorted(cluster_members)),
            traced_at=datetime.now(timezone.utc).isoformat(),
        )

        if persist:
            self._persist_trace(trace)

        return trace

    def _discover_cluster_siblings(
        self,
        chain: str,
        target: str,
        primary_root: str,
        hops: Sequence[FundingHop],
    ) -> set[str]:
        members: set[str] = {target, primary_root}
        for h in hops:
            members.add(h.child_address)
            members.add(h.funder_address)

        er = schema.entity_relationships
        tr = schema.transfers
        with self._repo.transaction() as conn:
            rel_sibs = conn.execute(
                select(er.c.source_ref)
                .where(
                    er.c.chain == chain,
                    er.c.kind == "funded_by",
                    func.lower(er.c.target_ref) == primary_root.lower(),
                )
                .limit(50)
            ).all()
            for r in rel_sibs:
                if r[0]:
                    members.add(str(r[0]).lower())

            if primary_root != target:
                tx_sibs = conn.execute(
                    select(tr.c.to_address)
                    .where(
                        tr.c.chain == chain,
                        func.lower(tr.c.from_address) == primary_root.lower(),
                    )
                    .distinct()
                    .limit(30)
                ).all()
                for r in tx_sibs:
                    if r[0]:
                        members.add(str(r[0]).lower())
        return members

    def _persist_trace(self, trace: SourceWalletTrace) -> None:
        now = datetime.now(timezone.utc)
        label_items: list[LabelIn] = []
        note_summary = (
            f"role={trace.classification.role} conf={trace.classification.confidence:.2f}; "
            + "; ".join(trace.classification.evidence[:2])
        )[:480]
        for lbl_id in trace.classification.taxonomy_labels:
            try:
                label_items.append(
                    LabelIn(
                        chain=trace.chain,
                        address=trace.address,
                        label=lbl_id,
                        value=True,
                        status="inferred",
                        source="bip:source_tracer",
                        source_ref=trace.cluster_id,
                        observed_at=now,
                        note=note_summary,
                    )
                )
            except Exception:
                pass
        if label_items:
            try:
                self._labels.add(label_items, data_kind="real")
            except Exception as exc:
                log.warning("source_tracer_label_persist_failed", extra={"error": str(exc)})

        er = schema.entity_relationships
        with self._repo.transaction() as conn:
            for hop in trace.hops:
                if hop.child_address == hop.funder_address:
                    continue
                conf = min(0.85, 0.55 + 0.05 * min(hop.tx_count, 6))
                note = (
                    f"source_tracer hop={hop.hop} via {hop.source} "
                    f"({hop.total_native_amount:.4f} native across {hop.tx_count} tx)"
                )[:290]
                stmt = sqlite_insert(er).values(
                    chain=trace.chain,
                    kind="funded_by",
                    source_kind="wallet",
                    source_ref=hop.child_address,
                    target_kind="wallet",
                    target_ref=hop.funder_address,
                    basis="observed",
                    confidence=conf,
                    weight=max(1, hop.tx_count),
                    status="active",
                    note=note,
                    first_seen_at=now,
                    last_seen_at=now,
                )
                stmt = stmt.on_conflict_do_update(
                    index_elements=["chain", "kind", "source_ref", "target_ref"],
                    set_={
                        "weight": func.max(er.c.weight, max(1, hop.tx_count)),
                        "last_seen_at": now,
                        "note": note,
                    },
                )
                conn.execute(stmt)

        self._store.save_snapshot(
            provider="bip_source_tracer",
            kind="source_wallet_trace",
            chain=trace.chain,
            subject=trace.address,
            features={
                "role": trace.classification.role,
                "confidence": trace.classification.confidence,
                "tx_count": trace.tx_count,
                "native_balance": round(trace.native_balance, 4),
                "hop_count": len(trace.hops),
                "source_wallet_count": len(trace.source_wallets),
                "cluster_id": trace.cluster_id,
                "cluster_size": len(trace.cluster_members),
            },
            payload=trace.to_dict(),
            fetched_at=now,
        )

    # ------------------------------------------------------------------ batch watchlist tracing

    def trace_watchlist_high_volume(
        self,
        *,
        chain: str = "ethereum",
        min_tx_count: int = 10_000,
        max_wallets: int = 20,
        max_hops: int = 4,
        persist: bool = True,
        use_external: bool = True,
        only_untraced: bool = False,
    ) -> dict[str, Any]:
        """Classify and trace high-volume watchlist EOAs without ever removing them."""
        chain_low = chain.lower()
        we = schema.watchlist_entries
        snap = schema.external_intel_snapshots

        with self._repo.transaction() as conn:
            wl_rows = conn.execute(
                select(we.c.address, we.c.note).where(we.c.chain == chain_low).order_by(we.c.id.asc())
            ).all()
            traced_addrs = {
                str(r[0]).lower()
                for r in conn.execute(
                    select(snap.c.subject).where(
                        snap.c.chain == chain_low,
                        snap.c.provider == "bip_source_tracer",
                        snap.c.kind == "source_wallet_trace",
                    )
                ).all()
            }

        wl_addrs = [str(r[0]).lower() for r in wl_rows]
        self._load_chain_states(chain_low, wl_addrs, use_external=use_external)

        selected: list[tuple[str, int]] = []
        for addr in wl_addrs:
            if only_untraced and addr in traced_addrs:
                continue
            nonce, _bal, is_c = self._state_cache.get(addr, (0, 0.0, False))
            if is_c:
                continue
            if nonce >= min_tx_count or (not use_external and min_tx_count == 0):
                selected.append((addr, nonce))

        selected.sort(key=lambda x: -x[1])
        selected = selected[:max_wallets]

        traces: list[SourceWalletTrace] = []
        for addr, _ in selected:
            tr = self.trace_wallet(
                chain_low,
                addr,
                max_hops=max_hops,
                persist=persist,
                use_external=use_external,
            )
            traces.append(tr)

        clusters = _consolidate_clusters(traces)
        return {
            "chain": chain_low,
            "watchlist_scanned": len(wl_addrs),
            "high_volume_traced": len(traces),
            "min_tx_count": min_tx_count,
            "traces": [t.to_dict() for t in traces],
            "clusters": clusters,
        }

    def list_persisted_traces(
        self, *, chain: str = "ethereum", limit: int = 50
    ) -> dict[str, Any]:
        """Return latest persisted source-wallet traces and cluster summary from SQLite."""
        t = schema.external_intel_snapshots
        with self._repo.transaction() as conn:
            rows = conn.execute(
                select(t.c.subject, t.c.features_json, t.c.payload_json, t.c.fetched_at)
                .where(
                    t.c.chain == chain.lower(),
                    t.c.provider == "bip_source_tracer",
                    t.c.kind == "source_wallet_trace",
                )
                .order_by(t.c.fetched_at.desc())
                .limit(limit * 3)
            ).all()

        latest_by_addr: dict[str, dict[str, Any]] = {}
        for subj, _feat, pay, fetched_at in rows:
            a = str(subj).lower()
            if a in latest_by_addr:
                continue
            try:
                data = json.loads(pay or "{}")
            except json.JSONDecodeError:
                continue
            if data.get("truncated"):
                continue
            latest_by_addr[a] = data
            if len(latest_by_addr) >= limit:
                break

        traces_dicts = list(latest_by_addr.values())
        clusters = _consolidate_cluster_dicts(traces_dicts)
        return {
            "chain": chain.lower(),
            "count": len(traces_dicts),
            "traces": traces_dicts,
            "clusters": clusters,
        }


def _consolidate_clusters(traces: Sequence[SourceWalletTrace]) -> list[dict[str, Any]]:
    return _consolidate_cluster_dicts([t.to_dict() for t in traces])


def _consolidate_cluster_dicts(traces: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group traced wallets that share a common source wallet or direct funder."""
    by_root: dict[str, dict[str, Any]] = {}
    for tr in traces:
        addr = str(tr.get("address") or "").lower()
        sources = tr.get("source_wallets") or []
        root = str(sources[0]["address"]).lower() if sources else addr
        entry = by_root.setdefault(
            root,
            {
                "cluster_id": tr.get("cluster_id") or f"src:{root[:12]}",
                "source_wallet": root,
                "source_reason": sources[0].get("reason") if sources else "self_root",
                "traced_watchlist_wallets": [],
                "roles": set(),
                "all_members": set(),
            },
        )
        entry["traced_watchlist_wallets"].append(addr)
        role = (tr.get("classification") or {}).get("role")
        if role:
            entry["roles"].add(role)
        for m in tr.get("cluster_members") or []:
            entry["all_members"].add(str(m).lower())
        entry["all_members"].add(addr)
        entry["all_members"].add(root)

    out = []
    for entry in by_root.values():
        out.append(
            {
                "cluster_id": entry["cluster_id"],
                "source_wallet": entry["source_wallet"],
                "source_reason": entry["source_reason"],
                "traced_watchlist_wallets": sorted(set(entry["traced_watchlist_wallets"])),
                "roles": sorted(entry["roles"]),
                "member_count": len(entry["all_members"]),
            }
        )
    out.sort(key=lambda c: (-len(c["traced_watchlist_wallets"]), -c["member_count"]))
    return out

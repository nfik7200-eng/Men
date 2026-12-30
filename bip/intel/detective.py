"""Blockchain & Wallet Detective engine over BIP's operational SQLite database.

Provides deterministic, evidence-backed forensic capabilities:
- Unified entity role & label resolution (exchanges, bridges, mixers, DEX routers, deployers,
  behavioural roles from wallet_labels + 89-label taxonomy + on-chain behaviour).
- Multi-hop money-flow tracing (inbound funding paths & outbound cash-out paths across N hops
  with chronological ordering, amounts, timestamps, and endpoint roles).
- Counterparty profiling and linked-wallet clustering (shared non-exchange funder, shared sink,
  deployed contracts, and stored entity_relationships).
- Suspicious-pattern detection: peel chains, mixer/tumbler exposure, rug-pull deployer behaviour,
  wash-trading loops, sudden wallet drains, and rapid fan-out/smurfing.
- Unified per-wallet Detective Case File dossier and suspect leaderboard.
"""

from __future__ import annotations

from collections import defaultdict, deque
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy import desc, func, or_, select, text

from bip.db import schema
from bip.db.repository import Repository, canonical_address
from bip.db.types import utcnow

EVM_CHAINS = frozenset({"ethereum", "base", "arbitrum", "bnb"})

NATIVE_SYMBOL: dict[str, str] = {
    "ethereum": "ETH",
    "base": "ETH",
    "arbitrum": "ETH",
    "bnb": "BNB",
    "solana": "SOL",
}

NATIVE_DECIMALS: dict[str, int] = {
    "ethereum": 18,
    "base": 18,
    "arbitrum": 18,
    "bnb": 18,
    "solana": 9,
}

# Curated high-confidence public infrastructure directory (lowercase for EVM, exact for Solana).
# Tuple: (role, entity_name)
KNOWN_ENTITIES: dict[str, tuple[str, str]] = {
    # Mixers / Tumblers
    "0x12d66f87a04a9e220743712ce6d9bb1b5616b8fc": ("mixer", "Tornado Cash 0.1 ETH"),
    "0x47ce0c6ed5b0ce3d3a51fdb1c52dc66a7c3c2936": ("mixer", "Tornado Cash 1 ETH"),
    "0x910cbd523d972eb0a6f4cae4618ad62622b39dbf": ("mixer", "Tornado Cash 10 ETH"),
    "0xa160cdab225685da1d56aa342ad8841c3b53f291": ("mixer", "Tornado Cash 100 ETH"),
    "0xd90e2f925da726b50c4ed8d0fb90ad053324f31b": ("mixer", "Tornado Cash Router"),
    "0x722122df12d4e14e13ac3b6895a86e84145b6967": ("mixer", "Tornado Cash Proxy"),
    "0xfa7093cdd9ee6932b4eb2c9e1cde7ce00b1fa4b9": ("mixer", "Railgun Relay"),
    "0xff1f2b4adb9df6fc8eafecdcbf96a2b351680455": ("mixer", "Aztec Connect"),
    # Bridges
    "0x5c7bcd6e7de5423a257d81b442095a1a6ced35c5": ("bridge", "Across SpokePool"),
    "0x8731d54e9d02c286767d56ac03e8037c07e01e98": ("bridge", "Stargate Router"),
    "0x3ee18b2214aff97000d974cf647e7c347e8fa585": ("bridge", "Wormhole Token Bridge"),
    "0x8315177ab297ba92a06054ce80a67ed4dbd7ed3a": ("bridge", "Arbitrum Bridge"),
    "0x3154cf16ccdb4c6d922629664174b904d80f2c35": ("bridge", "Base Bridge"),
    "0xbeb5fc579115071764c7423a4f12edde41f106ed": ("bridge", "Optimism Portal"),
    "0xa0c68c638235ee32657e8f720a23cec1bfc77c77": ("bridge", "Polygon PoS Bridge"),
    "0x2796317b0ff8538f253012862c06787adfb8ceb6": ("bridge", "Synapse Bridge"),
    "0x66a71dcef29a0ffbdbe3c6a460a3b5bc225cd675": ("bridge", "LayerZero Endpoint"),
    # Major Exchanges (hot wallets)
    "0x28c6c06298d514db089934071355e5743bf21d60": ("exchange", "Binance 14"),
    "0x21a31ee1afc51d94c2efccaa2092ad1028285549": ("exchange", "Binance 15"),
    "0xdfd5293d8e347dfe59e90efd55b2956a1343963d": ("exchange", "Binance 16"),
    "0x56eddb7aa87536c09ccc2793473599fd21a8b17f": ("exchange", "Binance 17"),
    "0x71660c4005ba85c37ccec55d0c4493e66fe775d3": ("exchange", "Coinbase 1"),
    "0x503828976d22510aad0201ac7ec88293211d23da": ("exchange", "Coinbase 2"),
    "0xddfabcdc4d8ffc6d5beaf154f18b778f892a0740": ("exchange", "Coinbase 3"),
    "0xa9d1e08c7793af67e9d92fe308d5697fb81d3e43": ("exchange", "Coinbase 10"),
    "0x2910543af39aba0cd09dbb2d50200b3e800a63d2": ("exchange", "Kraken"),
    "0x6cc5f688a315f3dc28a7781717a9a798a59fda7b": ("exchange", "OKX"),
    "0xf89d7b9c864f589bbf53a82105107622b35eaa40": ("exchange", "Bybit"),
    "0x77134cbc06cb00b66f4c7e623d5fdbf6777635ec": ("exchange", "Bitfinex"),
    # DEX Routers
    "0x7a250d5630b4cf539739df2c5dacb4c659f2488d": ("dex", "Uniswap V2 Router"),
    "0xe592427a0aece92de3edee1f18e0157c05861564": ("dex", "Uniswap V3 Router"),
    "0x3fc91a3afd70395cd496c647d5a6cc9d4b2b7fad": ("dex", "Uniswap Universal Router"),
    "0x1111111254eeb25477b68fb85ed929f73a960582": ("dex", "1inch Aggregation Router"),
    "0xdef1c0ded9bec7f1a1670819833240f027b25eff": ("dex", "0x Exchange Proxy"),
    "JUP6LkbZbjS1jKKwapdHNy74zcZ3tLUZoi5QNyVTaV4": ("dex", "Jupiter v6"),
    "675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8": ("dex", "Raydium AMM"),
}

INFRA_ROLES = frozenset({"exchange", "bridge", "dex", "mixer"})
ZERO_ADDRESS = "0x0000000000000000000000000000000000000000"


def _norm(chain: str, addr: str | None) -> str:
    if not addr:
        return ""
    return addr.lower() if chain in EVM_CHAINS else addr


def _iso(dt: datetime | str | None) -> str | None:
    if dt is None:
        return None
    if isinstance(dt, str):
        return dt
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.isoformat()


def _parse_dt(val: datetime | str | None) -> datetime | None:
    if val is None:
        return None
    if isinstance(val, datetime):
        return val if val.tzinfo is not None else val.replace(tzinfo=timezone.utc)
    try:
        dt = datetime.fromisoformat(str(val).replace("Z", "+00:00"))
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _scaled_amount(raw: str | int | None, decimals: int | None) -> float:
    if raw is None or raw == "":
        return 0.0
    try:
        val = Decimal(str(raw))
    except Exception:
        return 0.0
    if val <= 0:
        return 0.0
    dec = decimals if decimals is not None and 0 <= decimals <= 36 else 0
    try:
        return float(val / (Decimal(10) ** dec))
    except Exception:
        return 0.0


def _format_amount(amount: float, symbol: str) -> str:
    if amount == 0:
        return f"0 {symbol}"
    if amount >= 1000:
        return f"{amount:,.2f} {symbol}"
    if amount >= 1:
        return f"{amount:.4f} {symbol}"
    return f"{amount:.6f} {symbol}"


@dataclass(slots=True)
class _FlowEdge:
    tx_id: str
    from_address: str
    to_address: str
    asset: str
    asset_symbol: str
    amount_raw: str
    amount: float
    decimals: int | None
    block_number: int | None
    timestamp: datetime | None
    source: str  # "native_tx" | "token_transfer"


class WalletDetective:
    """DB-backed blockchain & wallet forensic detective."""

    def __init__(self, repo: Repository) -> None:
        self._repo = repo

    # ------------------------------------------------------------------ entity roles & labels

    def resolve_entities_batch(
        self, chain: str, addresses: set[str] | list[str]
    ) -> dict[str, dict[str, Any]]:
        """Resolve roles, known entity names, wallet_labels, and taxonomy assignments in batch."""
        normed = sorted({_norm(chain, a) for a in addresses if a and _norm(chain, a) != ZERO_ADDRESS})
        out: dict[str, dict[str, Any]] = {}
        for a in normed:
            roles: set[str] = set()
            entity_name: str | None = None
            known = KNOWN_ENTITIES.get(a)
            if known:
                roles.add(known[0])
                entity_name = known[1]
            out[a] = {
                "address": a,
                "entity_name": entity_name,
                "roles": roles,
                "labels": [],
                "taxonomy": [],
            }
        if not normed:
            return out

        wl = schema.wallet_labels
        txs = schema.transactions
        with self._repo.transaction() as conn:
            # 1. wallet_labels
            for i in range(0, len(normed), 250):
                chunk = normed[i : i + 250]
                rows = conn.execute(
                    select(wl.c.address, wl.c.label, wl.c.dimension, wl.c.source, wl.c.status)
                    .where(wl.c.chain == chain, wl.c.address.in_(chunk))
                ).all()
                for r in rows:
                    addr = _norm(chain, str(r.address))
                    if addr not in out:
                        continue
                    lbl = str(r.label)
                    out[addr]["labels"].append(
                        {"label": lbl, "dimension": r.dimension, "source": r.source, "status": r.status}
                    )
                    low = lbl.lower()
                    if "exchange" in low or "cex" in low:
                        out[addr]["roles"].add("exchange")
                    elif "bridge" in low:
                        out[addr]["roles"].add("bridge")
                    elif "mixer" in low or "tumbler" in low or "tornado" in low:
                        out[addr]["roles"].add("mixer")
                    elif "scam" in low or "phish" in low or "drainer" in low or "rug" in low or "exploit" in low:
                        out[addr]["roles"].add("scammer")
                    elif "victim" in low:
                        out[addr]["roles"].add("victim")
                    elif "deployer" in low:
                        out[addr]["roles"].add("deployer")
                    elif "dex" in low or "amm" in low or "router" in low:
                        out[addr]["roles"].add("dex")
                    elif "smart_contract" in low or "program" in low:
                        out[addr]["roles"].add("contract")

            # 2. Deployer check via transactions.created_contract
            for i in range(0, len(normed), 250):
                chunk = normed[i : i + 250]
                dep_rows = conn.execute(
                    select(txs.c.from_address, func.count(txs.c.id).label("cnt"))
                    .where(
                        txs.c.chain == chain,
                        txs.c.from_address.in_(chunk),
                        txs.c.created_contract.is_not(None),
                        txs.c.created_contract != "",
                    )
                    .group_by(txs.c.from_address)
                ).all()
                for r in dep_rows:
                    addr = _norm(chain, str(r.from_address))
                    if addr in out:
                        out[addr]["roles"].add("deployer")

            # 3. 89-label taxonomy assignments (if tables exist)
            try:
                for i in range(0, len(normed), 200):
                    chunk = normed[i : i + 200]
                    placeholders = ",".join(f":a{idx}" for idx in range(len(chunk)))
                    params = {"chain": chain, **{f"a{idx}": v for idx, v in enumerate(chunk)}}
                    trows = conn.execute(
                        text(
                            f"SELECT cs.ref, tl.canonical_key, tl.name, ca.dimension, ca.confidence "
                            f"FROM classification_subjects cs "
                            f"JOIN classification_assignments ca ON ca.subject_id = cs.id "
                            f"JOIN taxonomy_labels tl ON tl.id = ca.label_id "
                            f"WHERE cs.chain = :chain AND cs.ref IN ({placeholders}) "
                            f"AND ca.status = 'active' AND ca.polarity = 'positive' "
                            f"ORDER BY ca.confidence DESC"
                        ),
                        params,
                    ).all()
                    for r in trows:
                        addr = _norm(chain, str(r[0]))
                        if addr not in out:
                            continue
                        key, name, dim, conf = str(r[1]), str(r[2]), str(r[3]), float(r[4] or 0.0)
                        if len(out[addr]["taxonomy"]) < 12:
                            out[addr]["taxonomy"].append(
                                {"key": key, "name": name, "dimension": dim, "confidence": round(conf, 3)}
                            )
                        low = f"{key} {name}".lower()
                        if "exchange" in low:
                            out[addr]["roles"].add("exchange")
                        if "bridge" in low:
                            out[addr]["roles"].add("bridge")
                        if "mixer" in low or "tumbler" in low:
                            out[addr]["roles"].add("mixer")
                        if "deployer" in low:
                            out[addr]["roles"].add("deployer")
                        if "scam" in low or "rug" in low or "drainer" in low:
                            out[addr]["roles"].add("scammer")
            except Exception:
                pass

        for info in out.values():
            info["roles"] = sorted(info["roles"])
        return out

    # ------------------------------------------------------------------ edge loading

    def _load_edges_for_addresses(
        self,
        chain: str,
        addresses: set[str],
        *,
        direction: str = "both",
        limit_per_table: int = 1500,
    ) -> list[_FlowEdge]:
        if not addresses:
            return []
        addr_list = sorted(addresses)
        edges: list[_FlowEdge] = []
        txs = schema.transactions
        trf = schema.transfers
        native_sym = NATIVE_SYMBOL.get(chain, chain.upper())
        native_dec = NATIVE_DECIMALS.get(chain, 18)

        with self._repo.transaction() as conn:
            # 1. Native value transactions
            tx_conds = []
            if direction in ("outbound", "both"):
                tx_conds.append(txs.c.from_address.in_(addr_list))
            if direction in ("inbound", "both"):
                tx_conds.append(txs.c.to_address.in_(addr_list))
            tx_rows = conn.execute(
                select(
                    txs.c.tx_id,
                    txs.c.from_address,
                    txs.c.to_address,
                    txs.c.value_raw,
                    txs.c.block_number,
                    txs.c.slot,
                    txs.c.block_time,
                )
                .where(
                    txs.c.chain == chain,
                    or_(*tx_conds),
                    txs.c.value_raw.is_not(None),
                    txs.c.value_raw != "0",
                    txs.c.value_raw != "",
                )
                .order_by(desc(txs.c.block_time))
                .limit(limit_per_table)
            ).all()
            for r in tx_rows:
                fa = _norm(chain, r.from_address)
                ta = _norm(chain, r.to_address)
                if not fa or not ta or fa == ZERO_ADDRESS or ta == ZERO_ADDRESS:
                    continue
                amt = _scaled_amount(r.value_raw, native_dec)
                if amt <= 0:
                    continue
                edges.append(
                    _FlowEdge(
                        tx_id=str(r.tx_id),
                        from_address=fa,
                        to_address=ta,
                        asset="native",
                        asset_symbol=native_sym,
                        amount_raw=str(r.value_raw),
                        amount=amt,
                        decimals=native_dec,
                        block_number=r.block_number if r.block_number is not None else r.slot,
                        timestamp=_parse_dt(r.block_time),
                        source="native_tx",
                    )
                )

            # 2. Token / structured transfers
            tr_conds = []
            if direction in ("outbound", "both"):
                tr_conds.append(trf.c.from_address.in_(addr_list))
            if direction in ("inbound", "both"):
                tr_conds.append(trf.c.to_address.in_(addr_list))
            tr_rows = conn.execute(
                select(
                    trf.c.tx_id,
                    trf.c.from_address,
                    trf.c.to_address,
                    trf.c.token,
                    trf.c.standard,
                    trf.c.amount_raw,
                    trf.c.decimals,
                    trf.c.block_number,
                    trf.c.slot,
                    trf.c.block_time,
                )
                .where(trf.c.chain == chain, or_(*tr_conds))
                .order_by(desc(trf.c.block_time))
                .limit(limit_per_table)
            ).all()
            for r in tr_rows:
                fa = _norm(chain, r.from_address)
                ta = _norm(chain, r.to_address)
                if not fa or not ta or fa == ZERO_ADDRESS or ta == ZERO_ADDRESS:
                    continue
                is_native = not r.token or str(r.standard or "").lower() == "native"
                dec = r.decimals if r.decimals is not None else (native_dec if is_native else 18)
                amt = _scaled_amount(r.amount_raw, dec)
                if amt <= 0:
                    continue
                tok = "native" if is_native else _norm(chain, str(r.token))
                sym = native_sym if is_native else f"{tok[:8]}…{tok[-4:]}" if len(tok) > 14 else tok
                edges.append(
                    _FlowEdge(
                        tx_id=str(r.tx_id),
                        from_address=fa,
                        to_address=ta,
                        asset=tok,
                        asset_symbol=sym,
                        amount_raw=str(r.amount_raw),
                        amount=amt,
                        decimals=dec,
                        block_number=r.block_number if r.block_number is not None else r.slot,
                        timestamp=_parse_dt(r.block_time),
                        source="token_transfer",
                    )
                )

        # Deduplicate native tx + native transfer rows sharing (tx_id, from, to, asset, amount_raw)
        seen: set[tuple[str, str, str, str, str]] = set()
        deduped: list[_FlowEdge] = []
        for e in edges:
            key = (e.tx_id, e.from_address, e.to_address, e.asset, e.amount_raw)
            if key not in seen:
                seen.add(key)
                deduped.append(e)
        return deduped

    # ------------------------------------------------------------------ multi-hop money-flow tracer

    def trace_money_flow(
        self,
        chain: str,
        address: str,
        *,
        direction: str = "both",
        max_hops: int = 3,
        max_branch: int = 12,
    ) -> dict[str, Any]:
        """Trace multi-hop funding (inbound) and cash-out (outbound) money flows."""
        ref = canonical_address(chain, address)
        root = _norm(ref.chain, ref.address)
        hops_cap = max(1, min(int(max_hops), 5))
        dir_mode = direction if direction in ("inbound", "outbound", "both") else "both"

        node_hops: dict[str, int] = {root: 0}
        traced_edges: list[dict[str, Any]] = []
        funding_paths: list[dict[str, Any]] = []
        cashout_paths: list[dict[str, Any]] = []

        def _bfs(step_dir: str) -> None:
            # Queue items: (current_addr, hop_index, ref_time, path_nodes, path_edges)
            frontier: deque[tuple[str, int, datetime | None, list[str], list[dict[str, Any]]]] = deque(
                [(root, 0, None, [root], [])]
            )
            visited_at_hop: dict[str, int] = {root: 0}
            seen_edge_keys: set[tuple[str, str, str, str, str]] = set()

            for hop in range(1, hops_cap + 1):
                if not frontier:
                    break
                level_items = [item for item in frontier if item[1] == hop - 1]
                frontier = deque(item for item in frontier if item[1] != hop - 1)
                if not level_items:
                    break
                query_addrs = {item[0] for item in level_items}
                # Never expand through mega-infrastructure (exchanges/DEX/bridges/mixers) beyond reaching them!
                if hop > 1:
                    meta_check = self.resolve_entities_batch(ref.chain, query_addrs)
                    query_addrs = {
                        a for a in query_addrs
                        if not (set(meta_check.get(a, {}).get("roles", [])) & INFRA_ROLES)
                    }
                    if not query_addrs:
                        break

                raw_edges = self._load_edges_for_addresses(
                    ref.chain, query_addrs, direction=step_dir, limit_per_table=1200
                )
                by_addr: dict[str, list[_FlowEdge]] = defaultdict(list)
                for e in raw_edges:
                    if step_dir == "outbound":
                        by_addr[e.from_address].append(e)
                    else:
                        by_addr[e.to_address].append(e)

                for cur_addr, cur_hop, ref_time, path_nodes, path_edges in level_items:
                    if cur_addr not in query_addrs:
                        continue
                    cands = by_addr.get(cur_addr, [])
                    # Chronological filtering: outbound hops must be >= prior timestamp; inbound <= prior timestamp
                    filtered: list[_FlowEdge] = []
                    for e in cands:
                        nxt = e.to_address if step_dir == "outbound" else e.from_address
                        if nxt in path_nodes or nxt == cur_addr:
                            continue
                        if ref_time is not None and e.timestamp is not None:
                            if step_dir == "outbound" and e.timestamp < ref_time - timedelta(seconds=60):
                                continue
                            if step_dir == "inbound" and e.timestamp > ref_time + timedelta(seconds=60):
                                continue
                        filtered.append(e)
                    # Prioritize largest transfers per hop
                    filtered.sort(key=lambda x: x.amount, reverse=True)
                    for e in filtered[:max_branch]:
                        nxt = e.to_address if step_dir == "outbound" else e.from_address
                        edge_obj = {
                            "direction": step_dir,
                            "hop": hop,
                            "tx_id": e.tx_id,
                            "from_address": e.from_address,
                            "to_address": e.to_address,
                            "asset": e.asset,
                            "asset_symbol": e.asset_symbol,
                            "amount": round(e.amount, 8),
                            "amount_display": _format_amount(e.amount, e.asset_symbol),
                            "amount_raw": e.amount_raw,
                            "block_number": e.block_number,
                            "timestamp": _iso(e.timestamp),
                        }
                        ekey = (step_dir, e.tx_id, e.from_address, e.to_address, e.asset)
                        if ekey not in seen_edge_keys:
                            seen_edge_keys.add(ekey)
                            traced_edges.append(edge_obj)
                        new_nodes = [*path_nodes, nxt]
                        new_edges = [*path_edges, edge_obj]
                        if nxt not in node_hops or hop < node_hops[nxt]:
                            node_hops[nxt] = hop
                        if step_dir == "inbound":
                            funding_paths.append(
                                {
                                    "hops": hop,
                                    "source": nxt,
                                    "path": list(reversed(new_nodes)),
                                    "amount": round(e.amount, 8),
                                    "amount_display": edge_obj["amount_display"],
                                    "asset_symbol": e.asset_symbol,
                                    "timestamp": edge_obj["timestamp"],
                                    "tx_ids": [pe["tx_id"] for pe in reversed(new_edges)],
                                }
                            )
                        else:
                            cashout_paths.append(
                                {
                                    "hops": hop,
                                    "destination": nxt,
                                    "path": new_nodes,
                                    "amount": round(e.amount, 8),
                                    "amount_display": edge_obj["amount_display"],
                                    "asset_symbol": e.asset_symbol,
                                    "timestamp": edge_obj["timestamp"],
                                    "tx_ids": [pe["tx_id"] for pe in new_edges],
                                }
                            )
                        if nxt not in visited_at_hop:
                            visited_at_hop[nxt] = hop
                            frontier.append((nxt, hop, e.timestamp, new_nodes, new_edges))

        if dir_mode in ("inbound", "both"):
            _bfs("inbound")
        if dir_mode in ("outbound", "both"):
            _bfs("outbound")

        entity_meta = self.resolve_entities_batch(ref.chain, set(node_hops.keys()))
        nodes = [
            {
                "address": addr,
                "hop": hop,
                "is_subject": addr == root,
                "entity_name": entity_meta.get(addr, {}).get("entity_name"),
                "roles": entity_meta.get(addr, {}).get("roles", []),
            }
            for addr, hop in sorted(node_hops.items(), key=lambda kv: (kv[1], kv[0]))
        ]

        # Annotate funding & cash-out paths with endpoint entity roles
        for fp in funding_paths:
            meta = entity_meta.get(fp["source"], {})
            fp["source_entity"] = meta.get("entity_name")
            fp["source_roles"] = meta.get("roles", [])
        for cp in cashout_paths:
            meta = entity_meta.get(cp["destination"], {})
            cp["destination_entity"] = meta.get("entity_name")
            cp["destination_roles"] = meta.get("roles", [])
            cp["is_cashout_endpoint"] = bool(set(cp["destination_roles"]) & {"exchange", "bridge", "mixer"})

        # Sort cashout paths: real endpoints (exchange/bridge/mixer) first, then amount desc
        cashout_paths.sort(key=lambda x: (not x["is_cashout_endpoint"], -x["amount"]))
        funding_paths.sort(key=lambda x: (x["hops"], -x["amount"]))

        return {
            "chain": ref.chain,
            "address": root,
            "direction": dir_mode,
            "max_hops": hops_cap,
            "node_count": len(nodes),
            "edge_count": len(traced_edges),
            "nodes": nodes[:150],
            "edges": traced_edges[:250],
            "funding_paths": funding_paths[:40],
            "cashout_paths": cashout_paths[:40],
        }

    # ------------------------------------------------------------------ counterparties & clustering

    def analyze_counterparties_and_cluster(
        self, chain: str, address: str, *, limit: int = 25
    ) -> dict[str, Any]:
        """Rank counterparties and surface linked/clustered wallets with link reasons."""
        ref = canonical_address(chain, address)
        root = _norm(ref.chain, ref.address)
        direct_edges = self._load_edges_for_addresses(ref.chain, {root}, direction="both", limit_per_table=2500)

        cp_stats: dict[str, dict[str, Any]] = {}
        inbound_funders: set[str] = set()
        outbound_sinks: set[str] = set()

        for e in direct_edges:
            if e.from_address == root and e.to_address != root:
                peer = e.to_address
                outbound_sinks.add(peer)
                d = "outbound"
            elif e.to_address == root and e.from_address != root:
                peer = e.from_address
                inbound_funders.add(peer)
                d = "inbound"
            else:
                continue
            st = cp_stats.setdefault(
                peer,
                {
                    "address": peer,
                    "inbound_count": 0,
                    "outbound_count": 0,
                    "inbound_amount": 0.0,
                    "outbound_amount": 0.0,
                    "assets": set(),
                    "first_seen": e.timestamp,
                    "last_seen": e.timestamp,
                },
            )
            if d == "inbound":
                st["inbound_count"] += 1
                st["inbound_amount"] += e.amount
            else:
                st["outbound_count"] += 1
                st["outbound_amount"] += e.amount
            st["assets"].add(e.asset_symbol)
            if e.timestamp is not None:
                if st["first_seen"] is None or e.timestamp < st["first_seen"]:
                    st["first_seen"] = e.timestamp
                if st["last_seen"] is None or e.timestamp > st["last_seen"]:
                    st["last_seen"] = e.timestamp

        # Resolve roles of direct peers so we exclude exchange hot wallets from shared-funder clustering
        peer_meta = self.resolve_entities_batch(ref.chain, set(cp_stats.keys()) | {root})

        linked: dict[str, dict[str, Any]] = {}

        def _add_link(addr: str, reason: str, conf: float, detail: str) -> None:
            if not addr or addr == root or addr == ZERO_ADDRESS:
                return
            rec = linked.setdefault(
                addr,
                {"address": addr, "reasons": set(), "confidence": 0.0, "details": []},
            )
            rec["reasons"].add(reason)
            rec["confidence"] = max(rec["confidence"], conf)
            if detail not in rec["details"] and len(rec["details"]) < 5:
                rec["details"].append(detail)

        # 1. Shared non-exchange funder
        non_infra_funders = [
            f for f in inbound_funders
            if not (set(peer_meta.get(f, {}).get("roles", [])) & INFRA_ROLES)
        ][:20]
        if non_infra_funders:
            funder_edges = self._load_edges_for_addresses(
                ref.chain, set(non_infra_funders), direction="outbound", limit_per_table=1000
            )
            co_funded_counts: dict[tuple[str, str], int] = defaultdict(int)
            for e in funder_edges:
                if e.to_address != root and e.to_address != e.from_address:
                    co_funded_counts[(e.to_address, e.from_address)] += 1
            for (sibling, funder), cnt in sorted(co_funded_counts.items(), key=lambda kv: -kv[1])[:40]:
                _add_link(
                    sibling,
                    "shared_funder",
                    0.78 if cnt >= 2 else 0.65,
                    f"Co-funded by {funder[:10]}… ({cnt} tx)",
                )

        # 2. Shared non-exchange sink / cash-out target
        non_infra_sinks = [
            s for s in outbound_sinks
            if not (set(peer_meta.get(s, {}).get("roles", [])) & INFRA_ROLES)
        ][:20]
        if non_infra_sinks:
            sink_edges = self._load_edges_for_addresses(
                ref.chain, set(non_infra_sinks), direction="inbound", limit_per_table=1000
            )
            co_sink_counts: dict[tuple[str, str], int] = defaultdict(int)
            for e in sink_edges:
                if e.from_address != root and e.from_address != e.to_address:
                    co_sink_counts[(e.from_address, e.to_address)] += 1
            for (sibling, sink), cnt in sorted(co_sink_counts.items(), key=lambda kv: -kv[1])[:40]:
                _add_link(
                    sibling,
                    "shared_cashout_sink",
                    0.75 if cnt >= 2 else 0.62,
                    f"Both sent funds to {sink[:10]}… ({cnt} tx)",
                )

        # 3. Stored entity_relationships & deployed contracts
        er = schema.entity_relationships
        txs = schema.transactions
        with self._repo.transaction() as conn:
            rel_rows = conn.execute(
                select(er.c.kind, er.c.source_ref, er.c.target_ref, er.c.confidence, er.c.basis)
                .where(
                    er.c.chain == ref.chain,
                    or_(er.c.source_ref == root, er.c.target_ref == root),
                    er.c.status == "active",
                )
                .order_by(desc(er.c.confidence))
                .limit(60)
            ).all()
            for r in rel_rows:
                other = _norm(ref.chain, str(r.target_ref if _norm(ref.chain, str(r.source_ref)) == root else r.source_ref))
                if other != root:
                    _add_link(
                        other,
                        f"relationship:{r.kind}",
                        float(r.confidence or 0.5),
                        f"{r.kind} ({r.basis})",
                    )

            dep_rows = conn.execute(
                select(txs.c.created_contract, txs.c.tx_id)
                .where(
                    txs.c.chain == ref.chain,
                    txs.c.from_address == root,
                    txs.c.created_contract.is_not(None),
                    txs.c.created_contract != "",
                )
                .limit(30)
            ).all()
            for r in dep_rows:
                caddr = _norm(ref.chain, str(r.created_contract))
                _add_link(caddr, "deployed_contract", 0.98, f"Deployed in tx {str(r.tx_id)[:12]}…")

        # Enrich linked wallets with roles
        linked_meta = self.resolve_entities_batch(ref.chain, set(linked.keys()))
        linked_out = []
        for addr, rec in linked.items():
            m = linked_meta.get(addr, {})
            # Never cluster massive exchange hot wallets as "linked siblings"
            if "exchange" in m.get("roles", []) and "shared_funder" in rec["reasons"]:
                continue
            linked_out.append(
                {
                    "address": addr,
                    "entity_name": m.get("entity_name"),
                    "roles": m.get("roles", []),
                    "reasons": sorted(rec["reasons"]),
                    "confidence": round(rec["confidence"], 3),
                    "details": rec["details"],
                }
            )
        linked_out.sort(key=lambda x: (-x["confidence"], -len(x["reasons"]), x["address"]))

        counterparties_out = []
        for addr, st in cp_stats.items():
            m = peer_meta.get(addr, {})
            total_cnt = st["inbound_count"] + st["outbound_count"]
            total_vol = st["inbound_amount"] + st["outbound_amount"]
            counterparties_out.append(
                {
                    "address": addr,
                    "entity_name": m.get("entity_name"),
                    "roles": m.get("roles", []),
                    "inbound_count": st["inbound_count"],
                    "outbound_count": st["outbound_count"],
                    "total_count": total_cnt,
                    "inbound_amount": round(st["inbound_amount"], 6),
                    "outbound_amount": round(st["outbound_amount"], 6),
                    "assets": sorted(st["assets"])[:8],
                    "first_seen": _iso(st["first_seen"]),
                    "last_seen": _iso(st["last_seen"]),
                    "_sort_vol": total_vol,
                }
            )
        counterparties_out.sort(key=lambda x: (-x["total_count"], -x["_sort_vol"]))
        for item in counterparties_out:
            item.pop("_sort_vol", None)

        return {
            "chain": ref.chain,
            "address": root,
            "counterparty_count": len(counterparties_out),
            "counterparties": counterparties_out[:limit],
            "linked_wallet_count": len(linked_out),
            "linked_wallets": linked_out[:limit],
        }

    # ------------------------------------------------------------------ suspicious-pattern detection

    def detect_suspicious_patterns(
        self,
        chain: str,
        address: str,
        *,
        trace_data: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Run 6 forensic pattern detectors over stored on-chain observations."""
        ref = canonical_address(chain, address)
        root = _norm(ref.chain, ref.address)
        trace = trace_data or self.trace_money_flow(ref.chain, root, direction="both", max_hops=3)
        direct_edges = self._load_edges_for_addresses(ref.chain, {root}, direction="both", limit_per_table=2500)
        findings: list[dict[str, Any]] = []

        # 1. Mixer / Tumbler exposure (direct or multi-hop)
        mixer_hits = []
        for n in trace["nodes"]:
            if not n["is_subject"] and "mixer" in n.get("roles", []):
                mixer_hits.append(n)
        if mixer_hits:
            min_hop = min(h["hop"] for h in mixer_hits)
            sev = "critical" if min_hop == 1 else "high"
            conf = 0.95 if min_hop == 1 else 0.80
            names = [h.get("entity_name") or h["address"][:12] for h in mixer_hits[:5]]
            mixer_addrs = {h["address"] for h in mixer_hits}
            ev_txs = [
                e["tx_id"] for e in trace["edges"]
                if e["from_address"] in mixer_addrs or e["to_address"] in mixer_addrs
            ][:8]
            findings.append(
                {
                    "pattern": "mixer_interaction",
                    "severity": sev,
                    "confidence": conf,
                    "title": f"Mixer/tumbler exposure ({min_hop}-hop)",
                    "summary": f"Observed {min_hop}-hop flow connected to mixer/tumbler: {', '.join(names)}.",
                    "evidence": {
                        "min_hop": min_hop,
                        "mixers": [
                            {"address": h["address"], "name": h.get("entity_name"), "hop": h["hop"]}
                            for h in mixer_hits[:5]
                        ],
                        "tx_ids": ev_txs,
                    },
                }
            )

        # 2. Peel chain detection (sequential outbound hops forwarding 50–98% + peeling remainder)
        out_edges_by_sender: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for e in trace["edges"]:
            if e["direction"] == "outbound":
                out_edges_by_sender[e["from_address"]].append(e)

        peel_chains: list[dict[str, Any]] = []
        for path_info in trace["cashout_paths"]:
            path = path_info["path"]
            if len(path) < 3:
                continue
            chain_steps = []
            valid_peel = True
            for idx in range(len(path) - 2):
                a, b = path[idx], path[idx + 1]
                outs_a = out_edges_by_sender.get(a, [])
                if len(outs_a) < 2:
                    valid_peel = False
                    break
                # Group by asset of the forward edge a -> b
                fwd = [e for e in outs_a if e["to_address"] == b]
                if not fwd:
                    valid_peel = False
                    break
                fwd_e = max(fwd, key=lambda x: x["amount"])
                same_asset = [e for e in outs_a if e["asset"] == fwd_e["asset"]]
                total_out = sum(e["amount"] for e in same_asset)
                if total_out <= 0 or len(same_asset) < 2:
                    valid_peel = False
                    break
                ratio = fwd_e["amount"] / total_out
                if not (0.50 <= ratio <= 0.98):
                    valid_peel = False
                    break
                peeled = total_out - fwd_e["amount"]
                chain_steps.append(
                    {
                        "from": a,
                        "to": b,
                        "forward_ratio": round(ratio, 3),
                        "forwarded": round(fwd_e["amount"], 6),
                        "peeled": round(peeled, 6),
                        "asset": fwd_e["asset_symbol"],
                        "tx_id": fwd_e["tx_id"],
                    }
                )
            if valid_peel and len(chain_steps) >= 2:
                peel_chains.append({"path": path, "steps": chain_steps})

        if peel_chains:
            best = max(peel_chains, key=lambda x: len(x["steps"]))
            findings.append(
                {
                    "pattern": "peel_chain",
                    "severity": "high",
                    "confidence": 0.82,
                    "title": f"Peeling chain detected ({len(best['steps'])} consecutive peel hops)",
                    "summary": (
                        f"Sequential outbound hops each forward 50–98% of funds to the next address "
                        f"while peeling smaller amounts to side addresses across {len(best['steps'])} hops."
                    ),
                    "evidence": {
                        "chain_count": len(peel_chains),
                        "path": best["path"],
                        "steps": best["steps"][:5],
                    },
                }
            )

        # 3. Rug-pull / serial deployer behaviour
        txs = schema.transactions
        pe = schema.pool_events
        sig = schema.signals
        with self._repo.transaction() as conn:
            deployed = conn.execute(
                select(txs.c.created_contract, txs.c.tx_id, txs.c.block_time)
                .where(
                    txs.c.chain == ref.chain,
                    txs.c.from_address == root,
                    txs.c.created_contract.is_not(None),
                    txs.c.created_contract != "",
                )
                .order_by(desc(txs.c.block_time))
                .limit(50)
            ).all()
            if deployed:
                contracts = [_norm(ref.chain, str(r.created_contract)) for r in deployed]
                pools = conn.execute(
                    select(pe.c.pool, pe.c.token0, pe.c.token1, pe.c.block_time)
                    .where(
                        pe.c.chain == ref.chain,
                        or_(pe.c.token0.in_(contracts), pe.c.token1.in_(contracts)),
                    )
                    .limit(25)
                ).all()
                contract_signals = conn.execute(
                    select(sig.c.title, sig.c.severity, sig.c.detector_id)
                    .where(
                        sig.c.chain == ref.chain,
                        sig.c.subject_ref.in_(contracts + [root]),
                        sig.c.severity.in_(["high", "critical"]),
                    )
                    .limit(15)
                ).all()
                if len(contracts) >= 3 or pools or contract_signals:
                    reasons = []
                    sev = "medium"
                    conf = 0.65
                    if len(contracts) >= 3:
                        reasons.append(f"serial deployer ({len(contracts)} contracts deployed)")
                        sev = "high"
                        conf = 0.78
                    if pools:
                        reasons.append(f"{len(pools)} deployed token(s) launched into DEX liquidity pools")
                        conf = max(conf, 0.80)
                    if contract_signals:
                        reasons.append(f"{len(contract_signals)} high-severity alert(s) on deployer/contracts")
                        sev = "high"
                        conf = max(conf, 0.85)
                    findings.append(
                        {
                            "pattern": "rug_pull_deployer",
                            "severity": sev,
                            "confidence": conf,
                            "title": f"Suspicious deployer activity ({len(contracts)} contract(s))",
                            "summary": "Deployer exhibits elevated rug/token-churn indicators: " + "; ".join(reasons) + ".",
                            "evidence": {
                                "contracts_deployed": len(contracts),
                                "sample_contracts": contracts[:10],
                                "pools_created": [str(p.pool) for p in pools[:5]],
                                "high_severity_signals": [str(s.title) for s in contract_signals[:5]],
                            },
                        }
                    )

        # 4. Wash trading / circular value loops (A -> B -> A or A -> B -> C -> A on same asset)
        out_by_asset: dict[str, list[_FlowEdge]] = defaultdict(list)
        in_by_asset: dict[str, list[_FlowEdge]] = defaultdict(list)
        for e in direct_edges:
            if e.from_address == root and e.to_address != root:
                out_by_asset[e.asset].append(e)
            elif e.to_address == root and e.from_address != root:
                in_by_asset[e.asset].append(e)

        wash_loops: list[dict[str, Any]] = []
        for asset, outs in out_by_asset.items():
            ins = in_by_asset.get(asset, [])
            if not ins:
                continue
            in_by_peer: dict[str, list[_FlowEdge]] = defaultdict(list)
            for ie in ins:
                in_by_peer[ie.from_address].append(ie)
            for oe in outs:
                peer = oe.to_address
                # Skip known DEX routers (normal swaps aren't wash loops)
                if peer in KNOWN_ENTITIES and KNOWN_ENTITIES[peer][0] in ("dex", "exchange"):
                    continue
                for ie in in_by_peer.get(peer, []):
                    if oe.timestamp and ie.timestamp:
                        dt_s = abs((ie.timestamp - oe.timestamp).total_seconds())
                        if dt_s > 86400:
                            continue
                    ratio = min(oe.amount, ie.amount) / max(oe.amount, ie.amount) if max(oe.amount, ie.amount) > 0 else 0
                    if ratio >= 0.70:
                        wash_loops.append(
                            {
                                "counterparty": peer,
                                "asset": oe.asset_symbol,
                                "out_amount": round(oe.amount, 6),
                                "in_amount": round(ie.amount, 6),
                                "out_tx": oe.tx_id,
                                "in_tx": ie.tx_id,
                            }
                        )
                        if len(wash_loops) >= 10:
                            break
                if len(wash_loops) >= 10:
                    break

        if wash_loops:
            findings.append(
                {
                    "pattern": "wash_trading",
                    "severity": "high" if len(wash_loops) >= 3 else "medium",
                    "confidence": 0.84 if len(wash_loops) >= 3 else 0.70,
                    "title": f"Circular transfer / wash-trading pattern ({len(wash_loops)} loop(s))",
                    "summary": (
                        f"Detected {len(wash_loops)} round-trip transfer loop(s) (A -> B -> A) "
                        f"of >=70% matched value within 24 hours on the same asset."
                    ),
                    "evidence": {"loop_count": len(wash_loops), "loops": wash_loops[:6]},
                }
            )

        # 5. Sudden drain (empties >= 85% of observed inflow in a rapid burst to 1-2 destinations)
        for asset, ins in in_by_asset.items():
            outs = out_by_asset.get(asset, [])
            if not outs:
                continue
            total_in = sum(e.amount for e in ins)
            total_out = sum(e.amount for e in outs)
            if total_in <= 0 or total_out / total_in < 0.85:
                continue
            # Check if >= 85% of outbound happened in <= 3 txs within 1 hour to <= 2 unique non-DEX destinations
            outs_sorted = sorted(outs, key=lambda x: x.amount, reverse=True)
            top3 = outs_sorted[:3]
            top3_sum = sum(e.amount for e in top3)
            dests = {e.to_address for e in top3}
            if top3_sum / total_in < 0.85 or len(dests) > 2:
                continue
            times = [e.timestamp for e in top3 if e.timestamp is not None]
            span_s = (max(times) - min(times)).total_seconds() if len(times) >= 2 else 0.0
            if span_s <= 3600:
                findings.append(
                    {
                        "pattern": "sudden_drain",
                        "severity": "high",
                        "confidence": 0.76,
                        "title": f"Sudden wallet drain ({top3[0].asset_symbol})",
                        "summary": (
                            f"{(top3_sum / total_in) * 100:.1f}% of observed {top3[0].asset_symbol} inflow "
                            f"({_format_amount(top3_sum, top3[0].asset_symbol)}) exited in {len(top3)} transaction(s) "
                            f"to {len(dests)} destination(s)."
                        ),
                        "evidence": {
                            "asset": top3[0].asset_symbol,
                            "total_in": round(total_in, 6),
                            "drained_amount": round(top3_sum, 6),
                            "drain_ratio": round(top3_sum / total_in, 4),
                            "destinations": sorted(dests),
                            "tx_ids": [e.tx_id for e in top3],
                        },
                    }
                )
                break  # report primary drain

        # 6. Rapid fan-out / smurfing (>= 5 distinct recipients within 30 minutes)
        dated_outs = sorted(
            [e for e in direct_edges if e.from_address == root and e.timestamp is not None],
            key=lambda x: x.timestamp,  # type: ignore[arg-type]
        )
        best_window: list[_FlowEdge] = []
        left = 0
        for right, e in enumerate(dated_outs):
            while (
                dated_outs[left].timestamp is not None
                and e.timestamp is not None
                and (e.timestamp - dated_outs[left].timestamp).total_seconds() > 1800
            ):
                left += 1
            window = dated_outs[left : right + 1]
            uniq = {w.to_address for w in window if w.to_address != root}
            if len(uniq) >= 5 and len(uniq) > len({w.to_address for w in best_window}):
                best_window = list(window)
        if best_window:
            uniq_dests = sorted({w.to_address for w in best_window if w.to_address != root})
            findings.append(
                {
                    "pattern": "rapid_fan_out",
                    "severity": "medium",
                    "confidence": 0.72,
                    "title": f"Rapid fan-out dispersal ({len(uniq_dests)} recipients in <=30 min)",
                    "summary": (
                        f"Wallet dispersed funds to {len(uniq_dests)} distinct addresses within 30 minutes "
                        f"({len(best_window)} transfers) — consistent with layering, smurfing, or sybil funding."
                    ),
                    "evidence": {
                        "recipient_count": len(uniq_dests),
                        "transfer_count": len(best_window),
                        "window_start": _iso(best_window[0].timestamp),
                        "window_end": _iso(best_window[-1].timestamp),
                        "sample_recipients": uniq_dests[:10],
                        "tx_ids": [w.tx_id for w in best_window[:10]],
                    },
                }
            )

        sev_rank = {"critical": 4, "high": 3, "medium": 2, "low": 1}
        findings.sort(key=lambda f: (-sev_rank.get(f["severity"], 0), -f["confidence"]))
        return findings

    # ------------------------------------------------------------------ unified case file

    def build_case_file(
        self,
        chain: str,
        address: str,
        *,
        max_hops: int = 3,
        direction: str = "both",
    ) -> dict[str, Any]:
        """Assemble the complete Detective Case File dossier for a wallet."""
        ref = canonical_address(chain, address)
        root = _norm(ref.chain, ref.address)

        trace = self.trace_money_flow(ref.chain, root, direction=direction, max_hops=max_hops)
        cluster = self.analyze_counterparties_and_cluster(ref.chain, root, limit=25)
        patterns = self.detect_suspicious_patterns(ref.chain, root, trace_data=trace)
        subject_meta = self.resolve_entities_batch(ref.chain, {root}).get(
            root, {"address": root, "entity_name": None, "roles": [], "labels": [], "taxonomy": []}
        )

        # Augment inferred roles from suspicious patterns
        roles = set(subject_meta.get("roles", []))
        pattern_names = {p["pattern"] for p in patterns}
        if "sudden_drain" in pattern_names and "scammer" not in roles and "mixer" not in roles:
            roles.add("victim_suspect")
        if "rug_pull_deployer" in pattern_names or "mixer_interaction" in pattern_names:
            roles.add("scammer_suspect")

        # Subject DB stats & open signals
        txs = schema.transactions
        trf = schema.transfers
        sig = schema.signals
        wlt = schema.wallets
        with self._repo.transaction() as conn:
            tx_stat = conn.execute(
                select(
                    func.count(txs.c.id),
                    func.min(txs.c.block_time),
                    func.max(txs.c.block_time),
                ).where(
                    txs.c.chain == ref.chain,
                    or_(txs.c.from_address == root, txs.c.to_address == root),
                )
            ).one()
            tr_stat = conn.execute(
                select(
                    func.count(trf.c.id),
                    func.min(trf.c.block_time),
                    func.max(trf.c.block_time),
                ).where(
                    trf.c.chain == ref.chain,
                    or_(trf.c.from_address == root, trf.c.to_address == root),
                )
            ).one()
            deployed_cnt = int(
                conn.execute(
                    select(func.count(txs.c.id)).where(
                        txs.c.chain == ref.chain,
                        txs.c.from_address == root,
                        txs.c.created_contract.is_not(None),
                        txs.c.created_contract != "",
                    )
                ).scalar_one()
                or 0
            )
            wallet_row = conn.execute(
                select(wlt.c.first_observed_at, wlt.c.last_observed_at)
                .where(wlt.c.chain == ref.chain, wlt.c.address == root)
                .limit(1)
            ).first()
            sig_rows = conn.execute(
                select(sig.c.id, sig.c.title, sig.c.severity, sig.c.score, sig.c.status, sig.c.detector_id, sig.c.observed_at)
                .where(sig.c.chain == ref.chain, sig.c.subject_ref == root)
                .order_by(desc(sig.c.score))
                .limit(15)
            ).all()

        signals_out = [
            {
                "id": int(s.id),
                "title": str(s.title),
                "severity": str(s.severity),
                "score": float(s.score or 0.0),
                "status": str(s.status),
                "detector_id": str(s.detector_id),
                "observed_at": _iso(s.observed_at),
            }
            for s in sig_rows
        ]

        # Transparent, deterministic risk score (0..100)
        risk_score = 0
        drivers: list[str] = []
        weights = {
            "mixer_interaction": 45,
            "peel_chain": 35,
            "rug_pull_deployer": 35,
            "wash_trading": 25,
            "sudden_drain": 25,
            "rapid_fan_out": 20,
        }
        for p in patterns:
            pts = int(round(weights.get(p["pattern"], 15) * p["confidence"]))
            risk_score += pts
            drivers.append(f"{p['title']} (+{pts})")
        if "scammer" in roles:
            risk_score += 40
            drivers.append("Known scammer/drainer label (+40)")
        high_sigs = [s for s in signals_out if s["severity"] in ("high", "critical") and s["status"] == "open"]
        if high_sigs:
            pts = min(25, 10 * len(high_sigs))
            risk_score += pts
            drivers.append(f"{len(high_sigs)} open high-severity discovery signal(s) (+{pts})")
        risk_score = min(100, risk_score)
        if risk_score >= 75:
            risk_level = "critical"
            verdict = "High-priority forensic subject: multiple strong illicit or anomalous indicators."
        elif risk_score >= 45:
            risk_level = "high"
            verdict = "Suspicious activity detected in stored on-chain observations; warrants active investigation."
        elif risk_score >= 20:
            risk_level = "medium"
            verdict = "Notable behavioural indicators observed; review counterparties and flows."
        else:
            risk_level = "low"
            verdict = (
                "No suspicious forensic patterns observed in BIP's stored dataset for this wallet."
                if (int(tx_stat[0] or 0) + int(tr_stat[0] or 0)) > 0
                else "No stored transactions or transfers yet — retrieve this wallet first for a full investigation."
            )

        times = [t for t in (_parse_dt(tx_stat[1]), _parse_dt(tx_stat[2]), _parse_dt(tr_stat[1]), _parse_dt(tr_stat[2])) if t]
        first_seen = _iso(min(times)) if times else (_iso(wallet_row.first_observed_at) if wallet_row else None)
        last_seen = _iso(max(times)) if times else (_iso(wallet_row.last_observed_at) if wallet_row else None)

        return {
            "generated_at": _iso(utcnow()),
            "subject": {
                "chain": ref.chain,
                "address": root,
                "entity_name": subject_meta.get("entity_name"),
                "roles": sorted(roles),
                "labels": subject_meta.get("labels", []),
                "taxonomy": subject_meta.get("taxonomy", []),
                "transaction_count": int(tx_stat[0] or 0),
                "transfer_count": int(tr_stat[0] or 0),
                "contracts_deployed": deployed_cnt,
                "first_seen": first_seen,
                "last_seen": last_seen,
                "stored_in_wallets": wallet_row is not None,
            },
            "risk_assessment": {
                "risk_score": risk_score,
                "risk_level": risk_level,
                "verdict": verdict,
                "drivers": drivers,
            },
            "suspicious_patterns": patterns,
            "funding_and_cashout": {
                "funding_sources": trace["funding_paths"][:15],
                "cashout_destinations": trace["cashout_paths"][:15],
                "known_cashout_hits": sum(1 for c in trace["cashout_paths"] if c.get("is_cashout_endpoint")),
            },
            "money_flow": trace,
            "counterparties": cluster["counterparties"],
            "counterparty_count": cluster["counterparty_count"],
            "linked_wallets": cluster["linked_wallets"],
            "linked_wallet_count": cluster["linked_wallet_count"],
            "signals": signals_out,
            "coverage_note": (
                f"Analysis reflects BIP's locally stored {ref.chain} observations "
                f"({int(tx_stat[0] or 0)} transactions, {int(tr_stat[0] or 0)} transfers). "
                "Use wallet ingestion to pull deeper history if this address was only seen in block scans."
            ),
        }

    # ------------------------------------------------------------------ suspect radar

    def scan_suspects(self, chain: str | None = None, *, limit: int = 15) -> list[dict[str, Any]]:
        """Surface top wallets worth detective attention from open signals & active transfers."""
        sig = schema.signals
        trf = schema.transfers
        candidates: list[tuple[str, str]] = []
        seen: set[tuple[str, str]] = set()

        with self._repo.transaction() as conn:
            # 1. Open high-score signals
            q = (
                select(sig.c.chain, sig.c.subject_ref)
                .where(sig.c.status == "open", sig.c.subject_kind == "wallet")
                .order_by(desc(sig.c.score))
                .limit(35)
            )
            if chain:
                q = q.where(sig.c.chain == chain)
            for r in conn.execute(q).all():
                key = (str(r.chain), _norm(str(r.chain), str(r.subject_ref)))
                if key not in seen and key[1] and key[1] != ZERO_ADDRESS:
                    seen.add(key)
                    candidates.append(key)

            # 2. Top active transfer senders if we have room
            if len(candidates) < 25:
                tq = (
                    select(trf.c.chain, trf.c.from_address, func.count(trf.c.id).label("cnt"))
                    .where(trf.c.from_address.is_not(None), trf.c.from_address != "")
                    .group_by(trf.c.chain, trf.c.from_address)
                    .order_by(desc("cnt"))
                    .limit(25)
                )
                if chain:
                    tq = tq.where(trf.c.chain == chain)
                for r in conn.execute(tq).all():
                    key = (str(r.chain), _norm(str(r.chain), str(r.from_address)))
                    if key not in seen and key[1] and key[1] != ZERO_ADDRESS:
                        seen.add(key)
                        candidates.append(key)

        results: list[dict[str, Any]] = []
        for ch, addr in candidates[:25]:
            try:
                cf = self.build_case_file(ch, addr, max_hops=2)
            except Exception:
                continue
            if cf["risk_assessment"]["risk_score"] > 0 or cf["suspicious_patterns"]:
                results.append(
                    {
                        "chain": ch,
                        "address": addr,
                        "entity_name": cf["subject"]["entity_name"],
                        "roles": cf["subject"]["roles"],
                        "risk_score": cf["risk_assessment"]["risk_score"],
                        "risk_level": cf["risk_assessment"]["risk_level"],
                        "verdict": cf["risk_assessment"]["verdict"],
                        "pattern_count": len(cf["suspicious_patterns"]),
                        "patterns": [p["pattern"] for p in cf["suspicious_patterns"]],
                        "linked_wallet_count": cf["linked_wallet_count"],
                    }
                )
        results.sort(key=lambda x: (-x["risk_score"], -x["pattern_count"]))
        return results[:limit]

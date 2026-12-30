"""Bounded, read-only connection graph across stored BIP relationships (visual Connections Graph).

Combines, without writing anything:
* ``transfers``: aggregated native transfers (``transfer``) and token transfers
  (``token_interaction``),
  plus token nodes linked to the wallets that moved them;
* ``entity_relationships`` (active rows only): ``funded_by`` -> ``funding_source`` (drawn funder ->
  funded),
  ``deployed_by`` -> ``entity_member`` (deployer -> contract), ``transferred_to`` /
  ``interacted_with`` -> ``transfer``;
* persisted source-wallet traces (``external_intel_snapshots``): cluster membership -> ``cluster``
  edges
  (shared funding source / sibling cluster, a hypothesis, never proof of ownership);
* co-activity: pairs of senders that paid the same recipient inside the stored window ->
  ``co_spent``.

Nodes carry labels (``wallet_labels``), watchlist status, entity kind, role (source-tracer
snapshot),
stored transfer counts and native volume. Every result is bounded (nodes, edges, source rows).
"""

from __future__ import annotations

import json
import math
import time
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import text

from bip.contracts.blockchain import KNOWN_CHAINS, is_evm_chain
from bip.db.repository import Repository
from bip.intel.common import J

CONNECTIONS_VERSION = "1.0.0"
CHAINS = tuple(KNOWN_CHAINS)
EDGE_TYPES = ("transfer", "funding", "cluster", "entity", "token", "co_spent")
DEFAULT_MAX_NODES = 120
HARD_MAX_NODES = 120
DEFAULT_MAX_EDGES = 250
HARD_MAX_EDGES = 250
MAX_SOURCE_ROWS = 60_000

STATEMENT = (
    "Connections are observed or inferred links stored by BIP (transfers, funding traces, "
    "deployments, "
    "cluster membership, token activity, co-activity). A link is not proof of common ownership or "
    "control."
)


def _nid(chain: str, ref: str) -> str:
    return f"{chain}:{ref}"


def _norm(chain: str, ref: str) -> str:
    return ref.lower() if is_evm_chain(chain) else ref


def short_label(ref: str) -> str:
    return ref if len(ref) <= 14 else f"{ref[:6]}…{ref[-4:]}"


@dataclass
class _Edge:
    chain: str
    source: str
    target: str
    kind: str
    etype: str
    weight: float = 0.0
    tx_count: int = 0
    total_value: float = 0.0
    evidence_count: int = 0
    confidence: float | None = None
    basis: str | None = None
    assets: set[str] = field(default_factory=set[str])
    notes: list[str] = field(default_factory=list[str])
    directed: bool = True

    @property
    def id(self) -> str:
        return f"{self.chain}:{self.kind}:{self.source}>{self.target}"


class _Graph:
    def __init__(self) -> None:
        self.edges: dict[tuple[str, str, str, str], _Edge] = {}
        self.entity_kind: dict[tuple[str, str], str] = {}

    def add(self, e: _Edge) -> None:
        if not e.source or not e.target or e.source == e.target:
            return
        if not e.directed and e.target < e.source:
            e.source, e.target = e.target, e.source
        key = (e.chain, e.kind, e.source, e.target)
        cur = self.edges.get(key)
        if cur is None:
            self.edges[key] = e
            return
        cur.weight = max(cur.weight, e.weight)
        cur.tx_count += e.tx_count
        cur.total_value += e.total_value
        cur.evidence_count += e.evidence_count
        if e.confidence is not None:
            cur.confidence = max(cur.confidence or 0.0, e.confidence)
        cur.assets |= e.assets
        for n in e.notes:
            if n not in cur.notes and len(cur.notes) < 3:
                cur.notes.append(n)


def _amount(raw: Any, decimals: Any) -> float:
    try:
        v = int(str(raw))
    except (TypeError, ValueError):
        return 0.0
    d = int(decimals) if decimals is not None else 0
    try:
        return v / (10**d)
    except OverflowError:
        return 0.0


def _load(
    repo: Repository, chains: tuple[str, ...], types: set[str]
) -> tuple[_Graph, dict[str, int]]:
    g = _Graph()
    stats: dict[str, int] = {}
    chain_filter = chains[0] if len(chains) == 1 else "all"
    with repo.transaction() as conn:
        for chain, ref, kind in conn.execute(
            text("SELECT chain, ref, kind FROM entities WHERE (:chain = 'all' OR chain = :chain)"),
            {"chain": chain_filter},
        ):
            g.entity_kind[(chain, _norm(chain, ref))] = kind

        if types & {"transfer", "token", "co_spent"}:
            rows = conn.execute(
                text(
                    "SELECT chain, standard, token, from_address, to_address, amount_raw, decimals "
                    "FROM transfers WHERE (:chain = 'all' OR chain = :chain) AND from_address IS "
                    "NOT NULL "
                    "AND to_address IS NOT NULL LIMIT :lim"
                ),
                {"chain": chain_filter, "lim": MAX_SOURCE_ROWS},
            ).all()
            stats["transfer_rows_read"] = len(rows)
            by_recipient: dict[tuple[str, str], set[str]] = defaultdict(set)
            for chain, standard, token, src, dst, raw, dec in rows:
                src, dst = _norm(chain, src), _norm(chain, dst)
                if src != dst:
                    by_recipient[(chain, dst)].add(src)
                if standard == "native":
                    if "transfer" in types:
                        e = _Edge(
                            chain,
                            src,
                            dst,
                            "transfer",
                            "transfer",
                            tx_count=1,
                            evidence_count=1,
                            weight=1,
                        )
                        e.total_value = _amount(
                            raw, dec if dec is not None else (18 if is_evm_chain(chain) else 9)
                        )
                        g.add(e)
                    continue
                if "token" not in types:
                    continue
                e = _Edge(
                    chain,
                    src,
                    dst,
                    "token_interaction",
                    "token",
                    tx_count=1,
                    evidence_count=1,
                    weight=1,
                )
                if token:
                    e.assets.add(_norm(chain, token))
                g.add(e)
                if token:
                    tok = _norm(chain, token)
                    g.entity_kind[(chain, tok)] = "token"
                    for party in (src, dst):
                        t = _Edge(
                            chain,
                            party,
                            tok,
                            "token_interaction",
                            "token",
                            tx_count=1,
                            evidence_count=1,
                            weight=1,
                        )
                        t.assets.add(tok)
                        g.add(t)
            if "co_spent" in types:
                for (chain, _recipient), senders in by_recipient.items():
                    # very popular recipients (exchanges, routers) link everyone; skip them
                    if len(senders) < 2 or len(senders) > 12:
                        continue
                    ordered = sorted(senders)
                    for i, a in enumerate(ordered):
                        for b in ordered[i + 1 :]:
                            g.add(
                                _Edge(
                                    chain,
                                    a,
                                    b,
                                    "co_spent",
                                    "co_spent",
                                    weight=1,
                                    evidence_count=1,
                                    directed=False,
                                    basis="hypothesis",
                                    confidence=0.3,
                                )
                            )

        if types & {"funding", "entity", "transfer", "token"}:
            rows = conn.execute(
                text(
                    "SELECT r.chain, r.kind, r.source_kind, r.source_ref, r.target_kind, "
                    "r.target_ref, "
                    "r.basis, r.confidence, r.weight, r.note, "
                    "(SELECT COUNT(*) FROM relationship_evidence ev WHERE ev.relationship_id = "
                    "r.id) "
                    "FROM entity_relationships r WHERE (:chain = 'all' OR r.chain = :chain) AND "
                    "r.status = 'active' "
                    "LIMIT :lim"
                ),
                {"chain": chain_filter, "lim": MAX_SOURCE_ROWS},
            ).all()
            stats["relationship_rows_read"] = len(rows)
            for chain, kind, sk, sref, tk, tref, basis, conf, weight, note, ev_count in rows:
                sref, tref = _norm(chain, sref), _norm(chain, tref)
                g.entity_kind.setdefault((chain, sref), sk)
                g.entity_kind.setdefault((chain, tref), tk)
                w = float(weight or 1)
                c = float(conf) if conf is not None else None
                e: _Edge | None = None
                if kind == "funded_by" and "funding" in types:
                    # stored as "source is funded by target": draw funder -> funded
                    e = _Edge(chain, tref, sref, "funding_source", "funding")
                elif kind == "deployed_by" and "entity" in types:
                    # stored as "contract deployed by wallet": draw deployer -> contract
                    e = _Edge(chain, tref, sref, "entity_member", "entity")
                elif kind in ("transferred_to", "interacted_with"):
                    program = tk in ("program", "token")
                    if program and "token" in types:
                        e = _Edge(chain, sref, tref, "token_interaction", "token")
                    elif not program and "transfer" in types:
                        e = _Edge(chain, sref, tref, "transfer", "transfer")
                if e is None:
                    continue
                e.weight = w
                e.tx_count = int(weight or 0)
                e.evidence_count = int(ev_count or 0)
                e.confidence = c
                e.basis = basis
                if note:
                    e.notes.append(str(note)[:200])
                g.add(e)

        if "cluster" in types:
            rows = conn.execute(
                text(
                    "SELECT chain, subject, payload_json FROM external_intel_snapshots "
                    "WHERE provider = 'bip_source_tracer' AND kind = 'source_wallet_trace' "
                    "AND (:chain = 'all' OR chain = :chain)"
                ),
                {"chain": chain_filter},
            ).all()
            stats["trace_rows_read"] = len(rows)
            for chain, subject, payload in rows:
                try:
                    data = json.loads(payload or "{}")
                except json.JSONDecodeError:
                    continue
                members = [_norm(chain, str(m)) for m in data.get("cluster_members") or [] if m]
                members = list(dict.fromkeys(members))
                if len(members) < 2:
                    continue
                hub: str | None = None
                for s in data.get("source_wallets") or []:
                    cand = s.get("address") if isinstance(s, dict) else s
                    if cand and _norm(chain, str(cand)) in members:
                        hub = _norm(chain, str(cand))
                        break
                hub = hub or _norm(chain, str(subject))
                cid = str(data.get("cluster_id") or "")
                for m in members:
                    if m == hub:
                        continue
                    e = _Edge(
                        chain,
                        hub,
                        m,
                        "cluster",
                        "cluster",
                        weight=float(len(members)),
                        evidence_count=1,
                        basis="hypothesis",
                        confidence=0.5,
                        directed=False,
                    )
                    if cid:
                        e.notes.append(f"cluster {cid}")
                    g.add(e)
    return g, stats


def _node_meta(repo: Repository, chains: tuple[str, ...]) -> dict[str, Any]:
    labels: dict[tuple[str, str], set[str]] = defaultdict(set)
    contracts: set[tuple[str, str]] = set()
    watched: set[tuple[str, str]] = set()
    roles: dict[tuple[str, str], str] = {}
    counts: dict[tuple[str, str], int] = defaultdict(int)
    volume: dict[tuple[str, str], float] = defaultdict(float)
    chain_filter = chains[0] if len(chains) == 1 else "all"
    with repo.transaction() as conn:
        for chain, addr, label, dim in conn.execute(
            text(
                "SELECT chain, address, label, dimension FROM wallet_labels "
                "WHERE value = 1 AND (:chain = 'all' OR chain = :chain)"
            ),
            {"chain": chain_filter},
        ):
            key = (chain, _norm(chain, addr))
            if dim == "account_type":
                if label in ("smart_contract", "solana_program"):
                    contracts.add(key)
                continue
            labels[key].add(label)
        for chain, addr in conn.execute(
            text(
                "SELECT chain, address FROM watchlist_entries WHERE (:chain = 'all' OR chain = "
                ":chain)"
            ),
            {"chain": chain_filter},
        ):
            watched.add((chain, _norm(chain, addr)))
        for chain, subject, features in conn.execute(
            text(
                "SELECT chain, subject, features_json FROM external_intel_snapshots "
                "WHERE provider = 'bip_source_tracer' AND kind = 'source_wallet_trace' "
                "AND (:chain = 'all' OR chain = :chain)"
            ),
            {"chain": chain_filter},
        ):
            try:
                role = json.loads(features or "{}").get("role")
            except json.JSONDecodeError:
                role = None
            if role:
                roles[(chain, _norm(chain, subject))] = str(role)
        for chain, src, dst, standard, raw, dec in conn.execute(
            text(
                "SELECT chain, from_address, to_address, standard, amount_raw, decimals FROM "
                "transfers "
                "WHERE (:chain = 'all' OR chain = :chain) LIMIT :lim"
            ),
            {"chain": chain_filter, "lim": MAX_SOURCE_ROWS},
        ):
            for a in (src, dst):
                if a:
                    counts[(chain, _norm(chain, a))] += 1
            if standard == "native":
                val = _amount(raw, dec if dec is not None else (18 if is_evm_chain(chain) else 9))
                for a in (src, dst):
                    if a:
                        volume[(chain, _norm(chain, a))] += val
    return {
        "labels": labels,
        "contracts": contracts,
        "watched": watched,
        "roles": roles,
        "counts": counts,
        "volume": volume,
    }


def _kind(chain: str, ref: str, g: _Graph, meta: dict[str, Any]) -> str:
    key = (chain, ref)
    ek = g.entity_kind.get(key)
    labels: set[str] = meta["labels"].get(key, set())
    role: str = meta["roles"].get(key, "")
    if ek == "token":
        return "token"
    if "exchange" in role or any("exchange" in label for label in labels):
        return "exchange"
    if "bot" in role or any("bot" in label for label in labels):
        return "bot"
    if ek in ("contract", "program") or key in meta["contracts"]:
        return "contract"
    if ek == "pool":
        return "entity"
    return "wallet"


def _resolve_focus(
    repo: Repository,
    chains: tuple[str, ...],
    address: str | None,
    entity_id: int | None,
    q: str | None,
) -> tuple[tuple[str, str] | None, list[J]]:
    chain_filter = chains[0] if len(chains) == 1 else "all"
    with repo.transaction() as conn:
        if entity_id is not None:
            row = conn.execute(
                text(
                    "SELECT chain, ref FROM entities WHERE id = :id AND (:chain = 'all' OR chain = "
                    ":chain)"
                ),
                {"chain": chain_filter, "id": entity_id},
            ).first()
            return ((row[0], _norm(row[0], row[1])), []) if row else (None, [])
        if address:
            a = address.strip()
            for c in chains:
                n = _norm(c, a)
                hit = conn.execute(
                    text(
                        "SELECT 1 FROM entities WHERE chain = :c AND ref = :a UNION ALL "
                        "SELECT 1 FROM wallets WHERE chain = :c AND address = :a UNION ALL "
                        "SELECT 1 FROM transfers WHERE chain = :c AND (from_address = :a OR "
                        "to_address = :a) "
                        "UNION ALL SELECT 1 FROM entity_relationships WHERE chain = :c AND "
                        "(source_ref = :a OR target_ref = :a) LIMIT 1"
                    ),
                    {"c": c, "a": n},
                ).first()
                if hit:
                    return (c, n), []
            # unknown but well-formed address: still a valid (isolated) focus
            for c in chains:
                if (is_evm_chain(c) and a.lower().startswith("0x") and len(a) == 42) or (
                    c == "solana" and not a.startswith("0x") and 32 <= len(a) <= 44
                ):
                    return (c, _norm(c, a)), []
            return None, []
        if q:
            needle = q.strip()
            like = f"%{needle.lower()}%"
            matches: list[J] = []
            seen: set[tuple[str, str]] = set()
            for c in chains:
                cand = _norm(c, needle)
                for (ref,) in conn.execute(
                    text(
                        "SELECT ref FROM entities WHERE chain = :c AND ref = :a UNION "
                        "SELECT address FROM wallets WHERE chain = :c AND address = :a"
                    ),
                    {"c": c, "a": cand},
                ):
                    if (c, ref) not in seen:
                        seen.add((c, ref))
                        matches.append({"chain": c, "address": ref, "matched": "address"})
            for chain, addr, label in conn.execute(
                text(
                    "SELECT chain, address, label FROM wallet_labels WHERE value = 1 "
                    "AND (:chain = 'all' OR chain = :chain) AND LOWER(label) LIKE :like LIMIT 50"
                ),
                {"chain": chain_filter, "like": like},
            ):
                key = (chain, _norm(chain, addr))
                if key not in seen:
                    seen.add(key)
                    matches.append({"chain": chain, "address": key[1], "matched": f"label:{label}"})
            for chain, addr in conn.execute(
                text(
                    "SELECT chain, address FROM watchlist_entries "
                    "WHERE (:chain = 'all' OR chain = :chain) AND LOWER(COALESCE(note, '')) LIKE "
                    ":like LIMIT 50"
                ),
                {"chain": chain_filter, "like": like},
            ):
                key = (chain, _norm(chain, addr))
                if key not in seen:
                    seen.add(key)
                    matches.append({"chain": chain, "address": key[1], "matched": "watchlist note"})
            if matches:
                m = matches[0]
                return (m["chain"], m["address"]), matches
    return None, []


def _score(e: _Edge, watched: set[tuple[str, str]]) -> float:
    s = math.log1p(max(e.weight, float(e.tx_count), 1.0))
    s += {
        "funding_source": 1.2,
        "cluster": 1.0,
        "transfer": 0.6,
        "entity_member": 0.3,
        "token_interaction": 0.2,
        "co_spent": 0.0,
    }.get(e.kind, 0.0)
    if (e.chain, e.source) in watched or (e.chain, e.target) in watched:
        s += 2.0
    if e.basis == "hypothesis" and e.kind == "funding_source":
        s -= 0.3
    return s


def build_connections(
    repo: Repository,
    *,
    chain: str = "all",
    address: str | None = None,
    entity_id: int | None = None,
    q: str | None = None,
    depth: int = 1,
    edge_types: list[str] | None = None,
    min_weight: float = 0.0,
    max_nodes: int = DEFAULT_MAX_NODES,
    max_edges: int = DEFAULT_MAX_EDGES,
) -> J:
    started = time.monotonic()
    chains: tuple[str, ...] = CHAINS if chain == "all" else (chain,)
    types = set(edge_types or EDGE_TYPES)
    max_nodes = max(2, min(int(max_nodes), HARD_MAX_NODES))
    max_edges = max(1, min(int(max_edges), HARD_MAX_EDGES))
    depth = 2 if depth >= 2 else 1

    g, stats = _load(repo, chains, types)
    meta = _node_meta(repo, chains)
    watched: set[tuple[str, str]] = meta["watched"]

    def strong(e: _Edge) -> bool:
        return max(e.weight, float(e.tx_count), float(e.evidence_count)) >= min_weight

    edges = [e for e in g.edges.values() if strong(e)]
    adj: dict[tuple[str, str], list[_Edge]] = defaultdict(list)
    for e in edges:
        adj[(e.chain, e.source)].append(e)
        adj[(e.chain, e.target)].append(e)

    focus, matches = _resolve_focus(repo, chains, address, entity_id, q)
    requested_focus = bool(address or entity_id is not None or q)
    truncated_nodes = False
    selected: dict[tuple[str, str], int] = {}

    if focus is not None:
        selected[focus] = 0
        frontier = [focus]
        for d in range(1, depth + 1):
            cand: list[tuple[float, tuple[str, str]]] = []
            for node in frontier:
                for e in adj.get(node, []):
                    a, b = (e.chain, e.source), (e.chain, e.target)
                    other = b if a == node else a
                    if other not in selected:
                        cand.append((_score(e, watched), other))
            cand.sort(key=lambda x: -x[0])
            nxt: list[tuple[str, str]] = []
            for _s, other in cand:
                if other in selected:
                    continue
                if len(selected) >= max_nodes:
                    truncated_nodes = True
                    break
                selected[other] = d
                nxt.append(other)
            frontier = nxt
    elif not requested_focus:
        ranked = sorted(edges, key=lambda e: -_score(e, watched))
        seed_budget = max_nodes if depth == 1 else (max_nodes * 2) // 3
        # leave room for neighbours so small limits still yield connected watched wallets
        watched_cap = max(1, seed_budget // 2)
        for w in sorted(watched):
            if w[0] in chains and adj.get(w) and len(selected) < min(seed_budget, watched_cap):
                selected[w] = 0
        for e in ranked:
            if len(selected) >= seed_budget:
                break
            a, b = (e.chain, e.source), (e.chain, e.target)
            if a in selected or b in selected:
                for n in (a, b):
                    if n not in selected and len(selected) < seed_budget:
                        selected[n] = 0 if n in watched else 1
        if len(selected) < seed_budget:
            for e in ranked:
                for n in ((e.chain, e.source), (e.chain, e.target)):
                    if n not in selected and len(selected) < seed_budget:
                        selected[n] = 1
                if len(selected) >= seed_budget:
                    break
        if depth == 2:
            for n in list(selected):
                for e in sorted(adj.get(n, []), key=lambda x: -_score(x, watched)):
                    a, b = (e.chain, e.source), (e.chain, e.target)
                    other = b if a == n else a
                    if other not in selected:
                        if len(selected) >= max_nodes:
                            truncated_nodes = True
                            break
                        selected[other] = selected[n] + 1

    inner = [
        e for e in edges if (e.chain, e.source) in selected and (e.chain, e.target) in selected
    ]
    inner.sort(key=lambda e: -_score(e, watched))
    truncated_edges = len(inner) > max_edges
    inner = inner[:max_edges]

    degree: dict[tuple[str, str], int] = defaultdict(int)
    for e in inner:
        degree[(e.chain, e.source)] += 1
        degree[(e.chain, e.target)] += 1

    nodes: list[J] = []
    for (c, ref), d in selected.items():
        if degree[(c, ref)] == 0 and (c, ref) != focus:
            continue
        labels = sorted(meta["labels"].get((c, ref), set()))
        role = meta["roles"].get((c, ref))
        nodes.append(
            {
                "id": _nid(c, ref),
                "address": ref,
                "short_label": short_label(ref),
                "chain": c,
                "kind": _kind(c, ref, g, meta),
                "entity_kind": g.entity_kind.get((c, ref)),
                "labels": labels,
                "watched": (c, ref) in watched,
                "tx_count": int(meta["counts"].get((c, ref), 0)),
                "volume": round(float(meta["volume"].get((c, ref), 0.0)), 6),
                "risk_or_role": role or (labels[0] if labels else None),
                "degree": degree[(c, ref)],
                "depth": d,
                "focus": (c, ref) == focus,
            }
        )
    ids = {n["id"] for n in nodes}
    out_edges: list[J] = []
    for e in inner:
        s, t = _nid(e.chain, e.source), _nid(e.chain, e.target)
        if s not in ids or t not in ids:
            continue
        out_edges.append(
            {
                "id": e.id,
                "source": s,
                "target": t,
                "chain": e.chain,
                "kind": e.kind,
                "edge_type": e.etype,
                "directed": e.directed,
                "weight": round(float(e.weight), 4),
                "tx_count": int(e.tx_count),
                "total_value": round(float(e.total_value), 6),
                "evidence_count": int(e.evidence_count),
                "confidence": round(e.confidence, 3) if e.confidence is not None else None,
                "basis": e.basis,
                "assets": sorted(e.assets)[:5],
                "notes": e.notes,
            }
        )

    kind_counts: dict[str, int] = defaultdict(int)
    for n in nodes:
        kind_counts[n["kind"]] += 1
    edge_kind_counts: dict[str, int] = defaultdict(int)
    for e in out_edges:
        edge_kind_counts[e["kind"]] += 1

    mode = "focus" if focus is not None else ("unresolved" if requested_focus else "overview")
    return {
        "connections_version": CONNECTIONS_VERSION,
        "mode": mode,
        "focus": {"id": _nid(*focus), "chain": focus[0], "address": focus[1]} if focus else None,
        "focus_found": (focus is not None) if requested_focus else None,
        "matches": matches[:20],
        "chain": chain,
        "depth": depth,
        "edge_types": [t for t in EDGE_TYPES if t in types],
        "min_weight": min_weight,
        "limits": {"max_nodes": max_nodes, "max_edges": max_edges},
        "truncation": {"nodes_truncated": truncated_nodes, "edges_truncated": truncated_edges},
        "counts": {
            "nodes": len(nodes),
            "edges": len(out_edges),
            "candidate_edges": len(edges),
            "watched_nodes": sum(1 for n in nodes if n["watched"]),
            "by_node_kind": dict(kind_counts),
            "by_edge_kind": dict(edge_kind_counts),
        },
        "source_rows": stats,
        "nodes": nodes,
        "edges": out_edges,
        "statement": STATEMENT,
        "elapsed_ms": round((time.monotonic() - started) * 1000, 1),
    }

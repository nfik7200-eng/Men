"""Wallet clusters from stored transfers: evidence-backed links, merged under hub and size guards.

Version ``clusters-1.0.0`` (ADR-061, Proposed; design in
``docs/superpowers/specs/2026-12-01-clusters-and-movements-design.md``).

A cluster means "these addresses are probably controlled together". It is a statistical signal
(strong link present) or a hypothesis (medium links only), **never** a claim about who the
controller is. A missing link means BIP did not see one, not that the addresses are unrelated.

Rules (research basis: Victor 2020, "Address clustering heuristics for Ethereum"; Tutela):

* ``deposit_reuse`` (strong): D behaves like an exchange deposit address. Each inflow is forwarded
  (same asset, equal amount, or within a gas tolerance for the native coin) to one hub H within a
  short window, and H collects from at least two such addresses. Every sender into the same D is
  linked. D and H themselves are never cluster members.
* ``shared_funder`` (medium): the first native inflow of several wallets came from the same funder,
  which funds at most ``max_funded`` wallets and is not a hub. Each recipient links to the funder.
* ``common_sweep`` (medium): several wallets each sent at least ``sweep_share`` of an asset's
  outflow, in at least ``min_sweep_transfers`` transfers, to the same non-hub collector, which
  collects from 2..``max_funded`` such wallets.
* ``mutual_transfers`` (weak): at least 3 transfers each way between a pair. Shown, never merged.

Guards: contracts, labelled exchanges/bridges/protocols, base assets, the zero address and any
address with more than ``hub_degree`` distinct counterparties are excluded before linking. A merge
that would exceed ``max_cluster_size`` is refused and reported as a possible unlabelled service.
"""

from __future__ import annotations

import hashlib
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

VERSION = "clusters-1.0.0"
STATEMENT = (
    "Clusters group addresses that on-chain evidence suggests are controlled together. They are "
    "statistical signals or hypotheses, never a statement of who the controller is."
)
Strength = Literal["strong", "medium", "weak"]
Level = Literal["strong", "probable"]
_RANK: dict[str, int] = {"strong": 3, "medium": 2, "weak": 1}
_MAX_EVIDENCE = 20
ZERO_ADDRESSES = frozenset(
    {"0x0000000000000000000000000000000000000000", "11111111111111111111111111111111"}
)


@dataclass(frozen=True, slots=True)
class Xfer:
    """One stored transfer, reduced to what the rules need."""

    tx_id: str
    position: int | None  # block number (EVM) or slot (Solana)
    time: datetime | None
    asset: str | None  # token contract / mint; None for the native coin
    sender: str
    recipient: str
    amount: int | None
    decimals: int | None
    classification: str = "unclassified"


@dataclass(frozen=True, slots=True)
class Link:
    rule: str
    strength: Strength
    a: str
    b: str
    evidence: tuple[str, ...]
    detail: Mapping[str, Any] = field(default_factory=dict[str, Any])

    def as_json(self) -> dict[str, Any]:
        return {
            "rule": self.rule,
            "rule_version": VERSION,
            "strength": self.strength,
            "a": self.a,
            "b": self.b,
            "evidence": list(self.evidence),
            "detail": dict(self.detail),
        }


@dataclass(frozen=True, slots=True)
class Params:
    hub_degree: int = 50
    max_funded: int = 20
    max_cluster_size: int = 50
    sweep_share: float = 0.8
    min_sweep_transfers: int = 2  # one stored payment is trivially 100% of a sparse outflow
    forward_window: int = 3_200  # blocks (Ethereum, about 13 h); use slots for Solana
    native_tolerance: int = 10**16  # 0.01 ETH in wei; gas paid when forwarding the native coin


@dataclass(slots=True)
class Deposits:
    """Behavioural deposit addresses: deposit -> hub, with the forwarding evidence."""

    hub_of: dict[str, str] = field(default_factory=dict[str, str])
    evidence: dict[str, list[str]] = field(default_factory=dict[str, list[str]])

    @property
    def hubs(self) -> frozenset[str]:
        return frozenset(self.hub_of.values())


@dataclass(slots=True)
class Cluster:
    id: str
    members: list[str]
    links: list[Link]
    basis: str
    rules: dict[str, int]


@dataclass(slots=True)
class Result:
    clusters: list[Cluster]
    links: list[Link]
    deposits: Deposits
    excluded: frozenset[str]
    refused: list[dict[str, Any]]

    def cluster_of(self) -> dict[str, str]:
        return {m: c.id for c in self.clusters for m in c.members}


# ---------------------------------------------------------------------------- hubs


def degrees(xfers: Iterable[Xfer]) -> dict[str, int]:
    peers: dict[str, set[str]] = defaultdict(set)
    for x in xfers:
        if x.sender != x.recipient:
            peers[x.sender].add(x.recipient)
            peers[x.recipient].add(x.sender)
    return {a: len(p) for a, p in peers.items()}


def hubs(xfers: Sequence[Xfer], known_excluded: Iterable[str], params: Params) -> frozenset[str]:
    """Addresses that must never link or merge anyone: contracts, services, very busy addresses."""
    out = set(known_excluded) | ZERO_ADDRESSES
    out |= {a for a, d in degrees(xfers).items() if d > params.hub_degree}
    return frozenset(out)


# ---------------------------------------------------------------------------- deposits


def _forwarded(inflow: Xfer, out: Xfer, params: Params) -> bool:
    if out.asset != inflow.asset or inflow.amount is None or out.amount is None:
        return False
    if inflow.position is not None and out.position is not None:
        if not inflow.position <= out.position <= inflow.position + params.forward_window:
            return False
    elif inflow.time is not None and out.time is not None and out.time < inflow.time:
        return False
    if inflow.asset is None:
        return inflow.amount - params.native_tolerance <= out.amount <= inflow.amount
    return out.amount == inflow.amount


def find_deposits(xfers: Sequence[Xfer], excluded: frozenset[str], params: Params) -> Deposits:
    inflows: dict[str, list[Xfer]] = defaultdict(list)
    outflows: dict[str, list[Xfer]] = defaultdict(list)
    for x in xfers:
        if x.sender == x.recipient:
            continue
        inflows[x.recipient].append(x)
        outflows[x.sender].append(x)
    candidate: dict[str, str] = {}
    evidence: dict[str, list[str]] = {}
    for d, ins in inflows.items():
        outs = outflows.get(d)
        if d in excluded or not outs:
            continue
        targets = {o.recipient for o in outs}
        if len(targets) != 1:
            continue
        hub = next(iter(targets))
        if hub == d:
            continue
        known = [i for i in ins if i.amount is not None]
        if not known:
            continue
        used: set[int] = set()
        matched_amount = 0
        refs: list[str] = []
        for i in sorted(known, key=lambda x: (x.position or 0, x.tx_id)):
            for k, o in enumerate(outs):
                if k not in used and _forwarded(i, o, params):
                    used.add(k)
                    matched_amount += i.amount or 0
                    refs += [i.tx_id, o.tx_id]
                    break
        total = sum(i.amount or 0 for i in known)
        if total > 0 and matched_amount / total >= params.sweep_share:
            candidate[d] = hub
            evidence[d] = refs[:_MAX_EVIDENCE]
    per_hub: dict[str, int] = defaultdict(int)
    for hub in candidate.values():
        per_hub[hub] += 1
    keep = {d: h for d, h in candidate.items() if per_hub[h] >= 2}
    return Deposits(hub_of=keep, evidence={d: evidence[d] for d in keep})


# ---------------------------------------------------------------------------- links


def _star(
    centre: str,
    others: Sequence[tuple[str, list[str]]],
    rule: str,
    strength: Strength,
    detail: Mapping[str, Any],
) -> list[Link]:
    return [
        Link(rule, strength, min(centre, o), max(centre, o), tuple(ev[:_MAX_EVIDENCE]), detail)
        for o, ev in others
        if o != centre
    ]


def first_funders(xfers: Sequence[Xfer]) -> dict[str, tuple[str, str]]:
    """Recipient -> (funder, tx_id) from the earliest native inflow in the scanned rows."""
    out: dict[str, tuple[str, str]] = {}
    for x in sorted(
        (x for x in xfers if x.asset is None and x.sender != x.recipient),
        key=lambda x: (x.position if x.position is not None else 2**62, x.tx_id),
    ):
        out.setdefault(x.recipient, (x.sender, x.tx_id))
    return out


def link_rules(
    xfers: Sequence[Xfer],
    excluded: frozenset[str],
    params: Params,
    *,
    stored_funders: Mapping[str, tuple[str, str]] | None = None,
) -> tuple[list[Link], Deposits]:
    deposits = find_deposits(xfers, excluded, params)
    blocked = excluded | set(deposits.hub_of) | deposits.hubs
    links: list[Link] = []

    # deposit_reuse: senders into the same deposit address
    senders: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    for x in xfers:
        if x.recipient in deposits.hub_of and x.sender not in blocked:
            senders[x.recipient][x.sender].append(x.tx_id)
    for d in sorted(senders):
        group = sorted(senders[d].items())
        if len(group) < 2:
            continue
        anchor, anchor_ev = group[0]
        for other, ev in group[1:]:
            refs = anchor_ev[:3] + ev[:3] + deposits.evidence.get(d, [])[:4]
            links.append(
                Link(
                    "deposit_reuse",
                    "strong",
                    min(anchor, other),
                    max(anchor, other),
                    tuple(refs[:_MAX_EVIDENCE]),
                    {"deposit_address": d, "hub": deposits.hub_of[d]},
                )
            )

    # shared_funder
    funders = dict(stored_funders or {})
    for recipient, value in first_funders(xfers).items():
        funders.setdefault(recipient, value)
    by_funder: dict[str, list[tuple[str, list[str]]]] = defaultdict(list)
    for recipient, (funder, tx) in sorted(funders.items()):
        if recipient in blocked or funder in blocked or recipient == funder:
            continue
        by_funder[funder].append((recipient, [tx]))
    for funder in sorted(by_funder):
        group = by_funder[funder]
        if 2 <= len(group) <= params.max_funded:
            links += _star(funder, group, "shared_funder", "medium", {"funder": funder})

    # common_sweep
    out_total: dict[tuple[str, str | None], int] = defaultdict(int)
    out_to: dict[tuple[str, str | None, str], tuple[int, list[str]]] = {}
    for x in xfers:
        if x.amount is None or x.sender == x.recipient:
            continue
        out_total[(x.sender, x.asset)] += x.amount
        amt, ev = out_to.get((x.sender, x.asset, x.recipient), (0, []))
        out_to[(x.sender, x.asset, x.recipient)] = (amt + x.amount, [*ev, x.tx_id])
    swept: dict[str, list[tuple[str, list[str]]]] = defaultdict(list)
    for (wallet, asset, collector), (amt, ev) in sorted(out_to.items(), key=lambda kv: str(kv[0])):
        total = out_total[(wallet, asset)]
        if (
            wallet in blocked
            or collector in blocked
            or total <= 0
            or amt / total < params.sweep_share
            or len(ev) < params.min_sweep_transfers
            or funders.get(wallet, ("", ""))[0] == collector
        ):
            continue
        if not any(w == wallet for w, _ in swept[collector]):
            swept[collector].append((wallet, ev))
    for collector in sorted(swept):
        group = swept[collector]
        if 2 <= len(group) <= params.max_funded:
            links += _star(collector, group, "common_sweep", "medium", {"collector": collector})

    # mutual_transfers
    pair: dict[tuple[str, str], list[str]] = defaultdict(list)
    for x in xfers:
        if x.sender != x.recipient and x.sender not in blocked and x.recipient not in blocked:
            pair[(x.sender, x.recipient)].append(x.tx_id)
    for (a, b), ev in sorted(pair.items()):
        back = pair.get((b, a), [])
        if a < b and len(ev) >= 3 and len(back) >= 3:
            links.append(Link("mutual_transfers", "weak", a, b, tuple(ev[:5] + back[:5]), {}))
    return links, deposits


# ---------------------------------------------------------------------------- merging


def cluster_id(chain: str, members: Iterable[str]) -> str:
    digest = hashlib.sha256((VERSION + "|" + "|".join(sorted(members))).encode()).hexdigest()
    return f"c:{chain}:{digest[:12]}"


def merge(
    chain: str, links: Sequence[Link], level: Level, max_size: int
) -> tuple[list[Cluster], list[dict[str, Any]]]:
    minimum = 3 if level == "strong" else 2
    parent: dict[str, str] = {}
    size: dict[str, int] = {}

    def find(a: str) -> str:
        parent.setdefault(a, a)
        size.setdefault(a, 1)
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    used: list[Link] = []
    refused: list[dict[str, Any]] = []
    ordered = sorted(links, key=lambda k: (-_RANK[k.strength], k.rule, k.a, k.b))
    for link in ordered:
        if _RANK[link.strength] < minimum:
            continue
        ra, rb = find(link.a), find(link.b)
        if ra == rb:
            used.append(link)
            continue
        if size[ra] + size[rb] > max_size:
            refused.append(
                {
                    "link": link.as_json(),
                    "would_be_size": size[ra] + size[rb],
                    "note": "Merge refused: the group would exceed the size limit. One side may be "
                    "an unlabelled service (exchange, bridge, bot); review before trusting it.",
                }
            )
            continue
        if size[ra] < size[rb]:
            ra, rb = rb, ra
        parent[rb] = ra
        size[ra] += size[rb]
        used.append(link)
    groups: dict[str, list[str]] = defaultdict(list)
    for a in list(parent):
        groups[find(a)].append(a)
    clusters: list[Cluster] = []
    for members in groups.values():
        if len(members) < 2:
            continue
        member_set = set(members)
        own = [k for k in used if k.a in member_set]
        rules: dict[str, int] = defaultdict(int)
        for k in own:
            rules[k.rule] += 1
        basis = "statistical_signal" if any(k.strength == "strong" for k in own) else "hypothesis"
        clusters.append(
            Cluster(cluster_id(chain, members), sorted(members), own, basis, dict(rules))
        )
    clusters.sort(key=lambda c: (-len(c.members), c.id))
    return clusters, refused


def build(
    chain: str,
    xfers: Sequence[Xfer],
    known_excluded: Iterable[str],
    *,
    level: Level = "probable",
    params: Params | None = None,
    stored_funders: Mapping[str, tuple[str, str]] | None = None,
) -> Result:
    p = params or Params()
    excluded = hubs(xfers, known_excluded, p)
    links, deposits = link_rules(xfers, excluded, p, stored_funders=stored_funders)
    clusters, refused = merge(chain, links, level, p.max_cluster_size)
    return Result(clusters, links, deposits, excluded, refused)

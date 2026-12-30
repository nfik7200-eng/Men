"""Load stored data for wallet clustering and money movement, and shape API answers.

Reads only canonical (non-orphaned) rows, newest first, bounded by ``max_rows``. Never contacts a
provider, except :meth:`ClusterService.expand`, which runs the existing wallet ingestion (free
providers through the router, existing per-run caps) for a seed and a few of its counterparties.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import func, select

from bip.chains.ethereum.pools import BASE_ASSET_ADDRESSES
from bip.contracts.blockchain import is_evm_chain
from bip.db import schema
from bip.db.canonical import orphaned_tx_ids
from bip.db.repository import Repository
from bip.intel import clusters as cl
from bip.intel import movements as mv

DEFAULT_MAX_ROWS = 20_000
MAX_EXPAND = 10

CHAIN_BASE_ASSETS: dict[str, frozenset[str]] = {}
"""Verified base-asset (WETH/WBNB-like) addresses per extra EVM chain. Empty until an operator
verifies them; unverified addresses are never assumed."""
_NATIVE_DECIMALS = {"ethereum": 18, "solana": 9}
_SERVICE_CATEGORIES = ("exchange", "bridge", "protocol", "mixer", "service")
_SERVICE_WALLET_LABELS = ("exchange_hot_wallet", "exchange_deposit_wallet", "bridge_contract", "defi_protocol_contract", "mixer", "service")
_CONTRACT_LABELS = (
    "smart_contract",
    "token_contract",
    "defi_protocol_contract",
    "bridge_contract",
    "solana_program",
    "token_account",
)
LIMITATIONS = [
    "Built only from transfers BIP has stored: a missing link means not seen, not unrelated.",
    "A cluster is a statistical signal or hypothesis about common control, never an identity.",
    "No USD values: amounts are in native units, scaled only where decimals are known.",
    "Exchanges and bridges are recognised only by behaviour or by approved labels; an unlabelled "
    "service can still distort a cluster. Size and degree limits reduce, not remove, that risk.",
]


@dataclass(frozen=True, slots=True)
class Inputs:
    xfers: list[cl.Xfer]
    excluded: frozenset[str]
    funders: dict[str, tuple[str, str]]
    ingested: frozenset[str]
    account_types: dict[str, str]
    truncated: bool


class ClusterBusyError(RuntimeError):
    pass


class ClusterService:
    def __init__(self, repo: Repository, *, max_rows: int = DEFAULT_MAX_ROWS) -> None:
        self.repo = repo
        self.max_rows = max_rows
        self._expand_lock = threading.Lock()

    # ------------------------------------------------------------------ loading

    def load(self, chain: str) -> Inputs:
        tr, t = schema.transfers, schema.transactions
        with self.repo.transaction() as conn:
            rows = conn.execute(
                select(
                    tr.c.tx_id,
                    tr.c.block_number,
                    tr.c.slot,
                    tr.c.block_time,
                    tr.c.token,
                    tr.c.from_address,
                    tr.c.to_address,
                    tr.c.amount_raw,
                    tr.c.decimals,
                    tr.c.classification,
                )
                .where(
                    tr.c.chain == chain,
                    tr.c.from_address.is_not(None),
                    tr.c.to_address.is_not(None),
                    tr.c.tx_id.not_in(orphaned_tx_ids(chain)),
                )
                .order_by(tr.c.id.desc())
                .limit(self.max_rows + 1)
            ).all()
            created = {
                str(r[0])
                for r in conn.execute(
                    select(t.c.created_contract).where(
                        t.c.chain == chain, t.c.created_contract.is_not(None)
                    )
                )
            }
            wl = schema.wallet_labels
            labelled = conn.execute(
                select(wl.c.address, wl.c.label).where(
                    wl.c.chain == chain,
                    wl.c.dimension == "account_type",
                    wl.c.value == 1,
                )
            ).all()
            el = schema.entity_labels
            services = {
                str(r[0])
                for r in conn.execute(
                    select(el.c.ref).where(
                        el.c.chain == chain,
                        el.c.status == "approved",
                        el.c.category.in_(_SERVICE_CATEGORIES),
                    )
                )
            }
            services |= {
                str(r[0])
                for r in conn.execute(
                    select(wl.c.address).where(
                        wl.c.chain == chain,
                        wl.c.value == 1,
                        wl.c.label.in_(_SERVICE_WALLET_LABELS),
                    )
                )
            }
            er, ev = schema.entity_relationships, schema.relationship_evidence
            first_ev = (
                select(ev.c.relationship_id, func.min(ev.c.tx_id).label("tx_id"))
                .group_by(ev.c.relationship_id)
                .subquery()
            )
            funded = conn.execute(
                select(er.c.source_ref, er.c.target_ref, first_ev.c.tx_id)
                .select_from(er.outerjoin(first_ev, first_ev.c.relationship_id == er.c.id))
                .where(er.c.chain == chain, er.c.kind == "funded_by", er.c.status == "active")
            ).all()
            ir = schema.ingestion_runs
            ingested = {
                str(r[0])
                for r in conn.execute(select(ir.c.address).where(ir.c.chain == chain).distinct())
            }
        truncated = len(rows) > self.max_rows
        xfers: list[cl.Xfer] = []
        for r in rows[: self.max_rows]:
            try:
                amount: int | None = int(str(r.amount_raw))
            except ValueError:
                amount = None
            xfers.append(
                cl.Xfer(
                    tx_id=str(r.tx_id),
                    position=r.block_number if r.block_number is not None else r.slot,
                    time=r.block_time,
                    asset=str(r.token) if r.token else None,
                    sender=str(r.from_address),
                    recipient=str(r.to_address),
                    amount=amount,
                    decimals=r.decimals,
                    classification=str(r.classification or "unclassified"),
                )
            )
        account_types = {str(a): str(lab) for a, lab in labelled}
        contracts = {a for a, lab in account_types.items() if lab in _CONTRACT_LABELS}
        tokens = {x.asset for x in xfers if x.asset is not None}
        base: set[str] = (
            set(BASE_ASSET_ADDRESSES)
            if chain == "ethereum"
            else set(CHAIN_BASE_ASSETS.get(chain, ()))
        )
        excluded = frozenset(created | contracts | services | tokens | base)
        funders = {str(s): (str(tg), str(tx or "")) for s, tg, tx in funded}
        return Inputs(xfers, excluded, funders, frozenset(ingested), account_types, truncated)

    # ------------------------------------------------------------------ analysis

    def _analyze(
        self, chain: str, level: cl.Level
    ) -> tuple[Inputs, cl.Result, list[tuple[str, str]], dict[str, Any]]:
        inputs = self.load(chain)
        params = cl.Params(
            forward_window=3_200 if is_evm_chain(chain) else 10_000,
            native_tolerance=10**16 if is_evm_chain(chain) else 10**7,
        )
        result = cl.build(
            chain,
            inputs.xfers,
            inputs.excluded,
            level=level,
            params=params,
            stored_funders=inputs.funders,
        )
        base = (
            BASE_ASSET_ADDRESSES
            if chain == "ethereum"
            else CHAIN_BASE_ASSETS.get(chain, frozenset())
        )
        classes = mv.classify(
            inputs.xfers,
            deposits=result.deposits,
            cluster_of=result.cluster_of(),
            excluded=result.excluded,
            base_assets=base,
        )
        flows = mv.flows(
            inputs.xfers,
            classes,
            result.cluster_of(),
            native_decimals=_NATIVE_DECIMALS.get(chain, 18),
        )
        return inputs, result, classes, flows

    def _coverage(self, inputs: Inputs) -> dict[str, Any]:
        times = [x.time for x in inputs.xfers if x.time is not None]
        return {
            "transfers_scanned": len(inputs.xfers),
            "max_rows": self.max_rows,
            "truncated": inputs.truncated,
            "oldest": min(times).isoformat() if times else None,
            "newest": max(times).isoformat() if times else None,
            "wallets_ingested": len(inputs.ingested),
        }

    def overview(self, chain: str, level: cl.Level, limit: int) -> dict[str, Any]:
        inputs, result, _classes, flows = self._analyze(chain, level)
        ids = {c.id for c in result.clusters[:limit]}
        items = [
            {
                "id": c.id,
                "size": len(c.members),
                "basis": c.basis,
                "rules": c.rules,
                "members_preview": c.members[:8],
                "members_truncated": len(c.members) > 8,
                "ingested_members": sum(1 for m in c.members if m in inputs.ingested),
            }
            for c in result.clusters[:limit]
        ]
        cluster_flows = [
            f
            for f in flows["items"]
            if (not f["source_is_cluster"] or f["source"] in ids)
            and (not f["target_is_cluster"] or f["target"] in ids)
        ]
        return {
            "chain": chain,
            "version": cl.VERSION,
            "movements_version": mv.VERSION,
            "level": level,
            "statement": cl.STATEMENT,
            "clusters": items,
            "clusters_total": len(result.clusters),
            "clusters_truncated": len(result.clusters) > limit,
            "flows": cluster_flows,
            "flows_truncated": flows["truncated"],
            "class_totals": flows["class_totals"],
            "links_by_rule": _count(k.rule for k in result.links),
            "deposit_addresses": len(result.deposits.hub_of),
            "deposit_hubs": len(result.deposits.hubs),
            "excluded_addresses": len(result.excluded),
            "refused_merges": result.refused[:20],
            "coverage": self._coverage(inputs),
            "limitations": LIMITATIONS,
        }

    def detail(self, chain: str, cluster_id: str, level: cl.Level) -> dict[str, Any] | None:
        inputs, result, _classes, flows = self._analyze(chain, level)
        cluster = next((c for c in result.clusters if c.id == cluster_id), None)
        if cluster is None:
            return None
        degree = cl.degrees(inputs.xfers)
        member_set = set(cluster.members)
        nearby = [
            k.as_json()
            for k in result.links
            if k.strength == "weak" and (k.a in member_set or k.b in member_set)
        ]
        return {
            "chain": chain,
            "version": cl.VERSION,
            "level": level,
            "statement": cl.STATEMENT,
            "id": cluster.id,
            "basis": cluster.basis,
            "rules": cluster.rules,
            "members": [
                {
                    "address": m,
                    "account_type": inputs.account_types.get(m),
                    "ingested": m in inputs.ingested,
                    "counterparties": degree.get(m, 0),
                }
                for m in cluster.members
            ],
            "links": [k.as_json() for k in cluster.links],
            "weak_links": nearby[:50],
            "flows": [f for f in flows["items"] if cluster_id in (f["source"], f["target"])][:100],
            "coverage": self._coverage(inputs),
            "limitations": LIMITATIONS,
        }

    # ------------------------------------------------------------------ free data growth

    def expand(
        self,
        chain: str,
        seed: str,
        limit: int,
        ingest: Callable[[str], dict[str, Any]],
    ) -> dict[str, Any]:
        """Ingest the seed, then up to ``limit`` not-yet-ingested, non-hub counterparties."""
        if not self._expand_lock.acquire(blocking=False):
            raise ClusterBusyError("an expansion is already running")
        try:
            runs = [{"address": seed, "role": "seed", **ingest(seed)}]
            inputs = self.load(chain)
            excluded = cl.hubs(inputs.xfers, inputs.excluded, cl.Params())
            seen: dict[str, int] = {}
            for x in inputs.xfers:
                for a, b in ((x.sender, x.recipient), (x.recipient, x.sender)):
                    if a == seed and b != seed and b not in excluded:
                        seen[b] = seen.get(b, 0) + 1
            picks = [
                a
                for a, _n in sorted(seen.items(), key=lambda kv: (-kv[1], kv[0]))
                if a not in inputs.ingested
            ][: min(limit, MAX_EXPAND)]
            for a in picks:
                runs.append({"address": a, "role": "counterparty", **ingest(a)})
            return {
                "chain": chain,
                "seed": seed,
                "runs": runs,
                "rpc_calls": sum(int(r.get("rpc_calls") or 0) for r in runs),
                "candidates_skipped_already_ingested": sum(1 for a in seen if a in inputs.ingested),
            }
        finally:
            self._expand_lock.release()


def _count(values: Any) -> dict[str, int]:
    out: dict[str, int] = {}
    for v in values:
        out[str(v)] = out.get(str(v), 0) + 1
    return out

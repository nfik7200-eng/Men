"""Movement classes for stored transfers, and flows between wallet clusters.

Version ``movements-1.0.0`` (ADR-061, Proposed). Classes follow docs/MASTER_SPECIFICATION.md §4.C.
First match wins:

1. ``mint`` / ``burn``: set by parsing (zero-address sender or recipient). Basis ``observed``.
2. ``cex_deposit``: the recipient is a behavioural deposit address (``bip.intel.clusters``).
3. ``internal_move``: a deposit address forwarding to its hub, or both ends in the same cluster.
4. ``swap_buy`` / ``swap_sell``: in one transaction a non-hub address sends one asset and receives
   another. Receiving a non-base asset is a buy; sending a non-base asset for a base asset is a
   sell. Base assets are the native coin and ``base_assets``. Without both legs stored, no swap.
5. ``transfer``: both ends are ordinary addresses (not excluded as contracts or services).
6. ``unknown``: anything else.

``bridge`` and ``cex_withdrawal`` need a curated, source-cited address list and are not produced in
this version. Every class except mint/burn is a heuristic, and is labelled so.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from bip.intel.clusters import Deposits, Xfer

VERSION = "movements-1.0.0"
CLASSES = (
    "mint",
    "burn",
    "cex_deposit",
    "internal_move",
    "swap_buy",
    "swap_sell",
    "transfer",
    "unknown",
)
_FLOW_EVIDENCE = 5


def _swap_direction(
    legs_out: set[str | None], legs_in: set[str | None], base: frozenset[str | None]
) -> str | None:
    if not legs_out or not legs_in or legs_out == legs_in:
        return None
    if any(a not in base for a in legs_in - legs_out):
        return "swap_buy"
    if any(a not in base for a in legs_out - legs_in):
        return "swap_sell"
    return None


def classify(
    xfers: Sequence[Xfer],
    *,
    deposits: Deposits,
    cluster_of: Mapping[str, str],
    excluded: frozenset[str],
    base_assets: Iterable[str],
) -> list[tuple[str, str]]:
    """(class, basis) for each transfer, in input order."""
    base: frozenset[str | None] = frozenset([None, *base_assets])
    outs: dict[tuple[str, str], set[str | None]] = defaultdict(set)
    ins: dict[tuple[str, str], set[str | None]] = defaultdict(set)
    for x in xfers:
        outs[(x.tx_id, x.sender)].add(x.asset)
        ins[(x.tx_id, x.recipient)].add(x.asset)
    direction: dict[tuple[str, str], str | None] = {}

    def swap_of(tx: str, addr: str) -> str | None:
        key = (tx, addr)
        if key not in direction:
            direction[key] = (
                None
                if addr in excluded
                else _swap_direction(outs.get(key, set()), ins.get(key, set()), base)
            )
        return direction[key]

    result: list[tuple[str, str]] = []
    for x in xfers:
        if x.classification in ("mint", "burn"):
            result.append((x.classification, "observed"))
        elif x.recipient in deposits.hub_of:
            result.append(("cex_deposit", "heuristic"))
        elif deposits.hub_of.get(x.sender) == x.recipient or (
            x.sender in cluster_of and cluster_of.get(x.recipient) == cluster_of[x.sender]
        ):
            result.append(("internal_move", "heuristic"))
        elif (s := swap_of(x.tx_id, x.sender) or swap_of(x.tx_id, x.recipient)) is not None:
            result.append((s, "heuristic"))
        elif x.sender not in excluded and x.recipient not in excluded:
            result.append(("transfer", "heuristic"))
        else:
            result.append(("unknown", "heuristic"))
    return result


def _scale(raw: int, decimals: int) -> str:
    if decimals <= 0:
        return str(raw)
    whole, frac = divmod(raw, 10**decimals)
    frac_s = str(frac).rjust(decimals, "0").rstrip("0")
    return f"{whole}.{frac_s}" if frac_s else str(whole)


def flows(
    xfers: Sequence[Xfer],
    classes: Sequence[tuple[str, str]],
    cluster_of: Mapping[str, str],
    *,
    native_decimals: int,
    max_flows: int = 200,
) -> dict[str, Any]:
    """Transfers aggregated between groups (a cluster, or a single address), per asset.

    Only flows with a cluster on at least one side are listed. Amounts are integer strings; the
    scaled amount is given only when every row's decimals are known. Missing amounts are counted,
    never added as zero.
    """
    agg: dict[tuple[str, str, str | None], dict[str, Any]] = {}
    totals: dict[str, int] = defaultdict(int)
    for x, (cls, _basis) in zip(xfers, classes, strict=True):
        totals[cls] += 1
        src = cluster_of.get(x.sender)
        dst = cluster_of.get(x.recipient)
        if src is None and dst is None:
            continue
        key = (src or x.sender, dst or x.recipient, x.asset)
        row = agg.setdefault(
            key,
            {
                "source": key[0],
                "target": key[1],
                "source_is_cluster": src is not None,
                "target_is_cluster": dst is not None,
                "asset": x.asset,
                "count": 0,
                "amount_raw": 0,
                "missing_amounts": 0,
                "decimals": set[int | None](),
                "first_seen": None,
                "last_seen": None,
                "classes": defaultdict(int),
                "evidence": [],
            },
        )
        row["count"] += 1
        if x.amount is None:
            row["missing_amounts"] += 1
        else:
            row["amount_raw"] += x.amount
        row["decimals"].add(native_decimals if x.asset is None else x.decimals)
        row["classes"][cls] += 1
        if x.time is not None:
            iso = x.time.isoformat()
            row["first_seen"] = min(row["first_seen"] or iso, iso)
            row["last_seen"] = max(row["last_seen"] or iso, iso)
        if len(row["evidence"]) < _FLOW_EVIDENCE:
            row["evidence"].append(x.tx_id)
    items: list[dict[str, Any]] = []
    for row in sorted(agg.values(), key=lambda r: (-r["count"], r["source"], r["target"])):
        decs: set[int | None] = row.pop("decimals")
        dec = next(iter(decs)) if len(decs) == 1 else None
        has_amount = row["count"] > row["missing_amounts"]
        row["amount"] = _scale(row["amount_raw"], dec) if dec is not None and has_amount else None
        row["amount_raw"] = str(row["amount_raw"]) if has_amount else None
        row["classes"] = dict(row["classes"])
        row["intra_cluster"] = row["source_is_cluster"] and row["source"] == row["target"]
        items.append(row)
    return {
        "items": items[:max_flows],
        "total": len(items),
        "truncated": len(items) > max_flows,
        "class_totals": {c: totals.get(c, 0) for c in CLASSES},
    }

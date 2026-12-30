"""Compact behaviour summaries and discrete behaviour signatures per entity.

Built only from data BIP already stores: intelligence-memory facts (activity levels are
power-of-two buckets, as memory records them), stored wallet feature vectors, Solana
discovery details, pool creation events, discovery signals and entity relationships.
The signature is a deterministic string of bucketed components, so equal behaviour gives an
equal signature and recurring signatures can be grouped.
"""

from __future__ import annotations

import json
import math
from collections import defaultdict
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection

from bip.classification.evidence import EntityIndex, _has, _j

J = dict[str, Any]
FEATURE_VERSION = "beh-1.0"


def _log_bucket(x: float | None) -> int | None:
    if x is None:
        return None
    if x <= 0:
        return 0
    return int(math.floor(math.log2(x))) + 1


def _share_bucket(x: float | None) -> str:
    if x is None:
        return "na"
    return "lo" if x < 0.34 else ("mid" if x < 0.67 else "hi")


def _ratio_bucket(x: float | None) -> str:
    if x is None:
        return "na"
    return "regular" if x < 0.5 else ("mixed" if x < 1.5 else "bursty")


def build_summaries(conn: Connection, idx: EntityIndex) -> dict[int, J]:
    """Return entity_id -> summary dict {signature, features, tokens, components, coverage}."""
    facts: dict[int, dict[str, J]] = defaultdict(dict)
    funded: dict[int, int] = defaultdict(int)
    if _has(conn, "entity_facts"):
        for eid, fk, vj in conn.execute(
            text("SELECT entity_id, fact_key, value_json FROM entity_facts WHERE status='current'")
        ):
            if fk.startswith("funded_by:"):
                funded[int(eid)] += 1
                continue
            if fk.startswith("signal:"):
                continue
            facts[int(eid)][fk] = _j(vj)

    feats: dict[tuple[str, str], J] = {}
    if _has(conn, "wallet_features"):
        for ch, ad, pj in conn.execute(
            text(
                "SELECT wf.chain, wf.address, wf.payload_json FROM wallet_features wf JOIN"
                " (SELECT chain, address, MAX(id) mid FROM wallet_features GROUP BY chain, address) m"
                " ON m.mid = wf.id"
            )
        ):
            feats[(ch, ad)] = _j(pj).get("values") or {}

    mints: dict[str, J] = {}
    if _has(conn, "solana_discoveries"):
        for ref, dj in conn.execute(
            text("SELECT ref, detail_json FROM solana_discoveries WHERE kind='mint'")
        ):
            mints[ref] = _j(dj)

    pools: dict[tuple[str, str], J] = {}
    if _has(conn, "pool_events"):
        for ch, pool, proto in conn.execute(text("SELECT chain, pool, protocol FROM pool_events")):
            pools[(ch, pool)] = {"protocol": proto}

    sig_det: dict[tuple[str, str], set[str]] = defaultdict(set)
    if _has(conn, "signals"):
        for ch, ref, det in conn.execute(
            text(
                "SELECT chain, subject_ref, detector_id FROM signals WHERE status <> 'invalidated'"
            )
        ):
            sig_det[(ch, ref)].add(det)

    rel: dict[tuple[str, str], dict[str, int]] = defaultdict(lambda: defaultdict(int))
    if _has(conn, "entity_relationships"):
        for ch, kind, s, t in conn.execute(
            text(
                "SELECT chain, kind, source_ref, target_ref FROM entity_relationships"
                " WHERE status='active'"
            )
        ):
            rel[(ch, s)][kind + "_out"] += 1
            rel[(ch, t)][kind + "_in"] += 1

    out: dict[int, J] = {}
    for eid, (chain, ref, kind) in idx.by_id.items():
        f = facts.get(eid, {})
        comp: list[str] = [f"kind={kind}"]
        tokens: set[str] = {f"kind:{kind}", f"chain:{chain}"}
        features: J = {}
        coverage: J = {"memory_facts": sorted(f)}

        act = f.get("activity")
        if act is not None:
            o, i, cp = (
                int(act.get(k) or 0)
                for k in ("stored_transfers_out", "stored_transfers_in", "counterparties")
            )
            lvl = int(act.get("level") or 0)
            direction = (
                "none" if o + i == 0 else ("out" if i == 0 else ("in" if o == 0 else "both"))
            )
            comp += [f"act={lvl}", f"dir={direction}", f"cp={_log_bucket(cp)}"]
            tokens |= {f"activity_level:{lvl}", f"flow:{direction}"}
            features.update(
                {"activity_level": lvl, "transfers_out": o, "transfers_in": i, "counterparties": cp}
            )
        ta = f.get("token_activity")
        if ta is not None:
            lvl = int(ta.get("level") or 0)
            comp.append(f"tok_act={lvl}")
            tokens.add(f"token_activity_level:{lvl}")
            features["token_activity_level"] = lvl
            features["token_transfers"] = int(ta.get("stored_transfers") or 0)
        rd = f.get("role:deployer")
        if rd is not None:
            n = int(rd.get("contracts_deployed") or 0)
            b = _log_bucket(n) or 0
            comp.append(f"deploys={b}")
            tokens.add("deployer")
            features["contracts_deployed"] = n
        an = f.get("announced")
        if an is not None:
            comp.append(f"announced={an.get('as')}")
        if kind == "token" and ref in mints:
            m = mints[ref]
            prog = "t22" if str(m.get("token_program", "")).startswith("Tokenz") else "spl"
            comp += [f"prog={prog}", f"dec={m.get('decimals')}", f"ix={m.get('instruction')}"]
            tokens |= {f"mint_program:{prog}", f"decimals:{m.get('decimals')}"}
            features["decimals"] = m.get("decimals")
        if (chain, ref) in pools or "pool" in f:
            proto = pools.get((chain, ref), {}).get("protocol") or f.get("pool", {}).get("protocol")
            comp.append(f"pool={proto}")
            tokens.add(f"pool_protocol:{proto}")
        if funded.get(eid):
            comp.append(f"funders={_log_bucket(funded[eid])}")
            features["funders"] = funded[eid]
        dets = sorted(sig_det.get((chain, ref), ()))
        if dets:
            comp.append("sig=" + "+".join(dets))
            tokens |= {f"signal:{d}" for d in dets}
        rr = rel.get((chain, ref))
        if rr:
            for k in sorted(rr):
                comp.append(f"rel_{k}={_log_bucket(rr[k])}")
            features.update({f"rel_{k}": v for k, v in rr.items()})
        wv = feats.get((chain, ref))
        if wv:
            fb = {
                "tx": _log_bucket(wv.get("tx_count")),
                "rate": _log_bucket(wv.get("tx_per_active_day")),
                "fail": _share_bucket(wv.get("failed_tx_rate")),
                "top_cp": _share_bucket(wv.get("counterparty_top_share")),
                "timing": _ratio_bucket(wv.get("inter_tx_cv")),
                "tok": _share_bucket(wv.get("token_transfer_share")),
                "burst": _log_bucket(wv.get("burst_max_10min")),
            }
            fb = {k: ("na" if v is None else v) for k, v in fb.items()}
            comp += [f"f_{k}={v}" for k, v in fb.items()]
            tokens |= {f"feat_{k}:{v}" for k, v in fb.items()}
            features.update({f"wf_{k}": v for k, v in wv.items() if isinstance(v, int | float)})
            coverage["wallet_features"] = True
        informative = len(comp) > 1 or bool(f)
        out[eid] = {
            "chain": chain,
            "ref": ref,
            "kind": kind,
            "signature": "|".join(comp),
            "components": comp,
            "tokens": sorted(tokens),
            "features": features,
            "coverage": coverage,
            "informative": informative,
        }
    return out


def numeric_vector(summary: J, keys: list[str]) -> list[float]:
    f = summary["features"]
    vec = []
    for k in keys:
        v = f.get(k)
        vec.append(
            math.log1p(float(v))
            if isinstance(v, int | float) and v >= 0
            else (float(v) if isinstance(v, int | float) else 0.0)
        )
    return vec


def dumps(v: Any) -> str:
    return json.dumps(v, sort_keys=True, separators=(",", ":"))

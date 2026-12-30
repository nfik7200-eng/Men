"""Search for upcoming ecosystems, in two separate lanes.

An ecosystem here means a chain, protocol or project community that is announced, or that shows
early activity, but is not yet established.

- ``outside_claims``: stored outside text (web-intel documents, feed items, recorded claims)
  that talks about upcoming mainnets, launches, grants or ecosystem funding. Marked
  ``external_claim``, with source and date.
- ``onchain_early_signs``: clusters of newly deployed contracts from one deployer, with new
  pools and new tokens that touch those contracts, from detectors BIP already has. Marked
  ``onchain_observed`` activity, described as early signs, not proof that an ecosystem is
  upcoming.

No model output is used, and nothing here is presented as an established upcoming ecosystem.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from bip.intel.event_tracker import EventTracker, classify_claim_kind
from bip.intel.wallet_activity import iso, norm_addr, parse_time, ro, tables

ECOSYSTEM_WORDS = (
    r"\becosystem\b",
    r"\bmainnet\b",
    r"\bgrant program\b",
    r"\bfoundation grant\b",
    r"\bgrants?\b",
    r"\becosystem fund",
    r"\btestnet\b",
    r"\bnew chain\b",
    r"\blayer ?2 launch\b",
    r"\brollup launch\b",
)
FORWARD_WORDS = (
    r"\bupcoming\b",
    r"\bwill\b",
    r"\bplans?\b",
    r"\bplanned\b",
    r"\bsoon\b",
    r"\bcoming\b",
    r"\bscheduled\b",
    r"\bexpected\b",
    r"\blaunch(?:es|ing)?\b",
    r"\bto launch\b",
)

CLAIM_NOTE = (
    "Outside claim. It is not verified, and it is not proof that the ecosystem will launch."
)
EARLY_NOTE = (
    "Early on-chain activity observed by BIP's detectors. It is a sign of new activity, not proof "
    "that an ecosystem is upcoming or will become established."
)


def _matches_ecosystem(text: str) -> bool:
    t = (text or "").lower()
    return any(re.search(p, t) for p in ECOSYSTEM_WORDS)


def _forward(text: str) -> bool:
    t = (text or "").lower()
    return any(re.search(p, t) for p in FORWARD_WORDS)


class EcosystemSearch:
    def __init__(self, data_root: Path, bip_db: Path) -> None:
        self.data_root = Path(data_root)
        self.bip_db = Path(bip_db)
        self.events = EventTracker(data_root, bip_db)

    def claims(self, query: str | None = None) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for e in self.events._scan_stored_claims() + self.events._stored_events("announced_claims"):
            text = f"{e.get('title') or ''} {e.get('subject') or ''}"
            if not (_matches_ecosystem(text) or e.get("event_kind") == "ecosystem"):
                continue
            if query and query.lower() not in text.lower():
                continue
            rows.append(
                {
                    "title": e.get("title"),
                    "source": e.get("source"),
                    "source_ref": e.get("source_ref"),
                    "date": e.get("observed_at"),
                    "scheduled_at": e.get("scheduled_at"),
                    "chain": e.get("chain") or None,
                    "matched_kind": classify_claim_kind(text),
                    "forward_looking_wording": _forward(text),
                    "evidence_class": "external_claim",
                    "established": False,
                    "note": CLAIM_NOTE,
                }
            )
        rows.sort(key=lambda r: str(r["date"] or ""), reverse=True)
        return rows

    def early_signs(
        self,
        *,
        chain: str | None = None,
        days: int = 14,
        min_deployments: int = 2,
        query: str | None = None,
        now: datetime | None = None,
    ) -> list[dict[str, Any]]:
        now = now or datetime.now(UTC)
        since = now - timedelta(days=days)
        if not self.bip_db.exists():
            return []
        c = ro(self.bip_db)
        clusters: dict[tuple[str, str], dict[str, Any]] = {}
        pools: list[dict[str, Any]] = []
        tokens: list[dict[str, Any]] = []
        try:
            present = tables(c)
            if "signals" not in present:
                return []
            for r in c.execute(
                "SELECT chain, subject_ref, observed_at, explanation_json FROM signals "
                "WHERE detector_id='new_contract_deployment'"
            ):
                when = parse_time(r["observed_at"])
                if when is None or when < since:
                    continue
                if chain and r["chain"] != chain:
                    continue
                try:
                    obs = (json.loads(r["explanation_json"] or "{}") or {}).get("observed") or {}
                except ValueError:
                    obs = {}
                deployer = obs.get("deployer")
                if not deployer:
                    continue
                key = (r["chain"], norm_addr(r["chain"], deployer))
                cl = clusters.setdefault(
                    key,
                    {"chain": r["chain"], "deployer": key[1], "contracts": {}, "times": []},
                )
                cl["contracts"][norm_addr(r["chain"], r["subject_ref"])] = r["observed_at"]
                cl["times"].append(when)
            if "pool_events" in present:
                pools = [dict(r) for r in c.execute(
                    "SELECT chain, pool, token0, token1, block_time FROM pool_events"
                )]
            for r in c.execute(
                "SELECT chain, subject_ref, observed_at FROM signals "
                "WHERE detector_id IN ('new_token_activity', 'solana_new_entities') "
                "AND subject_kind='token'"
            ):
                tokens.append(dict(r))
        finally:
            c.close()

        out: list[dict[str, Any]] = []
        for cl in clusters.values():
            if len(cl["contracts"]) < min_deployments:
                continue
            contracts = set(cl["contracts"])
            linked_pools = [
                p
                for p in pools
                if p["chain"] == cl["chain"]
                and (
                    norm_addr(p["chain"], p["pool"]) in contracts
                    or norm_addr(p["chain"], p["token0"]) in contracts
                    or norm_addr(p["chain"], p["token1"]) in contracts
                )
            ]
            pool_tokens = {
                norm_addr(p["chain"], t) for p in linked_pools for t in (p["token0"], p["token1"])
            }
            linked_tokens = [
                t
                for t in tokens
                if t["chain"] == cl["chain"]
                and (
                    norm_addr(t["chain"], t["subject_ref"]) in contracts
                    or norm_addr(t["chain"], t["subject_ref"]) in pool_tokens
                )
            ]
            item = {
                "chain": cl["chain"],
                "deployer": cl["deployer"],
                "new_contracts": len(contracts),
                "contracts": sorted(contracts)[:50],
                "linked_new_pools": len(linked_pools),
                "pools": [p["pool"] for p in linked_pools][:50],
                "linked_new_tokens": len(linked_tokens),
                "tokens": sorted({t["subject_ref"] for t in linked_tokens})[:50],
                "first_seen_at": iso(min(cl["times"])),
                "last_seen_at": iso(max(cl["times"])),
                "window_days": days,
                "evidence_class": "onchain_observed",
                "interpretation": "early_activity_sign",
                "established": False,
                "note": EARLY_NOTE,
            }
            if query and query.lower() not in json.dumps(item).lower():
                continue
            out.append(item)
        out.sort(key=lambda x: (x["new_contracts"], x["linked_new_pools"]), reverse=True)
        return out

    def search(
        self,
        *,
        query: str | None = None,
        chain: str | None = None,
        days: int = 14,
        min_deployments: int = 2,
        limit: int = 50,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        claims = self.claims(query)
        signs = self.early_signs(
            chain=chain, days=days, min_deployments=min_deployments, query=query, now=now
        )
        return {
            "query": query,
            "chain": chain,
            "definition": (
                "An ecosystem is a chain, protocol or project community that is announced or "
                "shows early activity but is not yet established."
            ),
            "lanes": {
                "outside_claims": {"count": len(claims), "items": claims[:limit]},
                "onchain_early_signs": {"count": len(signs), "items": signs[:limit]},
            },
            "model_predictions_included": False,
            "notes": [
                CLAIM_NOTE,
                EARLY_NOTE,
                "Nothing in this search is an established upcoming ecosystem.",
            ],
        }

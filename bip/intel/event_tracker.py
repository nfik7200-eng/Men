"""Events and upcoming-ecosystem search, kept in separate lanes.

Lanes for ``GET /intel/events``:
- ``onchain_scheduled``: events the chain itself schedules for a future time, such as a vesting
  or timelock release time, or a queued on-chain governance proposal with an execution time.
  BIP's collector does not read those contracts yet, so this lane only holds rows that were
  recorded with ``evidence_class = onchain_observed`` and a future time held by the chain. It is
  empty rather than guessed.
- ``announced_claims``: outside announcements (Snapshot proposals, launchpad or IDO sales,
  listings, unlocks, ecosystem funding). Always ``external_claim``.
- ``recent_chain_events``: things that already happened on the chain, from detectors and stored
  tables BIP already has: new liquidity pools, new tokens, new contract deployments, new Solana
  mints, token mints and burns. These are never called upcoming.

Event types are kept separate with ``event_kind``:
``token_launch`` (first liquidity pool or token creation), ``token_offering`` (IDO / launchpad
sale / "IPO" wording), ``company_ipo`` (only when the text clearly refers to a company listing
on a stock exchange), ``mint``, ``burn``, ``unlock``, ``listing``, ``governance``,
``ecosystem``, ``contract_deployment``, ``other``.

"IPO": BIP has no IPO concept. Unless stored text clearly refers to a company IPO, an IPO is
treated as a token's first public sale or launch.

Upcoming-ecosystem search (``GET /intel/ecosystems/upcoming``): an ecosystem is a chain,
protocol or project community that is announced or shows early activity but is not yet
established. Two lanes: outside claims, and on-chain early signs (clusters of new contracts,
pools and tokens around one deployer or factory). Early signs are observations, not proof.
Model guesses are never presented as established upcoming ecosystems.

New rows live in the intel journal (``intel_events``). ``bip.sqlite3`` is read-only.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from bip.intel.memecoin_tracker import connect_intel, intel_db_path
from bip.intel.wallet_activity import iso, norm_addr, parse_time, ro, tables

EVENT_KINDS = (
    "token_launch",
    "token_offering",
    "company_ipo",
    "mint",
    "burn",
    "unlock",
    "listing",
    "governance",
    "ecosystem",
    "contract_deployment",
    "other",
)
LANES = ("onchain_scheduled", "announced_claims", "recent_chain_events")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS intel_events (
    id TEXT PRIMARY KEY,
    chain TEXT NOT NULL DEFAULT '',
    lane TEXT NOT NULL,
    event_kind TEXT NOT NULL,
    subject TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    scheduled_at TEXT,
    observed_at TEXT,
    status TEXT NOT NULL,
    evidence_class TEXT NOT NULL,
    source TEXT NOT NULL,
    source_ref TEXT,
    tx_id TEXT,
    details_json TEXT NOT NULL DEFAULT '{}',
    recorded_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_intel_events_lane ON intel_events (lane, event_kind);
"""

COMPANY_IPO_PATTERNS = (
    r"\binitial public offering\b",
    r"\bstock exchange\b",
    r"\bnyse\b",
    r"\bnasdaq\b",
    r"\bshares? (?:will|to) (?:list|trade)\b",
    r"\bgo(?:es|ing)? public\b",
    r"\bipo filing\b",
    r"\bfiles? for (?:an )?ipo\b",
)
OFFERING_PATTERNS = (
    r"\bido\b",
    r"\binitial dex offering\b",
    r"\bigo\b",
    r"\blaunchpad\b",
    r"\btoken sale\b",
    r"\bpublic sale\b",
    r"\bpresale\b",
    r"\bfair launch\b",
    r"\btge\b",
    r"\btoken generation event\b",
    r"\bipo\b",
)
KIND_PATTERNS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("unlock", (r"\bunlock", r"\bvesting\b", r"\bcliff\b")),
    ("listing", (r"\blisting\b", r"\bwill list\b", r"\blists on\b", r"\blisted on\b")),
    ("burn", (r"\bburn",)),
    ("mint", (r"\bmint(?:s|ed|ing)?\b",)),
    (
        "ecosystem",
        (
            r"\becosystem\b",
            r"\bmainnet launch\b",
            r"\bmainnet\b",
            r"\bgrant program\b",
            r"\bfoundation grant\b",
            r"\bgrants?\b",
            r"\becosystem fund",
        ),
    ),
    ("governance", (r"\bproposal\b", r"\bgovernance\b", r"\bsnapshot\b", r"\bvote\b")),
    ("token_launch", (r"\blaunch", r"\bgoes live\b")),
)
UPCOMING_WORDS = (
    r"\bupcoming\b",
    r"\bwill launch\b",
    r"\bto launch\b",
    r"\bplanned\b",
    r"\bsoon\b",
    r"\bcoming\b",
    r"\bscheduled\b",
    r"\bexpected\b",
    r"\bnext (?:week|month|quarter)\b",
)


def classify_claim_kind(text: str) -> str:
    t = (text or "").lower()
    if any(re.search(p, t) for p in COMPANY_IPO_PATTERNS):
        return "company_ipo"
    if any(re.search(p, t) for p in OFFERING_PATTERNS):
        return "token_offering"
    for kind, pats in KIND_PATTERNS:
        if any(re.search(p, t) for p in pats):
            return kind
    return "other"


def _connect(path: Path) -> sqlite3.Connection:
    conn = connect_intel(path)
    conn.executescript(_SCHEMA)
    return conn


def _event_id(*parts: Any) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()[:32]


class EventTracker:
    def __init__(self, data_root: Path, bip_db: Path) -> None:
        self.data_root = Path(data_root)
        self.bip_db = Path(bip_db)
        self.intel_path = intel_db_path(self.data_root)

    # ------------------------------------------------------------------ recording claims
    def record_claim(
        self,
        *,
        title: str,
        source: str,
        source_ref: str | None = None,
        chain: str = "",
        subject: str = "",
        scheduled_at: str | None = None,
        published_at: str | None = None,
        event_kind: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> str:
        """Store an outside announcement as an external claim. Never marks it on-chain."""
        kind = event_kind or classify_claim_kind(title)
        if kind not in EVENT_KINDS:
            raise ValueError(f"unknown event_kind {kind}")
        eid = _event_id("claim", source, source_ref or title, scheduled_at or "")
        conn = _connect(self.intel_path)
        try:
            with conn:
                conn.execute(
                    """INSERT INTO intel_events (id, chain, lane, event_kind, subject, title,
                        scheduled_at, observed_at, status, evidence_class, source, source_ref,
                        details_json, recorded_at)
                    VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(id) DO UPDATE SET title=excluded.title,
                        scheduled_at=excluded.scheduled_at, observed_at=excluded.observed_at,
                        event_kind=excluded.event_kind, details_json=excluded.details_json""",
                    (
                        eid,
                        chain,
                        "announced_claims",
                        kind,
                        subject or title[:200],
                        title[:500],
                        iso(parse_time(scheduled_at)),
                        iso(parse_time(published_at)),
                        "announced",
                        "external_claim",
                        source,
                        source_ref,
                        json.dumps(details or {}, separators=(",", ":")),
                        datetime.now(UTC).isoformat(),
                    ),
                )
        finally:
            conn.close()
        return eid

    def record_onchain_scheduled(
        self,
        *,
        chain: str,
        event_kind: str,
        subject: str,
        scheduled_at: str,
        source: str,
        tx_id: str | None = None,
        title: str = "",
        details: dict[str, Any] | None = None,
    ) -> str:
        """Store a future time that the chain itself holds (for a future collector)."""
        when = parse_time(scheduled_at)
        if when is None:
            raise ValueError("scheduled_at must be a time held by the chain")
        if event_kind not in EVENT_KINDS:
            raise ValueError(f"unknown event_kind {event_kind}")
        eid = _event_id("onchain", chain, subject, iso(when), event_kind)
        conn = _connect(self.intel_path)
        try:
            with conn:
                conn.execute(
                    """INSERT OR REPLACE INTO intel_events (id, chain, lane, event_kind, subject,
                        title, scheduled_at, status, evidence_class, source, tx_id, details_json,
                        recorded_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        eid,
                        chain,
                        "onchain_scheduled",
                        event_kind,
                        subject,
                        title,
                        iso(when),
                        "scheduled",
                        "onchain_observed",
                        source,
                        tx_id,
                        json.dumps(details or {}, separators=(",", ":")),
                        datetime.now(UTC).isoformat(),
                    ),
                )
        finally:
            conn.close()
        return eid

    # ------------------------------------------------------------------ stored claims
    def _scan_stored_claims(self) -> list[dict[str, Any]]:
        """Outside text BIP already stored: web-intel documents and feed items."""
        out: list[dict[str, Any]] = []
        if not self.bip_db.exists():
            return out
        c = ro(self.bip_db)
        try:
            present = tables(c)
            if "web_intel_documents" in present:
                for r in c.execute(
                    "SELECT id, url, title, description, published_at, first_seen_at "
                    "FROM web_intel_documents"
                ):
                    # Titles only: stored descriptions can hold whole pages of markup, and
                    # matching those produced unrelated hits.
                    text = r["title"] or ""
                    kind = classify_claim_kind(text)
                    if kind == "other":
                        continue
                    out.append(
                        {
                            "id": _event_id("webdoc", r["id"]),
                            "chain": "",
                            "lane": "announced_claims",
                            "event_kind": kind,
                            "subject": (r["title"] or "")[:200],
                            "title": r["title"] or "",
                            "scheduled_at": None,
                            "observed_at": r["published_at"] or r["first_seen_at"],
                            "status": "announced",
                            "evidence_class": "external_claim",
                            "source": "web_intel_documents",
                            "source_ref": r["url"],
                            "upcoming_wording": any(
                                re.search(p, text.lower()) for p in UPCOMING_WORDS
                            ),
                        }
                    )
            if "web_feed_items" in present:
                for r in c.execute(
                    "SELECT id, feed_url, title, link, published FROM web_feed_items"
                ):
                    text = r["title"] or ""
                    kind = classify_claim_kind(text)
                    if kind == "other":
                        continue
                    out.append(
                        {
                            "id": _event_id("feed", r["id"]),
                            "chain": "",
                            "lane": "announced_claims",
                            "event_kind": kind,
                            "subject": text[:200],
                            "title": text,
                            "scheduled_at": None,
                            "observed_at": r["published"],
                            "status": "announced",
                            "evidence_class": "external_claim",
                            "source": "web_feed_items",
                            "source_ref": r["link"] or r["feed_url"],
                            "upcoming_wording": any(
                                re.search(p, text.lower()) for p in UPCOMING_WORDS
                            ),
                        }
                    )
        except sqlite3.Error:
            return out
        finally:
            c.close()
        return out

    def _stored_events(self, lane: str) -> list[dict[str, Any]]:
        if not self.intel_path.exists():
            return []
        conn = _connect(self.intel_path)
        try:
            rows = []
            for r in conn.execute("SELECT * FROM intel_events WHERE lane=?", (lane,)):
                d = dict(r)
                d["details"] = json.loads(d.pop("details_json") or "{}")
                rows.append(d)
            return rows
        finally:
            conn.close()

    # ------------------------------------------------------------------ recent chain events
    def recent_chain_events(self, chain: str | None = None) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        if not self.bip_db.exists():
            return out
        c = ro(self.bip_db)
        try:
            present = tables(c)
            if "pool_events" in present:
                for r in c.execute(
                    "SELECT chain, pool, token0, token1, tx_id, block_time, protocol "
                    "FROM pool_events"
                ):
                    out.append(
                        self._recent(
                            r["chain"],
                            "token_launch",
                            r["pool"],
                            "Liquidity pool created",
                            r["block_time"],
                            "pool_events",
                            r["tx_id"],
                            {"token0": r["token0"], "token1": r["token1"],
                             "protocol": r["protocol"],
                             "launch_note": "A first liquidity pool is treated as a token launch."},
                        )
                    )
            if "signals" in present:
                det_kind = {
                    "new_token_activity": "token_launch",
                    "new_contract_deployment": "contract_deployment",
                    "solana_new_entities": "mint",
                }
                marks = ",".join("?" * len(det_kind))
                for r in c.execute(
                    f"SELECT detector_id, chain, subject_kind, subject_ref, title, observed_at, "  # noqa: S608
                    f"evidence_json FROM signals WHERE detector_id IN ({marks})",
                    tuple(det_kind),
                ):
                    kind = det_kind[r["detector_id"]]
                    if r["detector_id"] == "solana_new_entities" and r["subject_kind"] != "token":
                        kind = "contract_deployment"
                    out.append(
                        self._recent(
                            r["chain"],
                            kind,
                            r["subject_ref"],
                            r["title"],
                            r["observed_at"],
                            f"signals:{r['detector_id']}",
                            None,
                            {"subject_kind": r["subject_kind"]},
                        )
                    )
            if "transfers" in present:
                for r in c.execute(
                    "SELECT chain, tx_id, token, from_address, to_address, amount_raw, decimals, "
                    "classification, block_time FROM transfers "
                    "WHERE classification IN ('mint', 'burn')"
                ):
                    out.append(
                        self._recent(
                            r["chain"],
                            r["classification"],
                            norm_addr(r["chain"], r["token"]),
                            f"Token {r['classification']} observed",
                            r["block_time"],
                            "transfers",
                            r["tx_id"],
                            {"amount_raw": r["amount_raw"], "decimals": r["decimals"],
                             "from_address": r["from_address"], "to_address": r["to_address"]},
                        )
                    )
                # Dead-address burns are left unclassified by the parser; include them as burns.
                for r in c.execute(
                    "SELECT chain, tx_id, token, from_address, to_address, amount_raw, decimals, "
                    "block_time FROM transfers WHERE lower(to_address) = ? "
                    "AND classification <> 'burn'",
                    ("0x" + "0" * 36 + "dead",),
                ):
                    out.append(
                        self._recent(
                            r["chain"],
                            "burn",
                            norm_addr(r["chain"], r["token"]),
                            "Tokens sent to the dead burn address",
                            r["block_time"],
                            "transfers",
                            r["tx_id"],
                            {"amount_raw": r["amount_raw"], "decimals": r["decimals"],
                             "from_address": r["from_address"], "burn_address": "dead_address"},
                        )
                    )
        except sqlite3.Error:
            return out
        finally:
            c.close()
        if chain:
            out = [e for e in out if e["chain"] == chain]
        return out

    @staticmethod
    def _recent(
        chain: str,
        kind: str,
        subject: Any,
        title: str,
        when: Any,
        source: str,
        tx_id: Any,
        details: dict[str, Any],
    ) -> dict[str, Any]:
        return {
            "id": _event_id("recent", source, chain, subject, tx_id or "", when or ""),
            "chain": chain,
            "lane": "recent_chain_events",
            "event_kind": kind,
            "subject": subject,
            "title": title,
            "scheduled_at": None,
            "observed_at": iso(parse_time(when)) or when,
            "status": "observed",
            "upcoming": False,
            "evidence_class": "onchain_observed",
            "source": source,
            "tx_id": tx_id,
            "details": details,
        }

    # ------------------------------------------------------------------ read
    def events(
        self,
        *,
        chain: str | None = None,
        lane: str | None = None,
        event_kind: str | None = None,
        time_from: str | None = None,
        time_to: str | None = None,
        limit: int = 100,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        now = now or datetime.now(UTC)
        lo = parse_time(time_from)
        hi = parse_time(time_to)

        scheduled = []
        for e in self._stored_events("onchain_scheduled"):
            t = parse_time(e.get("scheduled_at"))
            e["upcoming"] = bool(t and t > now)
            if not e["upcoming"]:
                e["status"] = "time_passed"
                e["note"] = "The scheduled time has passed; this is not upcoming."
            scheduled.append(e)

        claims = self._stored_events("announced_claims") + self._scan_stored_claims()
        seen: set[str] = set()
        uniq_claims = []
        for e in claims:
            if e["id"] in seen:
                continue
            seen.add(e["id"])
            t = parse_time(e.get("scheduled_at"))
            e["upcoming"] = bool(t and t > now)
            if t and t <= now:
                e["status"] = "announced_time_passed"
            e["claim_note"] = "Outside announcement. It stays a claim even after its date passes."
            uniq_claims.append(e)

        recent = self.recent_chain_events(chain)

        def keep(e: dict[str, Any]) -> bool:
            if chain and e.get("chain") not in (chain, "", None):
                return False
            if event_kind and e.get("event_kind") != event_kind:
                return False
            t = parse_time(e.get("scheduled_at") or e.get("observed_at"))
            if lo and (t is None or t < lo):
                return False
            return not (hi and (t is None or t > hi))

        def order(rows: list[dict[str, Any]], key: str, reverse: bool) -> list[dict[str, Any]]:
            rows = [e for e in rows if keep(e)]
            rows.sort(key=lambda e: str(e.get(key) or ""), reverse=reverse)
            return rows

        lanes = {
            "onchain_scheduled": order(scheduled, "scheduled_at", False),
            "announced_claims": order(uniq_claims, "scheduled_at", False),
            "recent_chain_events": order(recent, "observed_at", True),
        }
        result: dict[str, Any] = {
            "chain": chain,
            "event_kind": event_kind,
            "as_of": iso(now),
            "lanes": {},
            "lane_notes": {
                "onchain_scheduled": (
                    "Only events whose future time is held by the chain itself. BIP does not yet "
                    "read vesting, timelock or on-chain governor schedules, so this lane stays "
                    "empty rather than guessed."
                ),
                "announced_claims": (
                    "Outside announcements (external claims). An announced event is upcoming only "
                    "when it carries a future scheduled time."
                ),
                "recent_chain_events": (
                    "Already happened on the chain. These are never upcoming."
                ),
            },
            "ipo_note": (
                "BIP has no IPO concept. Unless text clearly refers to a company IPO, an IPO is "
                "treated as a token's first public sale or launch (IDO, launchpad sale, or first "
                "liquidity pool)."
            ),
        }
        for name, rows in lanes.items():
            if lane and lane != name:
                continue
            result["lanes"][name] = {
                "count": len(rows),
                "upcoming_count": sum(1 for e in rows if e.get("upcoming")),
                "by_kind": _count_by(rows, "event_kind"),
                "items": rows[:limit],
            }
        return result


def _count_by(rows: list[dict[str, Any]], key: str) -> dict[str, int]:
    out: dict[str, int] = defaultdict(int)
    for r in rows:
        out[str(r.get(key))] += 1
    return dict(out)

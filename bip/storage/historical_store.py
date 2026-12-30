"""Storage-efficient historical evidence, TTL raw buffer, budgets, and hard protection guards.

Implements Phases 1-3 storage primitives for genesis-to-present intelligence:
- Canonical JSON SHA-256 content-hash deduplication across providers (evidence_blobs)
- Ephemeral TTL raw provider response buffer & on-demand cache (raw_response_buffer)
- Configurable per-category byte budgets with deterministic eviction order
- Hard protection guards (storage_protection + watched/confirmed/audit checks) that NEVER
  silently discard protected data (pause + alert instead)
- Fast in-memory RelevanceIndex for O(1) watchlist/entity/pool/signal matching during streaming
"""

from __future__ import annotations

import hashlib
import json
import zlib
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import delete, func, insert, or_, select, text, update

from bip.config.settings import Settings
from bip.contracts.blockchain import is_evm_chain
from bip.core.logging import get_logger
from bip.db import schema
from bip.db.repository import Repository
from bip.db.types import utcnow

log = get_logger("bip.historical_store")

# Envelope keys stripped before canonical content hashing so identical blockchain objects
# returned by two different RPC providers hash to the exact same SHA-256 digest.
_ENVELOPE_KEYS = frozenset(
    {
        "jsonrpc",
        "id",
        "provider_id",
        "fetched_at",
        "received_at",
        "latency_ms",
        "request_id",
    }
)


def _strip_envelope(obj: Any) -> Any:
    if isinstance(obj, dict):
        # Unwrap top-level JSON-RPC {"jsonrpc": "2.0", "id": 1, "result": ...}
        if "result" in obj and ("jsonrpc" in obj or "id" in obj):
            return _strip_envelope(obj["result"])
        return {
            str(k): _strip_envelope(v)
            for k, v in obj.items()
            if str(k) not in _ENVELOPE_KEYS
        }
    if isinstance(obj, list):
        return [_strip_envelope(v) for v in obj]
    return obj


def canonical_json_bytes(payload: Any) -> bytes:
    """Serialize a payload to deterministic, envelope-stripped canonical UTF-8 JSON bytes."""
    if isinstance(payload, (bytes, bytearray)):
        try:
            parsed = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return bytes(payload)
        payload = parsed
    elif isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError:
            return payload.encode("utf-8")
    cleaned = _strip_envelope(payload)
    return json.dumps(cleaned, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode(
        "utf-8"
    )


def canonical_sha256(payload: Any) -> tuple[str, bytes]:
    """Return (hex_sha256, canonical_bytes) for content-hash deduplication."""
    raw = canonical_json_bytes(payload)
    return hashlib.sha256(raw).hexdigest(), raw


@dataclass(slots=True)
class RelevanceIndex:
    """In-memory set of BIP-relevant addresses, contracts, pools, tokens, and signals."""

    chain: str
    watched_addresses: set[str] = field(default_factory=set)
    tracked_wallets: set[str] = field(default_factory=set)
    labeled_entities: set[str] = field(default_factory=set)
    known_pools_and_tokens: set[str] = field(default_factory=set)
    active_signal_refs: set[str] = field(default_factory=set)

    def _norm(self, addr: str | None) -> str:
        if not addr:
            return ""
        s = addr.strip()
        return s.lower() if is_evm_chain(self.chain) else s

    def match_reason(self, addresses: list[str | None]) -> str | None:
        """Return the highest-priority relevance reason if any address matches, else None."""
        for raw in addresses:
            a = self._norm(raw)
            if not a:
                continue
            if a in self.watched_addresses:
                return "watched_entity"
            if a in self.active_signal_refs:
                return "active_signal"
            if a in self.labeled_entities:
                return "labeled_entity"
            if a in self.known_pools_and_tokens:
                return "known_pool_or_token"
            if a in self.tracked_wallets:
                return "tracked_wallet"
        return None

    def is_watched(self, addresses: list[str | None]) -> bool:
        return any(self._norm(a) in self.watched_addresses for a in addresses if a)

    @classmethod
    def load(cls, repo: Repository, chain: str) -> RelevanceIndex:
        idx = cls(chain=chain)
        norm = (lambda s: s.strip().lower()) if is_evm_chain(chain) else (lambda s: s.strip())
        with repo.transaction() as conn:
            # 1. Watchlist entries (highest priority — always protected)
            we = schema.watchlist_entries
            for (addr,) in conn.execute(select(we.c.address).where(we.c.chain == chain)):
                if addr:
                    idx.watched_addresses.add(norm(addr))

            # 2. Tracked wallets
            w = schema.wallets
            for (addr,) in conn.execute(select(w.c.address).where(w.c.chain == chain)):
                if addr:
                    idx.tracked_wallets.add(norm(addr))

            # 3. Labeled entities (wallet_labels + reviewed entity_labels)
            wl = schema.wallet_labels
            for (addr,) in conn.execute(select(wl.c.address).where(wl.c.chain == chain)):
                if addr:
                    idx.labeled_entities.add(norm(addr))
            el = schema.entity_labels
            for (ref,) in conn.execute(select(el.c.ref).where(el.c.chain == chain)):
                if ref:
                    idx.labeled_entities.add(norm(ref))

            # 4. Known pools, tokens, and Solana discoveries
            if is_evm_chain(chain):
                pe = schema.pool_events
                for pool, t0, t1 in conn.execute(
                    select(pe.c.pool, pe.c.token0, pe.c.token1).where(pe.c.chain == chain)
                ):
                    for x in (pool, t0, t1):
                        if x:
                            idx.known_pools_and_tokens.add(norm(x))
            elif chain == "solana":
                sd = schema.solana_discoveries
                for (ref,) in conn.execute(select(sd.c.ref)):
                    if ref:
                        idx.known_pools_and_tokens.add(norm(ref))

            # 5. Active/promoted signals & open cases
            sig = schema.signals
            for (ref,) in conn.execute(
                select(sig.c.subject_ref).where(
                    sig.c.chain == chain,
                    sig.c.status.in_(("open", "promoted")),
                )
            ):
                if ref:
                    idx.active_signal_refs.add(norm(ref))

            # Cases carry no subject column: their subjects are the case evidence and case leads.
            cases = schema.cases
            open_cases = select(cases.c.id).where(
                cases.c.status.in_(("open", "investigating"))
            )
            ce = schema.case_evidence
            for (ref,) in conn.execute(
                select(ce.c.subject_ref).where(
                    ce.c.case_id.in_(open_cases),
                    or_(ce.c.chain == chain, ce.c.chain.is_(None)),
                )
            ):
                if ref:
                    idx.active_signal_refs.add(norm(ref))
            cl = schema.case_leads
            for (ref,) in conn.execute(
                select(cl.c.subject_ref).where(
                    cl.c.case_id.in_(open_cases),
                    cl.c.status.in_(("new", "investigating")),
                )
            ):
                if ref:
                    idx.active_signal_refs.add(norm(ref))
        return idx


class EvidenceStore:
    """Canonicalized SHA-256 content-hashed evidence store with hard protection markers."""

    def __init__(self, repo: Repository) -> None:
        self._repo = repo

    def put_evidence(
        self,
        chain: str,
        kind: str,
        payload: Any,
        *,
        protected: bool = False,
        protection_reason: str | None = None,
        expires_at: datetime | None = None,
    ) -> tuple[str, bool]:
        """Store canonicalized evidence; returns (sha256, created_new)."""
        sha, raw = canonical_sha256(payload)
        compressed = zlib.compress(raw, 6)
        now = utcnow()
        eb = schema.evidence_blobs
        with self._repo.transaction() as conn:
            existing = conn.execute(
                select(eb.c.sha256, eb.c.ref_count, eb.c.protected).where(eb.c.sha256 == sha)
            ).first()
            if existing is not None:
                upd: dict[str, Any] = {
                    "ref_count": int(existing[1]) + 1,
                    "last_accessed_at": now,
                }
                if protected and not existing[2]:
                    upd["protected"] = True
                    upd["protection_reason"] = protection_reason or "protected_evidence"
                    upd["expires_at"] = None
                conn.execute(update(eb).where(eb.c.sha256 == sha).values(**upd))
                created = False
            else:
                conn.execute(
                    insert(eb).values(
                        sha256=sha,
                        chain=chain,
                        kind=kind,
                        ref_count=1,
                        size_bytes=len(raw),
                        compressed_bytes=len(compressed),
                        body_zlib=compressed,
                        protected=bool(protected),
                        protection_reason=protection_reason if protected else None,
                        first_seen_at=now,
                        last_accessed_at=now,
                        expires_at=None if protected else expires_at,
                    )
                )
                created = True
            if protected:
                self._mark_protected_conn(
                    conn,
                    "evidence_blobs",
                    sha,
                    protection_reason if protection_reason in (
                        "watched_entity",
                        "confirmed_finding",
                        "audit_record",
                        "raw_ref_referenced",
                        "manual_hold",
                    ) else "watched_entity",
                    detail=f"{chain}:{kind}",
                )
        return sha, created

    def get_evidence(self, sha256: str) -> Any | None:
        eb = schema.evidence_blobs
        with self._repo.transaction() as conn:
            row = conn.execute(select(eb.c.body_zlib).where(eb.c.sha256 == sha256)).first()
            if row is None:
                return None
            conn.execute(
                update(eb).where(eb.c.sha256 == sha256).values(last_accessed_at=utcnow())
            )
        raw = zlib.decompress(row[0])
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return raw

    def protect_record(
        self, table_name: str, row_key: str, reason: str, detail: str | None = None
    ) -> None:
        with self._repo.transaction() as conn:
            self._mark_protected_conn(conn, table_name, row_key, reason, detail=detail)

    def _mark_protected_conn(
        self,
        conn: Any,
        table_name: str,
        row_key: str,
        reason: str,
        *,
        detail: str | None = None,
    ) -> None:
        sp = schema.storage_protection
        exists = conn.execute(
            select(sp.c.id).where(
                sp.c.table_name == table_name,
                sp.c.row_key == row_key,
                sp.c.reason == reason,
            )
        ).first()
        if exists is None:
            conn.execute(
                insert(sp).values(
                    table_name=table_name,
                    row_key=row_key,
                    reason=reason,
                    detail=detail[:300] if detail else None,
                    created_at=utcnow(),
                )
            )

    def is_protected(self, table_name: str, row_key: str) -> bool:
        sp = schema.storage_protection
        with self._repo.transaction() as conn:
            return (
                conn.execute(
                    select(sp.c.id).where(sp.c.table_name == table_name, sp.c.row_key == row_key)
                ).first()
                is not None
            )

    def protect_referenced_raw_payloads(self) -> int:
        """Mark all existing raw_payloads rows referenced by transactions/transfers as protected."""
        count = 0
        with self._repo.transaction() as conn:
            refs: set[str] = set()
            for tbl in (schema.transactions, schema.transfers):
                for (ref,) in conn.execute(
                    select(tbl.c.raw_ref).where(tbl.c.raw_ref.is_not(None))
                ):
                    if ref:
                        sha = ref.rsplit("/", 1)[-1]
                        refs.add(sha)
            sp = schema.storage_protection
            existing = {
                r[0]
                for r in conn.execute(
                    select(sp.c.row_key).where(
                        sp.c.table_name == "raw_payloads",
                        sp.c.reason == "raw_ref_referenced",
                    )
                )
            }
            now = utcnow()
            for sha in refs - existing:
                conn.execute(
                    insert(sp).values(
                        table_name="raw_payloads",
                        row_key=sha,
                        reason="raw_ref_referenced",
                        detail="Referenced by stored transaction or transfer raw_ref",
                        created_at=now,
                    )
                )
                count += 1
        return count


class RawResponseBuffer:
    """Ephemeral TTL buffer for raw provider responses and on-demand cache."""

    def __init__(self, repo: Repository, settings: Settings) -> None:
        self._repo = repo
        self._settings = settings
        self._evidence = EvidenceStore(repo)

    def put_raw(
        self,
        chain: str,
        provider_id: str,
        method: str,
        payload: Any,
        *,
        category: str = "raw_buffer",
        position: int | None = None,
        item_ref: str | None = None,
        ttl_hours: int | None = None,
    ) -> int:
        sha, raw = canonical_sha256(payload)
        compressed = zlib.compress(raw, 6)
        now = utcnow()
        if ttl_hours is None:
            ttl_hours = (
                self._settings.historical.on_demand_cache_ttl_hours
                if category == "on_demand_cache"
                else self._settings.historical.raw_buffer_ttl_hours
            )
        expires = now + timedelta(hours=ttl_hours)
        rb = schema.raw_response_buffer
        with self._repo.transaction() as conn:
            res = conn.execute(
                insert(rb).values(
                    sha256=sha,
                    chain=chain,
                    provider_id=provider_id,
                    method=method,
                    position=position,
                    item_ref=item_ref,
                    category=category,
                    size_bytes=len(raw),
                    compressed_bytes=len(compressed),
                    body_zlib=compressed,
                    fetched_at=now,
                    expires_at=expires,
                    promoted_to_sha256=None,
                )
            )
            return int(res.inserted_primary_key[0])

    def get_cached(
        self, chain: str, method: str, item_ref: str, *, category: str = "on_demand_cache"
    ) -> tuple[int, Any] | None:
        rb = schema.raw_response_buffer
        now = utcnow()
        with self._repo.transaction() as conn:
            row = conn.execute(
                select(rb.c.id, rb.c.body_zlib)
                .where(
                    rb.c.chain == chain,
                    rb.c.method == method,
                    rb.c.item_ref == item_ref,
                    rb.c.category == category,
                    rb.c.expires_at > now,
                )
                .order_by(rb.c.id.desc())
                .limit(1)
            ).first()
        if row is None:
            return None
        raw = zlib.decompress(row[1])
        try:
            return int(row[0]), json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return int(row[0]), raw

    def promote_to_evidence(
        self,
        buffer_id: int,
        *,
        kind: str,
        protected: bool = False,
        protection_reason: str | None = None,
    ) -> str | None:
        rb = schema.raw_response_buffer
        with self._repo.transaction() as conn:
            row = conn.execute(
                select(rb.c.chain, rb.c.body_zlib).where(rb.c.id == buffer_id)
            ).first()
        if row is None:
            return None
        raw = zlib.decompress(row[1])
        sha, _ = self._evidence.put_evidence(
            str(row[0]),
            kind,
            raw,
            protected=protected,
            protection_reason=protection_reason,
        )
        with self._repo.transaction() as conn:
            conn.execute(
                update(rb).where(rb.c.id == buffer_id).values(promoted_to_sha256=sha)
            )
        return sha


@dataclass(slots=True)
class BudgetEnforcementResult:
    paused: bool = False
    alert: str | None = None
    evicted_raw_buffer: int = 0
    evicted_on_demand_cache: int = 0
    evicted_evidence: int = 0
    evicted_aggregates: int = 0
    usage_bytes: dict[str, int] = field(default_factory=dict)
    budgets_bytes: dict[str, int] = field(default_factory=dict)
    protected_counts: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "paused": self.paused,
            "alert": self.alert,
            "evicted": {
                "raw_buffer": self.evicted_raw_buffer,
                "on_demand_cache": self.evicted_on_demand_cache,
                "evidence_blobs": self.evicted_evidence,
                "window_aggregates": self.evicted_aggregates,
            },
            "usage_bytes": self.usage_bytes,
            "budgets_bytes": self.budgets_bytes,
            "protected_counts": self.protected_counts,
        }


class StorageBudgetManager:
    """Enforces per-category byte budgets with deterministic eviction and hard protection guards."""

    def __init__(self, repo: Repository, settings: Settings) -> None:
        self._repo = repo
        self._settings = settings

    def budgets(self) -> dict[str, int]:
        h = self._settings.historical
        return {
            "aggregates": int(h.aggregates_budget_bytes),
            "evidence": int(h.evidence_budget_bytes),
            "raw_buffer": int(h.raw_buffer_budget_bytes),
            "on_demand_cache": int(h.on_demand_cache_budget_bytes),
        }

    def measure_usage(self) -> tuple[dict[str, int], dict[str, int]]:
        rb = schema.raw_response_buffer
        eb = schema.evidence_blobs
        agg = schema.historical_window_aggregates
        rp = schema.raw_payloads
        sp = schema.storage_protection

        with self._repo.transaction() as conn:
            raw_buf_bytes = int(
                conn.execute(
                    select(func.coalesce(func.sum(rb.c.compressed_bytes), 0)).where(
                        rb.c.category == "raw_buffer"
                    )
                ).scalar()
                or 0
            )
            on_demand_bytes = int(
                conn.execute(
                    select(func.coalesce(func.sum(rb.c.compressed_bytes), 0)).where(
                        rb.c.category == "on_demand_cache"
                    )
                ).scalar()
                or 0
            )
            evidence_bytes = int(
                conn.execute(
                    select(func.coalesce(func.sum(eb.c.compressed_bytes), 0))
                ).scalar()
                or 0
            )
            agg_rows = int(conn.execute(select(func.count(agg.c.id))).scalar() or 0)
            agg_bytes = agg_rows * 220  # compact row estimate (~220 bytes incl. index)

            legacy_raw_bytes = int(
                conn.execute(
                    select(func.coalesce(func.sum(func.length(rp.c.body_zlib)), 0))
                ).scalar()
                or 0
            )

            prot_evidence = int(
                conn.execute(
                    select(func.count(eb.c.sha256)).where(eb.c.protected.is_(True))
                ).scalar()
                or 0
            )
            prot_markers = int(conn.execute(select(func.count(sp.c.id))).scalar() or 0)

        db_file_bytes = 0
        try:
            url_db = self._repo.engine.url.database
            if url_db and url_db != ":memory:":
                p = Path(url_db)
                if p.exists():
                    db_file_bytes = p.stat().st_size
        except OSError:
            pass

        usage = {
            "aggregates": agg_bytes,
            "evidence": evidence_bytes,
            "raw_buffer": raw_buf_bytes,
            "on_demand_cache": on_demand_bytes,
            "legacy_raw_payloads": legacy_raw_bytes,
            "sqlite_db_bytes": db_file_bytes,
        }
        protected = {
            "evidence_blobs_protected": prot_evidence,
            "storage_protection_markers": prot_markers,
        }
        return usage, protected

    def enforce_budgets(self) -> BudgetEnforcementResult:
        """Evict expired/unprotected items in strict priority order; pause+alert if only protected data remains."""
        budgets = self.budgets()
        res = BudgetEnforcementResult(budgets_bytes=budgets)
        now = utcnow()
        rb = schema.raw_response_buffer
        eb = schema.evidence_blobs
        agg = schema.historical_window_aggregates
        sp = schema.storage_protection

        with self._repo.transaction() as conn:
            # Step 1: Always purge expired raw_buffer rows
            r1 = conn.execute(
                delete(rb).where(rb.c.category == "raw_buffer", rb.c.expires_at <= now)
            )
            res.evicted_raw_buffer += int(r1.rowcount or 0)

            # Step 2: Always purge expired on_demand_cache rows
            r2 = conn.execute(
                delete(rb).where(rb.c.category == "on_demand_cache", rb.c.expires_at <= now)
            )
            res.evicted_on_demand_cache += int(r2.rowcount or 0)

            # Step 3: Trim raw_buffer & on_demand_cache oldest-first if still over budget
            for cat, attr in (
                ("raw_buffer", "evicted_raw_buffer"),
                ("on_demand_cache", "evicted_on_demand_cache"),
            ):
                cap = budgets[cat]
                cur = int(
                    conn.execute(
                        select(func.coalesce(func.sum(rb.c.compressed_bytes), 0)).where(
                            rb.c.category == cat
                        )
                    ).scalar()
                    or 0
                )
                if cur > cap:
                    rows = conn.execute(
                        select(rb.c.id, rb.c.compressed_bytes)
                        .where(rb.c.category == cat)
                        .order_by(rb.c.fetched_at.asc(), rb.c.id.asc())
                    ).fetchall()
                    to_del: list[int] = []
                    for rid, sz in rows:
                        if cur <= cap:
                            break
                        to_del.append(int(rid))
                        cur -= int(sz or 0)
                    if to_del:
                        conn.execute(delete(rb).where(rb.c.id.in_(to_del)))
                        setattr(res, attr, getattr(res, attr) + len(to_del))

            # Step 4: Evidence blobs — evict ONLY unprotected & expired/unreferenced if over budget
            ev_cap = budgets["evidence"]
            ev_cur = int(
                conn.execute(
                    select(func.coalesce(func.sum(eb.c.compressed_bytes), 0))
                ).scalar()
                or 0
            )
            if ev_cur > ev_cap:
                prot_shas = {
                    r[0]
                    for r in conn.execute(
                        select(sp.c.row_key).where(sp.c.table_name == "evidence_blobs")
                    )
                }
                candidates = conn.execute(
                    select(eb.c.sha256, eb.c.compressed_bytes)
                    .where(
                        eb.c.protected.is_(False),
                        (eb.c.expires_at.is_not(None) & (eb.c.expires_at <= now))
                        | (eb.c.ref_count <= 0),
                    )
                    .order_by(eb.c.last_accessed_at.asc())
                ).fetchall()
                to_del_ev: list[str] = []
                for sha, sz in candidates:
                    if ev_cur <= ev_cap:
                        break
                    if sha in prot_shas:
                        continue
                    to_del_ev.append(str(sha))
                    ev_cur -= int(sz or 0)
                if to_del_ev:
                    conn.execute(delete(eb).where(eb.c.sha256.in_(to_del_ev)))
                    res.evicted_evidence += len(to_del_ev)

                # Hard protection guard: if STILL over budget, only protected/referenced evidence remains!
                if ev_cur > ev_cap:
                    res.paused = True
                    res.alert = (
                        f"Evidence storage ({ev_cur} B) exceeds budget ({ev_cap} B) and only "
                        "protected/referenced evidence remains; streaming paused without deleting protected records."
                    )

            # Step 5: Window aggregates — evict ONLY unprotected oldest rows if over budget
            agg_cap = budgets["aggregates"]
            agg_rows = int(conn.execute(select(func.count(agg.c.id))).scalar() or 0)
            agg_cur = agg_rows * 220
            if agg_cur > agg_cap:
                need_drop = max(1, (agg_cur - agg_cap) // 220 + 1)
                prot_ids = {
                    r[0]
                    for r in conn.execute(
                        select(sp.c.row_key).where(
                            sp.c.table_name == "historical_window_aggregates"
                        )
                    )
                }
                cands = conn.execute(
                    select(agg.c.id)
                    .where(agg.c.protected.is_(False))
                    .order_by(agg.c.computed_at.asc(), agg.c.id.asc())
                    .limit(need_drop + len(prot_ids))
                ).fetchall()
                drop_ids = [int(r[0]) for r in cands if str(r[0]) not in prot_ids][:need_drop]
                if drop_ids:
                    conn.execute(delete(agg).where(agg.c.id.in_(drop_ids)))
                    res.evicted_aggregates += len(drop_ids)
                remaining = int(conn.execute(select(func.count(agg.c.id))).scalar() or 0) * 220
                if remaining > agg_cap:
                    res.paused = True
                    res.alert = (
                        (res.alert + " | " if res.alert else "")
                        + f"Aggregates storage ({remaining} B) exceeds budget ({agg_cap} B) with only protected windows remaining."
                    )

            if res.paused and res.alert:
                conn.execute(
                    insert(schema.activity_log).values(
                        event_type="storage.budget_paused_protected",
                        summary=res.alert[:500],
                        created_at=now,
                    )
                )
                log.warning("storage_budget_paused_protected alert=%s", res.alert)

        res.usage_bytes, res.protected_counts = self.measure_usage()
        return res


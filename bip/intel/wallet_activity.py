"""Wallet activity summary: how often a wallet was used, and how long since its last use.

Definitions (plain words):
- ``observed_uses``: the number of distinct transactions, in BIP's stored data for that chain,
  in which the wallet appears. A wallet appears when it is the sender or receiver of a stored
  transaction, a party in a stored transfer, the account or owner in a stored balance change,
  or linked to a transaction in ``wallet_activity``. Transfer transaction ids count even when
  BIP stored the transfer log but not the transaction row itself.
- ``first_used_at`` / ``last_used_at``: the earliest and latest block time of those
  transactions. Times come from the transfer, transaction or balance-change block time, and a
  transfer without its own block time borrows the block time of its transaction. The
  ``wallets.first_observed_at`` / ``last_observed_at`` columns are not used, because they are
  empty for many wallets discovered from Ethereum logs.
- ``use_class``: ``one_time`` (exactly one distinct transaction observed), ``repeat`` (two or
  more), ``none_observed`` (none). "Observed" means seen in what BIP stored for this chain, not
  the wallet's whole life on the chain.

One-time wallets are never deleted. They stay stored, and a later second use turns them into
repeat wallets automatically, because the summary is computed from stored data.

Results are cached in the intel journal database (``intel_wallet_activity``); ``bip.sqlite3`` is
opened read-only and needs no schema change.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from bip.contracts.blockchain import is_evm_chain
from bip.intel.memecoin_tracker import connect_intel, intel_db_path

COVERAGE_NOTE = (
    "Counted only from data BIP stored for this chain. A wallet that looks one-time here may "
    "have been used in transactions BIP did not retrieve."
)
ONE_TIME_NOTE = (
    "One-time means exactly one distinct transaction observed in BIP's stored data on this chain."
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS intel_wallet_activity (
    chain TEXT NOT NULL,
    address TEXT NOT NULL,
    observed_uses INTEGER NOT NULL,
    first_used_at TEXT,
    last_used_at TEXT,
    use_class TEXT NOT NULL,
    computed_at TEXT NOT NULL,
    PRIMARY KEY (chain, address)
);
CREATE INDEX IF NOT EXISTS ix_intel_wallet_activity_class
    ON intel_wallet_activity (chain, use_class);
"""


def norm_addr(chain: str, addr: str | None) -> str:
    a = (addr or "").strip()
    return a.lower() if is_evm_chain(chain) else a


def parse_time(v: Any) -> datetime | None:
    if v is None or v == "":
        return None
    s = str(v).strip()
    if s.isdigit() and len(s) >= 9:
        try:
            return datetime.fromtimestamp(int(s), UTC)
        except (OverflowError, OSError, ValueError):
            return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def iso(dt: datetime | None) -> str | None:
    return None if dt is None else dt.astimezone(UTC).isoformat()


def use_class(uses: int) -> str:
    if uses <= 0:
        return "none_observed"
    return "one_time" if uses == 1 else "repeat"


def ro(path: Path) -> sqlite3.Connection:
    c = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
    c.row_factory = sqlite3.Row
    return c


def tables(c: sqlite3.Connection) -> set[str]:
    return {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def columns(c: sqlite3.Connection, table: str) -> set[str]:
    return {r[1] for r in c.execute(f"PRAGMA table_info({table})")}


class _ChainIndex:
    """Per-chain map of wallet -> {tx_id: block time or None}."""

    def __init__(self) -> None:
        self.uses: dict[str, dict[str, datetime | None]] = defaultdict(dict)
        self.stored_wallets: set[str] = set()

    def add(self, chain: str, address: Any, tx_id: Any, when: datetime | None) -> None:
        if not address or not tx_id:
            return
        txs = self.uses[norm_addr(chain, str(address))]
        key = str(tx_id)
        if key not in txs or (txs[key] is None and when is not None):
            txs[key] = when


def build_chain_index(bip_db: Path, chain: str) -> _ChainIndex:
    idx = _ChainIndex()
    if not Path(bip_db).exists():
        return idx
    c = ro(Path(bip_db))
    try:
        present = tables(c)
        tx_time: dict[str, datetime | None] = {}
        if "transactions" in present:
            bt = "block_time" if "block_time" in columns(c, "transactions") else "NULL"
            for r in c.execute(
                f"SELECT tx_id, from_address, to_address, {bt} FROM transactions "  # noqa: S608
                "WHERE chain=?",
                (chain,),
            ):
                when = parse_time(r[3])
                tx_time[str(r[0])] = when
                idx.add(chain, r[1], r[0], when)
                idx.add(chain, r[2], r[0], when)
        if "transfers" in present:
            bt = "block_time" if "block_time" in columns(c, "transfers") else "NULL"
            for r in c.execute(
                f"SELECT tx_id, from_address, to_address, {bt} FROM transfers "  # noqa: S608
                "WHERE chain=?",
                (chain,),
            ):
                when = parse_time(r[3])
                if when is None:
                    when = tx_time.get(str(r[0]))
                idx.add(chain, r[1], r[0], when)
                idx.add(chain, r[2], r[0], when)
        if "balance_changes" in present:
            bt = "block_time" if "block_time" in columns(c, "balance_changes") else "NULL"
            for r in c.execute(
                f"SELECT tx_id, account, owner, {bt} FROM balance_changes WHERE chain=?",  # noqa: S608
                (chain,),
            ):
                when = parse_time(r[3])
                if when is None:
                    when = tx_time.get(str(r[0]))
                idx.add(chain, r[1], r[0], when)
                idx.add(chain, r[2], r[0], when)
        if "wallet_activity" in present:
            for r in c.execute(
                "SELECT address, tx_id FROM wallet_activity WHERE chain=?", (chain,)
            ):
                idx.add(chain, r[0], r[1], tx_time.get(str(r[1])))
        if "wallets" in present:
            for r in c.execute("SELECT address FROM wallets WHERE chain=?", (chain,)):
                idx.stored_wallets.add(norm_addr(chain, r[0]))
    finally:
        c.close()
    return idx


def summarize(
    chain: str,
    address: str,
    txs: dict[str, datetime | None] | None,
    *,
    now: datetime | None = None,
    stored: bool | None = None,
) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    txs = txs or {}
    times = [t for t in txs.values() if t is not None]
    first = min(times) if times else None
    last = max(times) if times else None
    seconds: float | None = None
    if last is not None:
        seconds = max(0.0, (now - last).total_seconds())
    uses = len(txs)
    out: dict[str, Any] = {
        "chain": chain,
        "address": norm_addr(chain, address),
        "observed_uses": uses,
        "uses_without_block_time": sum(1 for t in txs.values() if t is None),
        "first_used_at": iso(first),
        "last_used_at": iso(last),
        "seconds_since_last_use": None if seconds is None else int(seconds),
        "days_since_last_use": None if seconds is None else round(seconds / 86400.0, 3),
        "use_class": use_class(uses),
        "measured_at": iso(now),
        "time_source": "block_time of stored transactions, transfers and balance changes",
        "evidence_class": "bip_derived",
        "coverage_note": COVERAGE_NOTE,
    }
    if stored is not None:
        out["stored_in_wallets_table"] = stored
    return out


_ACTIVITY_KEYS = (
    "observed_uses",
    "first_used_at",
    "last_used_at",
    "seconds_since_last_use",
    "days_since_last_use",
    "use_class",
)


class WalletActivity:
    def __init__(self, data_root: Path, bip_db: Path) -> None:
        self.data_root = Path(data_root)
        self.bip_db = Path(bip_db)
        self._indexes: dict[str, _ChainIndex] = {}

    def index(self, chain: str) -> _ChainIndex:
        if chain not in self._indexes:
            self._indexes[chain] = build_chain_index(self.bip_db, chain)
        return self._indexes[chain]

    def chains(self) -> list[str]:
        if not self.bip_db.exists():
            return []
        c = ro(self.bip_db)
        try:
            if "wallets" not in tables(c):
                return []
            return [r[0] for r in c.execute("SELECT DISTINCT chain FROM wallets ORDER BY chain")]
        finally:
            c.close()

    def summary(self, chain: str, address: str, *, now: datetime | None = None) -> dict[str, Any]:
        idx = self.index(chain)
        addr = norm_addr(chain, address)
        out = summarize(chain, addr, idx.uses.get(addr), now=now, stored=addr in idx.stored_wallets)
        self._cache([out])
        return out

    def known(self, chain: str, address: str) -> bool:
        idx = self.index(chain)
        addr = norm_addr(chain, address)
        return addr in idx.stored_wallets or addr in idx.uses

    def activity_fields(
        self, chain: str, address: str, *, now: datetime | None = None
    ) -> dict[str, Any]:
        """Compact activity block for attaching to other responses (PnL, whales)."""
        idx = self.index(chain)
        s = summarize(chain, address, idx.uses.get(norm_addr(chain, address)), now=now)
        return {k: s[k] for k in _ACTIVITY_KEYS}

    def class_of(self, chain: str, address: str) -> str:
        return use_class(len(self.index(chain).uses.get(norm_addr(chain, address), {})))

    def repeat_addresses(self, chain: str) -> set[str]:
        return {a for a, txs in self.index(chain).uses.items() if len(txs) >= 2}

    def all_summaries(self, chain: str, *, now: datetime | None = None) -> list[dict[str, Any]]:
        idx = self.index(chain)
        addrs = idx.stored_wallets | set(idx.uses)
        return [
            summarize(chain, a, idx.uses.get(a), now=now, stored=a in idx.stored_wallets)
            for a in addrs
        ]

    def list_activity(
        self,
        *,
        chain: str | None = None,
        min_uses: int | None = None,
        include_one_time: bool = False,
        max_days_since_last_use: float | None = None,
        limit: int = 50,
        offset: int = 0,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        now = now or datetime.now(UTC)
        chains = [chain] if chain else self.chains()
        # Default: repeat wallets only. include_one_time=true lowers the default to 1 use;
        # an explicit min_uses is always respected.
        effective_min = (1 if include_one_time else 2) if min_uses is None else min_uses
        rows: list[dict[str, Any]] = []
        counts = {"one_time": 0, "repeat": 0, "none_observed": 0}
        hidden_one_time = 0
        for ch in chains:
            for s in self.all_summaries(ch, now=now):
                counts[s["use_class"]] = counts.get(s["use_class"], 0) + 1
                if s["observed_uses"] < effective_min:
                    if s["use_class"] == "one_time" and not include_one_time:
                        hidden_one_time += 1
                    continue
                if max_days_since_last_use is not None:
                    d = s["days_since_last_use"]
                    if d is None or d > max_days_since_last_use:
                        continue
                rows.append(s)
        rows.sort(key=lambda s: (s["last_used_at"] or "", s["observed_uses"]), reverse=True)
        page = rows[offset : offset + limit]
        return {
            "chain": chain,
            "min_uses": effective_min,
            "include_one_time": include_one_time,
            "max_days_since_last_use": max_days_since_last_use,
            "total_matching": len(rows),
            "count": len(page),
            "offset": offset,
            "items": page,
            "wallet_counts_by_use_class": counts,
            "one_time_wallets_hidden": hidden_one_time,
            "one_time_rule": ONE_TIME_NOTE,
            "coverage_note": COVERAGE_NOTE,
            "evidence_class": "bip_derived",
        }

    def refresh_cache(self, chains: list[str] | None = None) -> dict[str, Any]:
        now = datetime.now(UTC)
        chains = chains or self.chains()
        total = 0
        by_class: dict[str, int] = defaultdict(int)
        for ch in chains:
            rows = self.all_summaries(ch, now=now)
            self._cache(rows)
            total += len(rows)
            for r in rows:
                by_class[r["use_class"]] += 1
        return {"wallets_cached": total, "by_use_class": dict(by_class), "chains": chains}

    def _cache(self, rows: list[dict[str, Any]]) -> None:
        if not rows:
            return
        try:
            conn = connect_intel(intel_db_path(self.data_root))
        except sqlite3.Error:
            return
        try:
            conn.executescript(_SCHEMA)
            stamp = datetime.now(UTC).isoformat()
            with conn:
                conn.executemany(
                    """INSERT INTO intel_wallet_activity (chain, address, observed_uses,
                        first_used_at, last_used_at, use_class, computed_at)
                    VALUES (?,?,?,?,?,?,?)
                    ON CONFLICT(chain, address) DO UPDATE SET
                        observed_uses=excluded.observed_uses,
                        first_used_at=excluded.first_used_at,
                        last_used_at=excluded.last_used_at,
                        use_class=excluded.use_class,
                        computed_at=excluded.computed_at""",
                    [
                        (
                            r["chain"],
                            r["address"],
                            r["observed_uses"],
                            r["first_used_at"],
                            r["last_used_at"],
                            r["use_class"],
                            stamp,
                        )
                        for r in rows
                    ],
                )
        except sqlite3.Error:
            return
        finally:
            conn.close()

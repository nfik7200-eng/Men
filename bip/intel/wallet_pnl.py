"""Per-wallet Profit & Loss engine for tracked Ethereum and Solana wallets.

Evidence-first rules:
- Flows come only from BIP's stored transfers (plus native value_raw on successful
  transactions that have no native transfer row), ignoring failed transactions.
- Token decimals come from the stored transfer, GeckoTerminal token metadata, or DefiLlama.
  A token whose decimals are unknown is unpriced (its quantity cannot be known).
- Historical USD prices at each flow's hour come from DefiLlama coins.llama.fi historical
  prices; current USD prices come from stored token_prices (native), the memecoin tracker,
  GeckoTerminal, or DefiLlama current prices. Missing prices are never invented: the token is
  reported as unpriced and excluded from USD totals.
- Accounting is FIFO per (wallet, token). Inflows open lots; outflows close the oldest lots.
  Lots or disposals whose price is unknown stay unpriced and are counted, not valued.

Results are compact cached snapshots in the intel journal database
(<data_root>/intel/intel_journal.sqlite3); bip.sqlite3 is only read. Snapshots are capped at
MAX_SNAPSHOTS rows and pruned after SNAPSHOT_TTL_DAYS days. The historical price cache keeps
only prices for tokens that appear in stored transfers, capped at MAX_PRICE_CACHE rows.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections import defaultdict, deque
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from bip.contracts.blockchain import is_evm_chain
from bip.intel.memecoin_tracker import connect_intel, fetch_json, intel_db_path, norm_addr

MAX_SNAPSHOTS = 1000
SNAPSHOT_TTL_DAYS = 7
MAX_PRICE_CACHE = 20_000
LEADERBOARD_MAX_WALLETS = 150
MAX_HISTORICAL_REQUESTS = 80
NATIVE = "native"

_pnl_lock = threading.Lock()

_SCHEMA = """
CREATE TABLE IF NOT EXISTS intel_wallet_pnl (
    chain TEXT NOT NULL,
    address TEXT NOT NULL,
    computed_at TEXT NOT NULL,
    realized_pnl_usd REAL,
    unrealized_pnl_usd REAL,
    total_pnl_usd REAL,
    total_cost_basis_usd REAL,
    total_proceeds_usd REAL,
    roi_pct REAL,
    win_rate_pct REAL,
    winning_tokens INTEGER NOT NULL DEFAULT 0,
    losing_tokens INTEGER NOT NULL DEFAULT 0,
    priced_tokens_count INTEGER NOT NULL DEFAULT 0,
    unpriced_tokens_count INTEGER NOT NULL DEFAULT 0,
    total_trades INTEGER NOT NULL DEFAULT 0,
    memecoin_pnl_usd REAL,
    summary_json TEXT NOT NULL DEFAULT '{}',
    PRIMARY KEY (chain, address)
);
CREATE TABLE IF NOT EXISTS intel_price_history (
    chain TEXT NOT NULL,
    token TEXT NOT NULL,
    hour_ts INTEGER NOT NULL,
    price_usd REAL,
    decimals INTEGER,
    symbol TEXT,
    source TEXT NOT NULL,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (chain, token, hour_ts)
);
CREATE TABLE IF NOT EXISTS intel_token_meta (
    chain TEXT NOT NULL,
    token TEXT NOT NULL,
    decimals INTEGER,
    symbol TEXT,
    price_usd REAL,
    price_source TEXT,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (chain, token)
);
"""


def _connect(path: Path) -> sqlite3.Connection:
    conn = connect_intel(path)
    conn.executescript(_SCHEMA)
    return conn


def _ro(path: Path) -> sqlite3.Connection:
    c = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
    c.row_factory = sqlite3.Row
    return c


def _parse_time(v: Any) -> datetime | None:
    if not v:
        return None
    try:
        dt = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _hour(dt: datetime) -> int:
    return int(dt.timestamp() // 3600 * 3600)


NATIVE_PRICE_IDS = {"bnb": "coingecko:binancecoin"}
"""CoinGecko price id of the native coin where it is not ETH (ETH, Base and Arbitrum use ETH)."""
NATIVE_SYMBOLS = {"bnb": "BNB"}
GECKOTERMINAL_NETWORKS = {
    "ethereum": "eth",
    "solana": "solana",
    "base": "base",
    "arbitrum": "arbitrum",
    "bnb": "bsc",
}
"""BIP chain -> GeckoTerminal network id."""


def _llama_id(chain: str, token: str) -> str:
    if token == NATIVE:
        if is_evm_chain(chain):
            return NATIVE_PRICE_IDS.get(chain, "coingecko:ethereum")
        return "coingecko:solana"
    return f"{chain}:{token}"


def _to_float(v: Any) -> float | None:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x and abs(x) != float("inf") else None


def _round(x: float | None, n: int = 4) -> float | None:
    return None if x is None else round(x, n)


class PriceBook:
    """Current and historical USD prices with a compact persistent cache."""

    def __init__(
        self,
        intel: sqlite3.Connection,
        bip_db: Path,
        fetcher: Callable[[str], Any] | None = None,
        *,
        allow_network: bool = True,
    ) -> None:
        self.intel = intel
        self.bip_db = bip_db
        self.fetch = fetcher or fetch_json
        self.allow_network = allow_network
        self.requests = 0
        self.errors: list[str] = []
        self._current: dict[tuple[str, str], tuple[float | None, int | None, str | None, str]] = {}

    def _get(self, url: str) -> Any:
        if not self.allow_network:
            return None
        self.requests += 1
        try:
            return self.fetch(url)
        except Exception as exc:  # noqa: BLE001 - recorded per request
            self.errors.append(f"{url.split('?')[0][:80]}: {type(exc).__name__}")
            return None

    def load_current(self, tokens: dict[str, set[str]]) -> None:
        now = datetime.now(UTC)
        fresh_cut = (now - timedelta(minutes=30)).isoformat()
        for chain, toks in tokens.items():
            for t in toks:
                row = self.intel.execute(
                    "SELECT decimals, symbol, price_usd, price_source, fetched_at FROM "
                    "intel_token_meta "
                    "WHERE chain=? AND token=?",
                    (chain, t),
                ).fetchone()
                if row is not None and row["fetched_at"] >= fresh_cut:
                    self._current[(chain, t)] = (
                        row["price_usd"],
                        row["decimals"],
                        row["symbol"],
                        row["price_source"] or "",
                    )
        try:
            c = _ro(self.bip_db)
            try:
                for r in c.execute(
                    "SELECT chain, price FROM token_prices WHERE asset='native' "
                    "AND currency='usd' ORDER BY fetched_at"
                ):
                    p = _to_float(r["price"])
                    if p is not None:
                        self._current[(r["chain"], NATIVE)] = (
                            p,
                            18 if is_evm_chain(r["chain"]) else 9,
                            NATIVE_SYMBOLS.get(
                                r["chain"],
                                "ETH" if is_evm_chain(r["chain"]) else "SOL",
                            ),
                            "bip_token_prices",
                        )
            finally:
                c.close()
        except sqlite3.Error:
            pass
        try:
            for r in self.intel.execute(
                "SELECT chain, token_address, price_usd, symbol FROM intel_memecoins "
                "WHERE price_usd IS NOT NULL"
            ):
                key = (r["chain"], r["token_address"])
                prev = self._current.get(key)
                if prev is None or prev[0] is None:
                    self._current[key] = (
                        r["price_usd"],
                        prev[1] if prev else None,
                        r["symbol"],
                        "memecoin_tracker",
                    )
        except sqlite3.Error:
            pass

        for chain, toks in tokens.items():
            missing = [
                t
                for t in toks
                if t != NATIVE
                and (
                    (chain, t) not in self._current
                    or self._current[(chain, t)][0] is None
                    or self._current[(chain, t)][1] is None
                )
            ]
            net = GECKOTERMINAL_NETWORKS.get(chain, "eth" if is_evm_chain(chain) else "solana")
            for i in range(0, len(missing), 30):
                chunk = missing[i : i + 30]
                data = self._get(
                    f"https://api.geckoterminal.com/api/v2/networks/{net}/tokens/multi/"
                    + ",".join(chunk)
                )
                items = data.get("data", []) if isinstance(data, dict) else []
                for item in items:
                    a = item.get("attributes") or {}
                    addr = norm_addr(chain, a.get("address"))
                    if not addr:
                        continue
                    prev = self._current.get((chain, addr))
                    prev_price = prev[0] if prev else None
                    price = prev_price if prev_price is not None else _to_float(a.get("price_usd"))
                    dec = a.get("decimals")
                    self._current[(chain, addr)] = (
                        price,
                        int(dec) if isinstance(dec, int) else (prev[1] if prev else None),
                        a.get("symbol") or (prev[2] if prev else None),
                        prev[3] if prev_price is not None and prev else "geckoterminal",
                    )
        ids: list[tuple[str, str]] = []
        for chain, toks in tokens.items():
            for t in toks:
                cur = self._current.get((chain, t))
                if cur is None or cur[0] is None or cur[1] is None:
                    ids.append((chain, t))
        for i in range(0, len(ids), 40):
            chunk = ids[i : i + 40]
            data = self._get(
                "https://coins.llama.fi/prices/current/"
                + ",".join(_llama_id(c, t) for c, t in chunk)
            )
            coins = data.get("coins", {}) if isinstance(data, dict) else {}
            lower = {k.lower(): v for k, v in coins.items()}
            for chain, t in chunk:
                info = lower.get(_llama_id(chain, t).lower())
                if not info:
                    continue
                prev = self._current.get((chain, t))
                price = _to_float(info.get("price"))
                dec = info.get("decimals")
                prev_price = prev[0] if prev else None
                self._current[(chain, t)] = (
                    prev_price if prev_price is not None else price,
                    prev[1]
                    if prev and prev[1] is not None
                    else (int(dec) if isinstance(dec, int) else None),
                    (prev[2] if prev else None) or info.get("symbol"),
                    prev[3] if prev_price is not None and prev else "defillama",
                )
        now_iso = now.isoformat()
        with self.intel:
            for chain, toks in tokens.items():
                for t in toks:
                    cur = self._current.get((chain, t))
                    if cur is None:
                        continue
                    price, dec, sym, src = cur
                    self.intel.execute(
                        "INSERT INTO intel_token_meta (chain, token, decimals, symbol, price_usd, "
                        "price_source, fetched_at) VALUES (?,?,?,?,?,?,?) "
                        "ON CONFLICT(chain, token) DO UPDATE SET "
                        "decimals=COALESCE(excluded.decimals, decimals), "
                        "symbol=COALESCE(excluded.symbol, symbol), "
                        "price_usd=excluded.price_usd, price_source=excluded.price_source, "
                        "fetched_at=excluded.fetched_at",
                        (chain, t, dec, sym, price, src, now_iso),
                    )

    def current(self, chain: str, token: str) -> tuple[float | None, int | None, str | None]:
        cur = self._current.get((chain, token))
        if cur is not None:
            return cur[0], cur[1], cur[2]
        row = self.intel.execute(
            "SELECT price_usd, decimals, symbol FROM intel_token_meta WHERE chain=? AND token=?",
            (chain, token),
        ).fetchone()
        if row is None:
            return None, None, None
        return row["price_usd"], row["decimals"], row["symbol"]

    def load_history(self, needed: dict[int, set[tuple[str, str]]]) -> None:
        for hour in sorted(needed, reverse=True):
            want = []
            for chain, t in sorted(needed[hour]):
                row = self.intel.execute(
                    "SELECT 1 FROM intel_price_history WHERE chain=? AND token=? AND hour_ts=?",
                    (chain, t, hour),
                ).fetchone()
                if row is None:
                    want.append((chain, t))
            if not want or not self.allow_network:
                continue
            for i in range(0, len(want), 40):
                if self.requests >= MAX_HISTORICAL_REQUESTS:
                    self.errors.append("historical price request budget reached")
                    return
                chunk = want[i : i + 40]
                data = self._get(
                    f"https://coins.llama.fi/prices/historical/{hour}/"
                    + ",".join(_llama_id(c, t) for c, t in chunk)
                )
                coins = data.get("coins", {}) if isinstance(data, dict) else {}
                lower = {k.lower(): v for k, v in coins.items()}
                now_iso = datetime.now(UTC).isoformat()
                with self.intel:
                    for chain, t in chunk:
                        info = lower.get(_llama_id(chain, t).lower())
                        price = _to_float(info.get("price")) if info else None
                        ts = info.get("timestamp") if info else None
                        if (
                            price is not None
                            and isinstance(ts, (int, float))
                            and abs(ts - hour) > 6 * 3600
                        ):
                            price = None
                        dec = info.get("decimals") if info else None
                        self.intel.execute(
                            "INSERT OR REPLACE INTO intel_price_history (chain, token, hour_ts, "
                            "price_usd, decimals, symbol, source, fetched_at) VALUES "
                            "(?,?,?,?,?,?,?,?)",
                            (
                                chain,
                                t,
                                hour,
                                price,
                                int(dec) if isinstance(dec, int) else None,
                                info.get("symbol") if info else None,
                                "defillama" if price is not None else "defillama_unavailable",
                                now_iso,
                            ),
                        )

    def historical(self, chain: str, token: str, hour: int) -> tuple[float | None, int | None]:
        row = self.intel.execute(
            "SELECT price_usd, decimals FROM intel_price_history WHERE chain=? AND token=? AND "
            "hour_ts=?",
            (chain, token, hour),
        ).fetchone()
        if row is None:
            return None, None
        return row["price_usd"], row["decimals"]

    def cached_decimals(self, chain: str, token: str) -> int | None:
        row = self.intel.execute(
            "SELECT decimals FROM intel_price_history WHERE chain=? AND token=? "
            "AND decimals IS NOT NULL LIMIT 1",
            (chain, token),
        ).fetchone()
        return row["decimals"] if row else None

    def prune(self) -> None:
        with self.intel:
            self.intel.execute(
                "DELETE FROM intel_price_history WHERE rowid IN (SELECT rowid FROM "
                "intel_price_history "
                "ORDER BY fetched_at DESC LIMIT -1 OFFSET ?)",
                (MAX_PRICE_CACHE,),
            )


def load_wallet_flows(bip_db: Path, chain: str, address: str) -> list[dict[str, Any]]:
    """Chronological flows for one wallet: token, direction, raw amount, decimals, time."""
    addr = norm_addr(chain, address)
    flows: list[dict[str, Any]] = []
    c = _ro(bip_db)
    try:
        failed = {
            r[0]
            for r in c.execute(
                "SELECT tx_id FROM transactions WHERE chain=? AND status='failed'", (chain,)
            )
        }
        native_tx_rows: set[str] = set()
        rows = c.execute(
            "SELECT tx_id, standard, token, from_address, to_address, amount_raw, decimals, "
            "block_time "
            "FROM transfers WHERE chain=? AND (from_address=? OR to_address=?)",
            (chain, addr, addr),
        ).fetchall()
        for r in rows:
            if r["tx_id"] in failed or r["from_address"] == r["to_address"]:
                continue
            token = (
                NATIVE
                if r["standard"] == "native" or not r["token"]
                else norm_addr(chain, r["token"])
            )
            if token == NATIVE:
                native_tx_rows.add(r["tx_id"])
            flows.append(
                {
                    "tx_id": r["tx_id"],
                    "token": token,
                    "direction": "in" if r["to_address"] == addr else "out",
                    "amount_raw": r["amount_raw"],
                    "decimals": r["decimals"],
                    "time": r["block_time"],
                }
            )
        for r in c.execute(
            "SELECT tx_id, from_address, to_address, value_raw, block_time, status FROM "
            "transactions "
            "WHERE chain=? AND (from_address=? OR to_address=?) AND value_raw IS NOT NULL",
            (chain, addr, addr),
        ):
            if r["status"] == "failed" or r["tx_id"] in native_tx_rows:
                continue
            if r["from_address"] == r["to_address"]:
                continue
            try:
                if int(r["value_raw"]) <= 0:
                    continue
            except (TypeError, ValueError):
                continue
            flows.append(
                {
                    "tx_id": r["tx_id"],
                    "token": NATIVE,
                    "direction": "in" if r["to_address"] == addr else "out",
                    "amount_raw": r["value_raw"],
                    "decimals": 18 if is_evm_chain(chain) else 9,
                    "time": r["block_time"],
                }
            )
    finally:
        c.close()
    flows.sort(key=lambda f: (f["time"] or "", f["tx_id"] or ""))
    return flows


def compute_pnl_from_flows(
    chain: str,
    address: str,
    flows: list[dict[str, Any]],
    prices: PriceBook,
    memecoins: set[str],
) -> dict[str, Any]:
    by_token: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for f in flows:
        by_token[f["token"]].append(f)

    positions: list[dict[str, Any]] = []
    for token, tflows in by_token.items():
        _, meta_dec, symbol = prices.current(chain, token)
        lots: deque[list[Any]] = deque()  # [qty_remaining, unit_cost or None]
        realized = 0.0
        realized_known = False
        acquired_cost = 0.0
        proceeds = 0.0
        qty_in = qty_out = 0.0
        unpriced_flows = 0
        unknown_cost_disposals = 0
        decimals_known = True
        for f in tflows:
            dec = f["decimals"]
            if dec is None:
                dec = meta_dec if meta_dec is not None else prices.cached_decimals(chain, token)
            if dec is None:
                decimals_known = False
                unpriced_flows += 1
                continue
            try:
                qty = int(f["amount_raw"]) / (10 ** int(dec))
            except (TypeError, ValueError):
                unpriced_flows += 1
                continue
            dt = _parse_time(f["time"])
            hp = prices.historical(chain, token, _hour(dt))[0] if dt is not None else None
            if hp is None:
                unpriced_flows += 1
            if f["direction"] == "in":
                qty_in += qty
                lots.append([qty, hp])
                if hp is not None:
                    acquired_cost += qty * hp
                continue
            qty_out += qty
            remaining = qty
            while remaining > 1e-18 and lots:
                lot = lots[0]
                take = min(remaining, lot[0])
                if hp is not None and lot[1] is not None:
                    realized += take * (hp - lot[1])
                    realized_known = True
                else:
                    unknown_cost_disposals += 1
                if hp is not None:
                    proceeds += take * hp
                lot[0] -= take
                remaining -= take
                if lot[0] <= 1e-18:
                    lots.popleft()
            if remaining > 1e-18:
                # Outflow beyond observed inflows: acquisition cost is not in stored history.
                unknown_cost_disposals += 1
                if hp is not None:
                    proceeds += remaining * hp
        held = sum(lot[0] for lot in lots)
        cur_price, _, _ = prices.current(chain, token)
        unrealized: float | None = None
        if held > 1e-18 and cur_price is not None:
            valued = [lot[0] * (cur_price - lot[1]) for lot in lots if lot[1] is not None]
            unrealized = sum(valued) if valued else None
        priced = decimals_known and (realized_known or unrealized is not None)
        native_symbol = NATIVE_SYMBOLS.get(chain, "ETH" if is_evm_chain(chain) else "SOL")
        positions.append(
            {
                "token": token,
                "symbol": symbol or (native_symbol if token == NATIVE else None),
                "status": "priced" if priced else "unpriced",
                "flows": len(tflows),
                "qty_in": qty_in,
                "qty_out": qty_out,
                "qty_held": held,
                "current_price_usd": cur_price,
                "realized_pnl_usd": _round(realized) if realized_known else None,
                "unrealized_pnl_usd": _round(unrealized),
                "cost_basis_usd": _round(acquired_cost),
                "proceeds_usd": _round(proceeds),
                "unpriced_flows": unpriced_flows,
                "unknown_cost_disposals": unknown_cost_disposals,
                "decimals_known": decimals_known,
                "is_memecoin": token in memecoins,
            }
        )

    priced_pos = [p for p in positions if p["status"] == "priced"]
    unpriced_pos = [p for p in positions if p["status"] != "priced"]
    realized_total = sum(p["realized_pnl_usd"] or 0.0 for p in priced_pos)
    unreal_total = sum(p["unrealized_pnl_usd"] or 0.0 for p in priced_pos)
    cost_total = sum(p["cost_basis_usd"] or 0.0 for p in priced_pos)
    proceeds_total = sum(p["proceeds_usd"] or 0.0 for p in priced_pos)

    def token_pnl(p: dict[str, Any]) -> float:
        return (p["realized_pnl_usd"] or 0.0) + (p["unrealized_pnl_usd"] or 0.0)

    winners = [p for p in priced_pos if token_pnl(p) > 0]
    losers = [p for p in priced_pos if token_pnl(p) < 0]
    decided = len(winners) + len(losers)
    meme = [p for p in priced_pos if p["is_memecoin"]]
    ranked = sorted(priced_pos, key=token_pnl, reverse=True)
    total = realized_total + unreal_total
    return {
        "chain": chain,
        "address": address,
        "realized_pnl_usd": _round(realized_total),
        "unrealized_pnl_usd": _round(unreal_total),
        "total_pnl_usd": _round(total),
        "total_cost_basis_usd": _round(cost_total),
        "total_proceeds_usd": _round(proceeds_total),
        "roi_pct": _round(total / cost_total * 100.0, 2) if cost_total > 0 else None,
        "win_rate_pct": _round(len(winners) / decided * 100.0, 2) if decided else None,
        "winning_tokens": len(winners),
        "losing_tokens": len(losers),
        "priced_tokens_count": len(priced_pos),
        "unpriced_tokens_count": len(unpriced_pos),
        "total_trades": len(flows),
        "memecoin_pnl_usd": _round(sum(token_pnl(p) for p in meme)) if meme else None,
        "top_winners": [_pos_view(p, token_pnl(p)) for p in ranked[:5] if token_pnl(p) > 0],
        "top_losers": [_pos_view(p, token_pnl(p)) for p in ranked[::-1][:5] if token_pnl(p) < 0],
        "unpriced_tokens": [p["token"] for p in unpriced_pos][:20],
        "positions": positions,
        "accounting": "fifo",
        "notes": [
            "Inflows/outflows are observed transfers; a transfer is not proven to be a DEX "
            "buy/sell.",
            "Tokens without a real historical or current USD price are unpriced and excluded from "
            "USD totals.",
        ],
    }


def _pos_view(p: dict[str, Any], pnl: float) -> dict[str, Any]:
    return {
        "token": p["token"],
        "symbol": p["symbol"],
        "pnl_usd": _round(pnl),
        "realized_pnl_usd": p["realized_pnl_usd"],
        "unrealized_pnl_usd": p["unrealized_pnl_usd"],
        "is_memecoin": p["is_memecoin"],
    }


class WalletPnlEngine:
    def __init__(
        self,
        data_root: Path,
        bip_db: Path,
        fetcher: Callable[[str], Any] | None = None,
        *,
        allow_network: bool = True,
    ) -> None:
        self.data_root = Path(data_root)
        self.bip_db = Path(bip_db)
        self.fetcher = fetcher
        self.allow_network = allow_network

    def _memecoins(self, intel: sqlite3.Connection, chain: str) -> set[str]:
        try:
            return {
                r[0]
                for r in intel.execute(
                    "SELECT token_address FROM intel_memecoins WHERE chain=?", (chain,)
                )
            }
        except sqlite3.Error:
            return set()

    def wallet_exists(self, chain: str, address: str) -> bool:
        c = _ro(self.bip_db)
        try:
            addr = norm_addr(chain, address)
            if c.execute(
                "SELECT 1 FROM wallets WHERE chain=? AND address=?", (chain, addr)
            ).fetchone():
                return True
            return bool(
                c.execute(
                    "SELECT 1 FROM transfers WHERE chain=? AND (from_address=? OR to_address=?) "
                    "LIMIT 1",
                    (chain, addr, addr),
                ).fetchone()
            )
        finally:
            c.close()

    def _prepare_prices(
        self,
        intel: sqlite3.Connection,
        flows_by_wallet: dict[tuple[str, str], list[dict[str, Any]]],
    ) -> PriceBook:
        pb = PriceBook(intel, self.bip_db, self.fetcher, allow_network=self.allow_network)
        tokens: dict[str, set[str]] = defaultdict(set)
        needed: dict[int, set[tuple[str, str]]] = defaultdict(set)
        for (chain, _), flows in flows_by_wallet.items():
            for f in flows:
                tokens[chain].add(f["token"])
                dt = _parse_time(f["time"])
                if dt is not None:
                    needed[_hour(dt)].add((chain, f["token"]))
        pb.load_history(needed)
        pb.load_current(tokens)
        return pb

    def compute_wallet(self, chain: str, address: str, *, persist: bool = True) -> dict[str, Any]:
        addr = norm_addr(chain, address)
        flows = load_wallet_flows(self.bip_db, chain, addr)
        intel = _connect(intel_db_path(self.data_root))
        try:
            pb = self._prepare_prices(intel, {(chain, addr): flows})
            result = compute_pnl_from_flows(chain, addr, flows, pb, self._memecoins(intel, chain))
            result["price_requests"] = pb.requests
            result["price_errors"] = pb.errors[:10]
            result["computed_at"] = datetime.now(UTC).isoformat()
            result.update(self._activity(chain, addr))
            if persist:
                self._save(intel, result)
            pb.prune()
        finally:
            intel.close()
        return result

    def _activity(self, chain: str, address: str) -> dict[str, Any]:
        from bip.intel.wallet_activity import WalletActivity

        fields = WalletActivity(self.data_root, self.bip_db).activity_fields(chain, address)
        return {
            "activity": fields,
            "evidence_class": "bip_derived",
        }

    def _save(self, intel: sqlite3.Connection, r: dict[str, Any]) -> None:
        summary = {
            "top_winners": r["top_winners"],
            "top_losers": r["top_losers"],
            "unpriced_tokens": r["unpriced_tokens"],
        }
        with intel:
            intel.execute(
                """INSERT INTO intel_wallet_pnl (chain, address, computed_at, realized_pnl_usd,
                unrealized_pnl_usd, total_pnl_usd, total_cost_basis_usd, total_proceeds_usd,
                    roi_pct,
                win_rate_pct, winning_tokens, losing_tokens, priced_tokens_count,
                    unpriced_tokens_count,
                total_trades, memecoin_pnl_usd,
                    summary_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(chain, address) DO UPDATE SET computed_at=excluded.computed_at,
                realized_pnl_usd=excluded.realized_pnl_usd,
                    unrealized_pnl_usd=excluded.unrealized_pnl_usd,
                total_pnl_usd=excluded.total_pnl_usd,
                    total_cost_basis_usd=excluded.total_cost_basis_usd,
                total_proceeds_usd=excluded.total_proceeds_usd, roi_pct=excluded.roi_pct,
                win_rate_pct=excluded.win_rate_pct, winning_tokens=excluded.winning_tokens,
                losing_tokens=excluded.losing_tokens,
                    priced_tokens_count=excluded.priced_tokens_count,
                unpriced_tokens_count=excluded.unpriced_tokens_count,
                    total_trades=excluded.total_trades,
                memecoin_pnl_usd=excluded.memecoin_pnl_usd, summary_json=excluded.summary_json""",
                (
                    r["chain"],
                    r["address"],
                    r["computed_at"],
                    r["realized_pnl_usd"],
                    r["unrealized_pnl_usd"],
                    r["total_pnl_usd"],
                    r["total_cost_basis_usd"],
                    r["total_proceeds_usd"],
                    r["roi_pct"],
                    r["win_rate_pct"],
                    r["winning_tokens"],
                    r["losing_tokens"],
                    r["priced_tokens_count"],
                    r["unpriced_tokens_count"],
                    r["total_trades"],
                    r["memecoin_pnl_usd"],
                    json.dumps(summary, separators=(",", ":")),
                ),
            )
            self._prune_snapshots(intel)

    @staticmethod
    def _prune_snapshots(intel: sqlite3.Connection) -> None:
        cutoff = (datetime.now(UTC) - timedelta(days=SNAPSHOT_TTL_DAYS)).isoformat()
        intel.execute("DELETE FROM intel_wallet_pnl WHERE computed_at < ?", (cutoff,))
        intel.execute(
            "DELETE FROM intel_wallet_pnl WHERE rowid IN (SELECT rowid FROM intel_wallet_pnl "
            "ORDER BY computed_at DESC LIMIT -1 OFFSET ?)",
            (MAX_SNAPSHOTS,),
        )

    def candidate_wallets(
        self, chain: str | None, min_trades: int, limit: int
    ) -> list[tuple[str, str, int]]:
        c = _ro(self.bip_db)
        try:
            sql = (
                "WITH p AS (SELECT chain, from_address a FROM transfers WHERE from_address IS NOT "
                "NULL "
                "UNION ALL SELECT chain, to_address FROM transfers WHERE to_address IS NOT NULL) "
                "SELECT p.chain, p.a, COUNT(*) n FROM p "
                "JOIN wallets w ON w.chain=p.chain AND w.address=p.a "
            )
            params: list[Any] = []
            if chain:
                sql += "WHERE p.chain=? "
                params.append(chain)
            sql += "GROUP BY p.chain, p.a HAVING n >= ? ORDER BY n DESC LIMIT ?"
            params += [max(1, min_trades), limit]
            return [(r[0], r[1], r[2]) for r in c.execute(sql, params)]
        finally:
            c.close()

    def refresh_leaderboard(
        self, *, chain: str | None = None, max_wallets: int = LEADERBOARD_MAX_WALLETS
    ) -> dict[str, Any]:
        if not _pnl_lock.acquire(blocking=False):
            return {"status": "skipped_already_running"}
        try:
            started = time.monotonic()
            cap = min(max_wallets, LEADERBOARD_MAX_WALLETS)
            if chain:
                cands = self.candidate_wallets(chain, 2, cap)
            else:
                # Share the budget across chains so high-activity Ethereum wallets do not crowd
                # out Solana wallets.
                half = cap // 2
                eth = self.candidate_wallets("ethereum", 2, cap)
                sol = self.candidate_wallets("solana", 2, cap)
                take_sol = min(len(sol), max(half, cap - len(eth)))
                take_eth = min(len(eth), cap - take_sol)
                cands = eth[:take_eth] + sol[:take_sol]
            flows_by_wallet = {(ch, a): load_wallet_flows(self.bip_db, ch, a) for ch, a, _ in cands}
            intel = _connect(intel_db_path(self.data_root))
            computed = 0
            try:
                pb = self._prepare_prices(intel, flows_by_wallet)
                memes = {ch: self._memecoins(intel, ch) for ch in {c for c, _ in flows_by_wallet}}
                now_iso = datetime.now(UTC).isoformat()
                for (ch, a), flows in flows_by_wallet.items():
                    res = compute_pnl_from_flows(ch, a, flows, pb, memes.get(ch, set()))
                    res["computed_at"] = now_iso
                    self._save(intel, res)
                    computed += 1
                pb.prune()
                reqs, errs = pb.requests, pb.errors[:10]
            finally:
                intel.close()
            return {
                "status": "ok",
                "wallets_computed": computed,
                "price_requests": reqs,
                "price_errors": errs,
                "elapsed_s": round(time.monotonic() - started, 2),
            }
        finally:
            _pnl_lock.release()

    def leaderboard(
        self,
        *,
        chain: str | None = None,
        min_trades: int = 1,
        limit: int = 20,
        order: str = "top",
        include_one_time: bool = False,
    ) -> dict[str, Any]:
        from bip.intel.wallet_activity import WalletActivity

        intel = _connect(intel_db_path(self.data_root))
        try:
            sql = (
                "SELECT * FROM intel_wallet_pnl WHERE total_trades >= ? AND priced_tokens_count > 0"
            )
            params: list[Any] = [min_trades]
            if chain:
                sql += " AND chain=?"
                params.append(chain)
            sql += " ORDER BY total_pnl_usd " + ("ASC" if order == "worst" else "DESC")
            rows = []
            for r in intel.execute(sql, params):
                d = dict(r)
                d.update(json.loads(d.pop("summary_json") or "{}"))
                rows.append(d)
            activity = WalletActivity(self.data_root, self.bip_db)
            kept = []
            hidden_one_time = 0
            for d in rows:
                d["activity"] = activity.activity_fields(d["chain"], d["address"])
                d["evidence_class"] = "bip_derived"
                if not include_one_time and d["activity"]["use_class"] != "repeat":
                    if d["activity"]["use_class"] == "one_time":
                        hidden_one_time += 1
                    continue
                kept.append(d)
            rows = kept[:limit]
            total = intel.execute("SELECT COUNT(*) FROM intel_wallet_pnl").fetchone()[0]
            last = intel.execute("SELECT MAX(computed_at) FROM intel_wallet_pnl").fetchone()[0]
            unpriced_only = intel.execute(
                "SELECT COUNT(*) FROM intel_wallet_pnl WHERE priced_tokens_count = 0"
            ).fetchone()[0]
        finally:
            intel.close()
        return {
            "order": order,
            "chain": chain,
            "min_trades": min_trades,
            "snapshots": total,
            "wallets_without_priced_tokens": unpriced_only,
            "last_computed_at": last,
            "count": len(rows),
            "items": rows,
            "include_one_time": include_one_time,
            "one_time_wallets_hidden": hidden_one_time,
            "one_time_rule": (
                "One-time wallets (exactly one distinct transaction observed in BIP's stored "
                "data on that chain) are hidden by default. They stay stored."
            ),
            "retention": {"max_snapshots": MAX_SNAPSHOTS, "ttl_days": SNAPSHOT_TTL_DAYS},
        }

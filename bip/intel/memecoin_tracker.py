"""New memecoin tracker for Solana and Ethereum (lean, bounded storage).

Sources (free, no API key; verified to answer 200 from the VPS):
- GeckoTerminal /api/v2/networks/{solana|eth}/new_pools and .../trending_pools
- DexScreener /token-profiles/latest/v1 and /token-boosts/latest/v1 (token addresses only;
  market data is then resolved through /latest/dex/tokens/{addresses})
- BIP's own solana_discoveries (recently initialized SPL mints), resolved through DexScreener

Only compact normalized rows are stored (never raw API payloads) in the separate intel journal
database (<data_root>/intel/intel_journal.sqlite3), so bip.sqlite3 needs no schema change.
Retention is bounded: at most MAX_MEMECOINS rows, and entries not seen for STALE_DAYS days
are pruned.
"""

from __future__ import annotations

import json
import math
import sqlite3
import threading
import time
import urllib.request
from collections.abc import Callable, Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from bip.contracts.blockchain import is_evm_chain

MAX_MEMECOINS = 500
STALE_DAYS = 14
CHAINS = ("solana", "ethereum")
USER_AGENT = "BIP-FreeData/1.0 (+local-research; polite-cache)"

_MAJORS = {
    "solana": {
        "So11111111111111111111111111111111111111112",
        "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v",
        "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB",
    },
    "ethereum": {
        "0xc02aaa39b223fe8d0a0e5c4f27ead9083c756cc2",
        "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48",
        "0xdac17f958d2ee523a2206206994597c13d831ec7",
        "0x6b175474e89094c44da98b954eedeac495271d0f",
    },
}

JsonFetcher = Callable[[str], Any]

_refresh_lock = threading.Lock()


def intel_db_path(data_root: Path) -> Path:
    return Path(data_root) / "intel" / "intel_journal.sqlite3"


def operational_db_path(settings: Any) -> Path:
    return Path(settings.resolved_data_root) / "operational" / settings.database.filename


def fetch_json(url: str, timeout: float = 15.0) -> Any:
    req = urllib.request.Request(  # noqa: S310
        url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"}
    )
    if not url.startswith("https://"):
        raise ValueError("only https URLs are fetched")
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
        return json.loads(resp.read().decode("utf-8"))


def norm_addr(chain: str, addr: str | None) -> str:
    a = (addr or "").strip()
    return a.lower() if is_evm_chain(chain) else a


def _f(v: Any) -> float | None:
    if v is None or v == "":
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _i(v: Any) -> int | None:
    x = _f(v)
    return int(x) if x is not None else None


def _iso(v: Any) -> str | None:
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return datetime.fromtimestamp(v / 1000.0, UTC).isoformat()
    try:
        dt = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).isoformat()


def utcnow() -> datetime:
    return datetime.now(UTC)


def from_gecko_pool(chain: str, item: dict[str, Any], source: str) -> dict[str, Any] | None:
    attrs = item.get("attributes") or {}
    rel = item.get("relationships") or {}
    base_id = (((rel.get("base_token") or {}).get("data") or {}).get("id")) or ""
    prefix = "solana_" if chain == "solana" else "eth_"
    token = base_id[len(prefix) :] if base_id.startswith(prefix) else base_id.split("_", 1)[-1]
    if not token:
        return None
    name = str(attrs.get("name") or "")
    symbol, _, quote = name.partition(" / ")
    tx = (attrs.get("transactions") or {}).get("h24") or {}
    pc = attrs.get("price_change_percentage") or {}
    return {
        "chain": chain,
        "token_address": norm_addr(chain, token),
        "symbol": symbol.strip()[:32] or None,
        "name": (symbol.strip() + (f" / {quote.strip()}" if quote else ""))[:96] or None,
        "pair_address": attrs.get("address"),
        "dex_id": (((rel.get("dex") or {}).get("data") or {}).get("id")),
        "pair_created_at": _iso(attrs.get("pool_created_at")),
        "price_usd": _f(attrs.get("base_token_price_usd")),
        "liquidity_usd": _f(attrs.get("reserve_in_usd")),
        "volume_24h_usd": _f((attrs.get("volume_usd") or {}).get("h24")),
        "fdv_usd": _f(attrs.get("fdv_usd")),
        "price_change_1h": _f(pc.get("h1")),
        "price_change_24h": _f(pc.get("h24")),
        "buys_24h": _i(tx.get("buys")),
        "sells_24h": _i(tx.get("sells")),
        "source": source,
    }


def from_dexscreener_pair(chain: str, p: dict[str, Any], source: str) -> dict[str, Any] | None:
    base = p.get("baseToken") or {}
    token = base.get("address")
    if not token:
        return None
    tx = (p.get("txns") or {}).get("h24") or {}
    pc = p.get("priceChange") or {}
    return {
        "chain": chain,
        "token_address": norm_addr(chain, token),
        "symbol": (base.get("symbol") or "")[:32] or None,
        "name": (base.get("name") or "")[:96] or None,
        "pair_address": p.get("pairAddress"),
        "dex_id": p.get("dexId"),
        "pair_created_at": _iso(p.get("pairCreatedAt")),
        "price_usd": _f(p.get("priceUsd")),
        "liquidity_usd": _f((p.get("liquidity") or {}).get("usd")),
        "volume_24h_usd": _f((p.get("volume") or {}).get("h24")),
        "fdv_usd": _f(p.get("fdv")),
        "price_change_1h": _f(pc.get("h1")),
        "price_change_24h": _f(pc.get("h24")),
        "buys_24h": _i(tx.get("buys")),
        "sells_24h": _i(tx.get("sells")),
        "source": source,
    }


def is_dead_dust(row: dict[str, Any]) -> bool:
    liq = row.get("liquidity_usd") or 0.0
    vol = row.get("volume_24h_usd") or 0.0
    return liq <= 0.0 and vol <= 0.0


def _age_hours(row: dict[str, Any], now: datetime) -> float | None:
    created = row.get("pair_created_at")
    if not created:
        return None
    try:
        dt = datetime.fromisoformat(created)
    except ValueError:
        return None
    return max(0.0, (now - dt).total_seconds() / 3600.0)


def score_memecoin(row: dict[str, Any], now: datetime | None = None) -> tuple[int, list[str], int]:
    """Return (risk_score, risk_flags, momentum_score) from observed market fields only."""
    now = now or utcnow()
    liq = row.get("liquidity_usd") or 0.0
    vol = row.get("volume_24h_usd") or 0.0
    fdv = row.get("fdv_usd") or 0.0
    buys = row.get("buys_24h") or 0
    sells = row.get("sells_24h") or 0
    pc1 = row.get("price_change_1h")
    pc24 = row.get("price_change_24h")
    age = _age_hours(row, now)
    risk = 0
    flags: list[str] = []
    if liq < 5_000:
        risk += 35
        flags.append("very_low_liquidity")
    elif liq < 25_000:
        risk += 20
        flags.append("low_liquidity")
    if sells >= 10 and sells > 2 * max(buys, 1):
        risk += 25
        flags.append("extreme_sell_pressure")
    elif sells > buys and sells >= 5:
        risk += 10
        flags.append("sell_pressure")
    if age is not None and age < 1.0:
        risk += 10
        flags.append("very_new_pair")
        if fdv > 1_000_000:
            risk += 15
            flags.append("tiny_age_high_fdv")
    if fdv > 0 and liq > 0 and fdv / liq > 100:
        risk += 15
        flags.append("fdv_far_above_liquidity")
    if pc24 is not None and pc24 <= -60:
        risk += 15
        flags.append("crashing_24h")
    if buys + sells < 5:
        risk += 5
        flags.append("few_trades")
    risk = max(0, min(100, risk))

    mom = 0.0
    if liq > 0:
        mom += min(35.0, 30.0 * math.log10(1.0 + vol / liq))
    if pc1 is not None:
        mom += max(-15.0, min(25.0, pc1 / 4.0))
    if pc24 is not None:
        mom += max(-10.0, min(15.0, pc24 / 20.0))
    total = buys + sells
    if total > 0:
        mom += 20.0 * (buys / total)
    if age is not None and age < 24:
        mom += 5.0
    if (row.get("early_buyers_tracked") or 0) > 0:
        mom += 5.0
    momentum = round(max(0.0, min(100.0, mom)))
    return risk, flags, momentum


_SCHEMA = """
CREATE TABLE IF NOT EXISTS intel_memecoins (
    chain TEXT NOT NULL,
    token_address TEXT NOT NULL,
    symbol TEXT,
    name TEXT,
    pair_address TEXT,
    dex_id TEXT,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    pair_created_at TEXT,
    price_usd REAL,
    liquidity_usd REAL,
    volume_24h_usd REAL,
    fdv_usd REAL,
    price_change_1h REAL,
    price_change_24h REAL,
    buys_24h INTEGER,
    sells_24h INTEGER,
    early_buyers_tracked INTEGER NOT NULL DEFAULT 0,
    risk_score INTEGER NOT NULL DEFAULT 0,
    risk_flags TEXT NOT NULL DEFAULT '',
    momentum_score INTEGER NOT NULL DEFAULT 0,
    sources TEXT NOT NULL DEFAULT '',
    seen_in_bip INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (chain, token_address)
);
CREATE INDEX IF NOT EXISTS ix_intel_memecoins_last_seen ON intel_memecoins (last_seen_at);
CREATE TABLE IF NOT EXISTS intel_memecoin_history (
    chain TEXT NOT NULL,
    token_address TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    price_usd REAL,
    liquidity_usd REAL,
    volume_24h_usd REAL,
    buys_24h INTEGER,
    sells_24h INTEGER,
    momentum_score INTEGER,
    risk_score INTEGER,
    early_buyers_repeat INTEGER,
    PRIMARY KEY (chain, token_address, observed_at)
);
CREATE INDEX IF NOT EXISTS ix_intel_memecoin_history_time ON intel_memecoin_history (observed_at);
"""


def connect_intel(path: Path) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(_SCHEMA)
    return conn


def _merge(old: dict[str, Any] | None, new: dict[str, Any]) -> dict[str, Any]:
    if old is None:
        return dict(new)
    out = dict(old)
    if (new.get("liquidity_usd") or 0) >= (old.get("liquidity_usd") or 0):
        for k, v in new.items():
            if v is not None and k != "source":
                out[k] = v
    else:
        for k, v in new.items():
            if out.get(k) is None and v is not None and k != "source":
                out[k] = v
    srcs = set(filter(None, (old.get("source") or "").split(",")))
    srcs |= set(filter(None, (new.get("source") or "").split(",")))
    out["source"] = ",".join(sorted(srcs))
    return out


class MemecoinTracker:
    def __init__(self, data_root: Path, bip_db: Path, fetcher: JsonFetcher | None = None) -> None:
        self.data_root = Path(data_root)
        self.bip_db = Path(bip_db)
        self.fetch = fetcher or fetch_json

    def _safe(self, url: str, errors: list[str], label: str) -> Any:
        try:
            return self.fetch(url)
        except Exception as exc:  # noqa: BLE001 - recorded per source
            code = getattr(exc, "code", None)
            errors.append(f"{label}: {type(exc).__name__}{f' {code}' if code else ''}")
            return None

    def _bip_recent_solana_mints(self, limit: int = 60) -> list[str]:
        if not self.bip_db.exists():
            return []
        try:
            c = sqlite3.connect(f"file:{self.bip_db}?mode=ro", uri=True, timeout=10)
            try:
                rows = c.execute(
                    "SELECT ref FROM solana_discoveries WHERE kind='mint' ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            finally:
                c.close()
        except sqlite3.Error:
            return []
        return [r[0] for r in rows if r[0]]

    def collect(self) -> tuple[dict[tuple[str, str], dict[str, Any]], dict[str, Any]]:
        errors: list[str] = []
        stats: dict[str, Any] = {}
        merged: dict[tuple[str, str], dict[str, Any]] = {}

        def add(row: dict[str, Any] | None) -> None:
            if row is None:
                return
            key = (row["chain"], row["token_address"])
            merged[key] = _merge(merged.get(key), row)

        for chain, net in (("solana", "solana"), ("ethereum", "eth")):
            for kind in ("new_pools", "trending_pools"):
                data = self._safe(
                    f"https://api.geckoterminal.com/api/v2/networks/{net}/{kind}",
                    errors,
                    f"geckoterminal:{net}:{kind}",
                )
                items = data.get("data") if isinstance(data, dict) else None
                n = 0
                for it in items or []:
                    add(from_gecko_pool(chain, it, f"geckoterminal_{kind}"))
                    n += 1
                stats[f"geckoterminal_{net}_{kind}"] = n

        lookups: dict[str, set[str]] = {c: set() for c in CHAINS}
        for path, label in (
            ("token-profiles/latest/v1", "dexscreener_profiles"),
            ("token-boosts/latest/v1", "dexscreener_boosts"),
        ):
            data = self._safe(f"https://api.dexscreener.com/{path}", errors, label)
            n = 0
            for it in data if isinstance(data, list) else []:
                ch = it.get("chainId")
                if ch in CHAINS and it.get("tokenAddress"):
                    lookups[ch].add(norm_addr(ch, it["tokenAddress"]))
                    n += 1
            stats[label] = n
        mints = self._bip_recent_solana_mints()
        lookups["solana"].update(mints)
        stats["bip_solana_discoveries_checked"] = len(mints)

        for chain, addrs in lookups.items():
            ordered = sorted(addrs)
            got = 0
            for i in range(0, len(ordered), 30):
                chunk = ordered[i : i + 30]
                data = self._safe(
                    "https://api.dexscreener.com/latest/dex/tokens/" + ",".join(chunk),
                    errors,
                    f"dexscreener_tokens:{chain}",
                )
                pairs = data.get("pairs") if isinstance(data, dict) else None
                want = set(chunk)
                for p in pairs or []:
                    if p.get("chainId") != chain:
                        continue
                    base = norm_addr(chain, (p.get("baseToken") or {}).get("address"))
                    if base in want:
                        add(from_dexscreener_pair(chain, p, "dexscreener"))
                        got += 1
            stats[f"dexscreener_pairs_{chain}"] = got
        stats["errors"] = errors
        return merged, stats

    def _pool_creations(
        self, keys: Iterable[tuple[str, str]]
    ) -> dict[tuple[str, str], dict[str, Any]]:
        out: dict[tuple[str, str], dict[str, Any]] = {}
        if not self.bip_db.exists():
            return out
        try:
            c = sqlite3.connect(f"file:{self.bip_db}?mode=ro", uri=True, timeout=10)
            try:
                has = c.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name='pool_events'"
                ).fetchone()
                if not has:
                    return out
                for ch, tok in keys:
                    r = c.execute(
                        "SELECT pool, block_time, tx_id FROM pool_events WHERE chain=? AND "
                        "(lower(token0)=? OR lower(token1)=?) ORDER BY block_time LIMIT 1",
                        (ch, tok.lower(), tok.lower()),
                    ).fetchone()
                    if r is not None:
                        out[(ch, tok)] = {"pool": r[0], "created_at": r[1], "tx_id": r[2]}
            finally:
                c.close()
        except sqlite3.Error:
            return out
        return out

    def _early_buyers(
        self, keys: Iterable[tuple[str, str]]
    ) -> dict[tuple[str, str], tuple[int, bool]]:
        out: dict[tuple[str, str], tuple[int, bool]] = {}
        if not self.bip_db.exists():
            return out
        by_chain: dict[str, list[str]] = {}
        for ch, tok in keys:
            by_chain.setdefault(ch, []).append(tok)
        try:
            c = sqlite3.connect(f"file:{self.bip_db}?mode=ro", uri=True, timeout=10)
        except sqlite3.Error:
            return out
        try:
            for ch, toks in by_chain.items():
                wallets = {
                    r[0] for r in c.execute("SELECT address FROM wallets WHERE chain=?", (ch,))
                }
                for i in range(0, len(toks), 200):
                    chunk = toks[i : i + 200]
                    marks = ",".join("?" * len(chunk))
                    lowered = [t.lower() for t in chunk]
                    rows = c.execute(
                        "SELECT lower(token), from_address, to_address FROM transfers "  # noqa: S608
                        f"WHERE chain=? AND lower(token) IN ({marks})",
                        (ch, *lowered),
                    ).fetchall()
                    seen_tokens: dict[str, set[str]] = {}
                    touched: set[str] = set()
                    for tok, frm, to in rows:
                        touched.add(tok)
                        s = seen_tokens.setdefault(tok, set())
                        for a in (frm, to):
                            if a and a in wallets:
                                s.add(a)
                    stats_tokens = {
                        r[0].lower()
                        for r in c.execute(
                            "SELECT token FROM token_stats WHERE chain=? "  # noqa: S608
                            f"AND lower(token) IN ({marks})",
                            (ch, *lowered),
                        )
                    }
                    disc: set[str] = set()
                    if ch == "solana":
                        disc = {
                            r[0]
                            for r in c.execute(
                                "SELECT ref FROM solana_discoveries WHERE kind='mint' "  # noqa: S608
                                f"AND ref IN ({marks})",
                                tuple(chunk),
                            )
                        }
                    for t in chunk:
                        tl = t.lower()
                        buyers = len(seen_tokens.get(tl, set()))
                        seen = tl in stats_tokens or t in disc or tl in touched
                        out[(ch, t)] = (buyers, seen)
        except sqlite3.Error:
            return out
        finally:
            c.close()
        return out

    def _repeat_buyer_counts(
        self, keys: Iterable[tuple[str, str]]
    ) -> dict[tuple[str, str], tuple[int, int, int]]:
        """Early buyers split by wallet use.

        Uses the same buyer set as ``early_buyers_tracked`` (tracked wallets that sent or
        received the token in stored transfers), then keeps only repeat wallets: wallets with
        two or more distinct transactions observed in BIP's stored data on that chain.
        Returns (repeat_buyers, one_time_buyers_left_out, all_tracked_buyers).
        """
        from bip.intel.wallet_activity import WalletActivity

        out: dict[tuple[str, str], tuple[int, int, int]] = {}
        if not self.bip_db.exists():
            return out
        activity = WalletActivity(self.data_root, self.bip_db)
        by_chain: dict[str, list[str]] = {}
        for ch, tok in keys:
            by_chain.setdefault(ch, []).append(tok)
        try:
            c = sqlite3.connect(f"file:{self.bip_db}?mode=ro", uri=True, timeout=10)
        except sqlite3.Error:
            return out
        try:
            for ch, toks in by_chain.items():
                wallets = {
                    r[0] for r in c.execute("SELECT address FROM wallets WHERE chain=?", (ch,))
                }
                repeat = activity.repeat_addresses(ch)
                for i in range(0, len(toks), 200):
                    chunk = toks[i : i + 200]
                    marks = ",".join("?" * len(chunk))
                    rows = c.execute(
                        "SELECT lower(token), from_address, to_address FROM transfers "  # noqa: S608
                        f"WHERE chain=? AND lower(token) IN ({marks})",
                        (ch, *(t.lower() for t in chunk)),
                    ).fetchall()
                    seen_tokens: dict[str, set[str]] = {}
                    for tok, frm, to in rows:
                        st = seen_tokens.setdefault(tok, set())
                        for a in (frm, to):
                            if a and a in wallets:
                                st.add(a)
                    for t in chunk:
                        buyers = seen_tokens.get(t.lower(), set())
                        rep = {
                            a
                            for a in buyers
                            if (a.lower() if is_evm_chain(ch) else a) in repeat
                        }
                        out[(ch, t)] = (len(rep), len(buyers) - len(rep), len(buyers))
        except sqlite3.Error:
            return out
        finally:
            c.close()
        return out

    def history(
        self, chain: str, token: str, *, limit: int = 200
    ) -> dict[str, Any]:
        tok = norm_addr(chain, token)
        conn = connect_intel(intel_db_path(self.data_root))
        try:
            rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM intel_memecoin_history WHERE chain=? AND token_address=? "
                    "ORDER BY observed_at DESC LIMIT ?",
                    (chain, tok, limit),
                )
            ]
        finally:
            conn.close()
        rows.reverse()
        trend = None
        priced = [r["price_usd"] for r in rows if r["price_usd"] is not None]
        if len(priced) >= 2 and priced[0]:
            trend = round((priced[-1] - priced[0]) / priced[0] * 100.0, 3)
        return {
            "chain": chain,
            "token_address": tok,
            "count": len(rows),
            "items": rows,
            "price_change_pct_over_history": trend,
            "evidence_class": "external_claim",
            "note": "History rows are market-feed readings saved at each refresh.",
            "retention_days": STALE_DAYS,
        }

    def refresh(self) -> dict[str, Any]:
        if not _refresh_lock.acquire(blocking=False):
            return {"status": "skipped_already_running"}
        try:
            return self._refresh()
        finally:
            _refresh_lock.release()

    def _refresh(self) -> dict[str, Any]:
        started = time.monotonic()
        now = utcnow()
        now_iso = now.isoformat()
        merged, stats = self.collect()
        candidates = {
            k: v for k, v in merged.items() if v["token_address"] not in _MAJORS.get(k[0], set())
        }
        dead = [k for k, v in candidates.items() if is_dead_dust(v)]
        for k in dead:
            candidates.pop(k)
        bip = self._early_buyers(candidates.keys())
        stored = 0
        conn = connect_intel(intel_db_path(self.data_root))
        try:
            with conn:
                for key, row in candidates.items():
                    buyers, seen = bip.get(key, (0, False))
                    row["early_buyers_tracked"] = buyers
                    risk, flags, mom = score_memecoin(row, now)
                    prev = conn.execute(
                        "SELECT sources FROM intel_memecoins WHERE chain=? AND token_address=?",
                        key,
                    ).fetchone()
                    sources = set(filter(None, (row.get("source") or "").split(",")))
                    if prev is not None:
                        sources |= set(filter(None, (prev["sources"] or "").split(",")))
                    conn.execute(
                        """
                        INSERT INTO intel_memecoins (chain, token_address, symbol, name,
                            pair_address,
                            dex_id, first_seen_at, last_seen_at, pair_created_at, price_usd,
                            liquidity_usd, volume_24h_usd, fdv_usd, price_change_1h,
                                price_change_24h,
                            buys_24h, sells_24h, early_buyers_tracked, risk_score, risk_flags,
                            momentum_score, sources, seen_in_bip)
                        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                        ON CONFLICT(chain, token_address) DO UPDATE SET
                            symbol=COALESCE(excluded.symbol, symbol),
                            name=COALESCE(excluded.name, name),
                            pair_address=COALESCE(excluded.pair_address, pair_address),
                            dex_id=COALESCE(excluded.dex_id, dex_id),
                            last_seen_at=excluded.last_seen_at,
                            pair_created_at=COALESCE(excluded.pair_created_at, pair_created_at),
                            price_usd=excluded.price_usd,
                            liquidity_usd=excluded.liquidity_usd,
                            volume_24h_usd=excluded.volume_24h_usd,
                            fdv_usd=excluded.fdv_usd,
                            price_change_1h=excluded.price_change_1h,
                            price_change_24h=excluded.price_change_24h,
                            buys_24h=excluded.buys_24h,
                            sells_24h=excluded.sells_24h,
                            early_buyers_tracked=excluded.early_buyers_tracked,
                            risk_score=excluded.risk_score,
                            risk_flags=excluded.risk_flags,
                            momentum_score=excluded.momentum_score,
                            sources=excluded.sources,
                            seen_in_bip=excluded.seen_in_bip
                        """,
                        (
                            key[0],
                            key[1],
                            row.get("symbol"),
                            row.get("name"),
                            row.get("pair_address"),
                            row.get("dex_id"),
                            now_iso,
                            now_iso,
                            row.get("pair_created_at"),
                            row.get("price_usd"),
                            row.get("liquidity_usd"),
                            row.get("volume_24h_usd"),
                            row.get("fdv_usd"),
                            row.get("price_change_1h"),
                            row.get("price_change_24h"),
                            row.get("buys_24h"),
                            row.get("sells_24h"),
                            buyers,
                            risk,
                            ",".join(flags),
                            mom,
                            ",".join(sorted(sources)),
                            1 if seen else 0,
                        ),
                    )
                    stored += 1
                    repeat_buyers = self._repeat_buyer_counts(candidates.keys()).get(key)
                    conn.execute(
                        """INSERT OR REPLACE INTO intel_memecoin_history (chain, token_address,
                            observed_at, price_usd, liquidity_usd, volume_24h_usd, buys_24h,
                            sells_24h, momentum_score, risk_score, early_buyers_repeat)
                        VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                        (
                            key[0],
                            key[1],
                            now_iso,
                            row.get("price_usd"),
                            row.get("liquidity_usd"),
                            row.get("volume_24h_usd"),
                            row.get("buys_24h"),
                            row.get("sells_24h"),
                            mom,
                            risk,
                            None if repeat_buyers is None else repeat_buyers[0],
                        ),
                    )
                hist_cutoff = (now - timedelta(days=STALE_DAYS)).isoformat()
                conn.execute(
                    "DELETE FROM intel_memecoin_history WHERE observed_at < ?", (hist_cutoff,)
                )
                pruned = prune_memecoins(conn, now)
        finally:
            conn.close()
        return {
            "status": "ok",
            "refreshed_at": now_iso,
            "candidates": len(merged),
            "skipped_dead_dust": len(dead),
            "stored": stored,
            "seen_in_bip": sum(1 for v in bip.values() if v[1]),
            "pruned": pruned,
            "sources": stats,
            "elapsed_s": round(time.monotonic() - started, 2),
        }

    def list_memecoins(
        self,
        *,
        chain: str | None = None,
        min_liquidity_usd: float = 0.0,
        sort_by: str = "momentum_score",
        limit: int = 50,
    ) -> dict[str, Any]:
        allowed = {
            "momentum_score",
            "risk_score",
            "liquidity_usd",
            "volume_24h_usd",
            "price_change_1h",
            "price_change_24h",
            "pair_created_at",
            "first_seen_at",
            "early_buyers_tracked",
        }
        if sort_by not in allowed:
            sort_by = "momentum_score"
        order = "ASC" if sort_by == "risk_score" else "DESC"
        sql = "SELECT * FROM intel_memecoins WHERE COALESCE(liquidity_usd,0) >= ?"
        params: list[Any] = [min_liquidity_usd]
        if chain:
            sql += " AND chain=?"
            params.append(chain)
        sql += f" ORDER BY {sort_by} {order} NULLS LAST, last_seen_at DESC LIMIT ?"
        params.append(limit)
        conn = connect_intel(intel_db_path(self.data_root))
        try:
            rows = [dict(r) for r in conn.execute(sql, params)]
            total = conn.execute("SELECT COUNT(*) FROM intel_memecoins").fetchone()[0]
            by_chain = {
                r[0]: r[1]
                for r in conn.execute("SELECT chain, COUNT(*) FROM intel_memecoins GROUP BY chain")
            }
            last = conn.execute("SELECT MAX(last_seen_at) FROM intel_memecoins").fetchone()[0]
        finally:
            conn.close()
        repeat = self._repeat_buyer_counts((r["chain"], r["token_address"]) for r in rows)
        pools = self._pool_creations((r["chain"], r["token_address"]) for r in rows)
        for r in rows:
            r["risk_flags"] = [f for f in (r.get("risk_flags") or "").split(",") if f]
            r["sources"] = [s for s in (r.get("sources") or "").split(",") if s]
            r["seen_in_bip"] = bool(r.get("seen_in_bip"))
            key = (r["chain"], r["token_address"])
            rb = repeat.get(key)
            r["market_feed"] = {
                "evidence_class": "external_claim",
                "sources": r["sources"],
                "price_usd": r.get("price_usd"),
                "liquidity_usd": r.get("liquidity_usd"),
                "volume_24h_usd": r.get("volume_24h_usd"),
                "fdv_usd": r.get("fdv_usd"),
                "price_change_1h": r.get("price_change_1h"),
                "price_change_24h": r.get("price_change_24h"),
                "buys_24h": r.get("buys_24h"),
                "sells_24h": r.get("sells_24h"),
                "pair_created_at": r.get("pair_created_at"),
            }
            r["onchain"] = {
                "evidence_class": "onchain_observed",
                "seen_in_bip": r["seen_in_bip"],
                "early_buyers_tracked": r.get("early_buyers_tracked"),
                "early_buyers_repeat": None if rb is None else rb[0],
                "early_buyers_one_time_left_out": None if rb is None else rb[1],
                "early_buyer_rule": (
                    "Early buyers count only repeat wallets: tracked wallets with two or more "
                    "distinct transactions observed in BIP's stored data on this chain."
                ),
                "pool_creation": pools.get(key),
            }
        return {
            "total_tracked": total,
            "by_chain": by_chain,
            "last_refresh_at": last,
            "sort_by": sort_by,
            "count": len(rows),
            "items": rows,
            "retention": {"max_rows": MAX_MEMECOINS, "stale_days": STALE_DAYS},
        }


def prune_memecoins(conn: sqlite3.Connection, now: datetime | None = None) -> dict[str, int]:
    now = now or utcnow()
    cutoff = (now - timedelta(days=STALE_DAYS)).isoformat()
    stale = conn.execute("DELETE FROM intel_memecoins WHERE last_seen_at < ?", (cutoff,)).rowcount
    excess = conn.execute(
        """
        DELETE FROM intel_memecoins WHERE rowid IN (
            SELECT rowid FROM intel_memecoins
            ORDER BY last_seen_at DESC, momentum_score DESC LIMIT -1 OFFSET ?
        )
        """,
        (MAX_MEMECOINS,),
    ).rowcount
    return {"stale": max(stale, 0), "over_cap": max(excess, 0)}

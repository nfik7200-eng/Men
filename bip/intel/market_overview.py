"""Market overview: fear, trends and explained market-shift flags, with a short history.

- Fear: the Alternative.me Fear & Greed index that BIP already stores in
  ``external_intel_snapshots``. It is an outside reading and is labelled ``external_claim``.
- Trends: per chain, the last 24 hours and 7 days compared with the period before, for active
  repeat wallets, stored transfers, new pools and new tokens (on-chain), plus memecoin momentum
  from the market feed.
- Market shift: simple rules whose inputs are always shown. A flag is a description of a change,
  not a prediction.

Each call appends one row to ``intel_market_history`` in the intel journal (at most one row per
hour), so later calls can compare with earlier readings. ``bip.sqlite3`` is read-only.
"""

from __future__ import annotations

import json
import sqlite3
import statistics
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from bip.intel.memecoin_tracker import connect_intel, intel_db_path
from bip.intel.wallet_activity import WalletActivity, iso, parse_time, ro, tables

FEAR_SHIFT_POINTS = 20
RATIO_SHIFT = 2.0
HISTORY_DAYS = 30

_SCHEMA = """
CREATE TABLE IF NOT EXISTS intel_market_history (
    observed_hour TEXT PRIMARY KEY,
    observed_at TEXT NOT NULL,
    fear_greed INTEGER,
    fear_greed_class TEXT,
    coingecko_avg_change_24h REAL,
    memecoin_count INTEGER,
    memecoin_median_momentum REAL,
    onchain_json TEXT NOT NULL DEFAULT '{}'
);
"""


def _connect(path: Path) -> sqlite3.Connection:
    conn = connect_intel(path)
    conn.executescript(_SCHEMA)
    return conn


def _pct_change(cur: float | None, prev: float | None) -> float | None:
    if cur is None or prev is None or prev == 0:
        return None
    return round((cur - prev) / prev * 100.0, 2)


class MarketOverview:
    def __init__(self, data_root: Path, bip_db: Path) -> None:
        self.data_root = Path(data_root)
        self.bip_db = Path(bip_db)
        self.intel_path = intel_db_path(self.data_root)

    # ------------------------------------------------------------------ outside readings
    def fear(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "available": False,
            "evidence_class": "external_claim",
            "source": "Alternative.me Fear & Greed Index (outside reading)",
            "history_7d": [],
        }
        if not self.bip_db.exists():
            return out
        c = ro(self.bip_db)
        try:
            if "external_intel_snapshots" not in tables(c):
                return out
            r = c.execute(
                "SELECT payload_json, fetched_at FROM external_intel_snapshots "
                "WHERE provider='alternative_me' AND kind='fear_greed' "
                "ORDER BY fetched_at DESC LIMIT 1"
            ).fetchone()
        finally:
            c.close()
        if r is None:
            return out
        try:
            payload = json.loads(r["payload_json"] or "[]")
        except ValueError:
            payload = []
        hist = []
        for p in payload if isinstance(payload, list) else []:
            try:
                hist.append(
                    {
                        "value": int(p["value"]),
                        "classification": p.get("classification"),
                        "at": iso(parse_time(p.get("timestamp"))),
                    }
                )
            except (KeyError, TypeError, ValueError):
                continue
        if not hist:
            return out
        out.update(
            {
                "available": True,
                "value": hist[0]["value"],
                "classification": hist[0]["classification"],
                "reading_at": hist[0]["at"],
                "fetched_at": r["fetched_at"],
                "history_7d": hist,
            }
        )
        return out

    def coingecko_avg_change(self) -> float | None:
        if not self.bip_db.exists():
            return None
        c = ro(self.bip_db)
        try:
            if "external_intel_snapshots" not in tables(c):
                return None
            r = c.execute(
                "SELECT payload_json FROM external_intel_snapshots WHERE provider='coingecko' "
                "AND kind='market_snapshot' ORDER BY fetched_at DESC LIMIT 1"
            ).fetchone()
        finally:
            c.close()
        if r is None:
            return None
        try:
            payload = json.loads(r["payload_json"] or "[]")
        except ValueError:
            return None
        vals = [
            float(p["price_change_percentage_24h"])
            for p in payload
            if isinstance(p, dict) and p.get("price_change_percentage_24h") is not None
        ]
        return round(sum(vals) / len(vals), 3) if vals else None

    def memecoins(self) -> dict[str, Any]:
        out: dict[str, Any] = {"count": 0, "median_momentum": None,
                               "evidence_class": "external_claim"}
        if not self.intel_path.exists():
            return out
        try:
            ic = ro(self.intel_path)
        except sqlite3.Error:
            return out
        try:
            if "intel_memecoins" not in tables(ic):
                return out
            vals = [r[0] for r in ic.execute("SELECT momentum_score FROM intel_memecoins")]
        finally:
            ic.close()
        out["count"] = len(vals)
        out["median_momentum"] = statistics.median(vals) if vals else None
        return out

    # ------------------------------------------------------------------ on-chain trends
    def onchain_trends(self, now: datetime) -> dict[str, Any]:
        result: dict[str, Any] = {}
        if not self.bip_db.exists():
            return result
        activity = WalletActivity(self.data_root, self.bip_db)
        c = ro(self.bip_db)
        try:
            present = tables(c)
            chains: set[str] = set()
            for t in ("transfers", "wallets", "pool_events", "token_stats"):
                if t in present:
                    chains |= {r[0] for r in c.execute(f"SELECT DISTINCT chain FROM {t}")}  # noqa: S608
            for ch in sorted(chains):
                idx = activity.index(ch)
                repeat = {a: txs for a, txs in idx.uses.items() if len(txs) >= 2}
                transfers = []
                if "transfers" in present:
                    transfers = [
                        parse_time(r[0])
                        for r in c.execute(
                            "SELECT block_time FROM transfers WHERE chain=?", (ch,)
                        )
                    ]
                pools = []
                if "pool_events" in present:
                    pools = [
                        parse_time(r[0])
                        for r in c.execute(
                            "SELECT block_time FROM pool_events WHERE chain=?", (ch,)
                        )
                    ]
                tokens = []
                if "token_stats" in present:
                    tokens = [
                        parse_time(r[0])
                        for r in c.execute(
                            "SELECT first_seen_at FROM token_stats WHERE chain=?", (ch,)
                        )
                    ]

                def window(hours: float, offset: float, times: list[Any]) -> int:
                    end = now - timedelta(hours=offset)
                    start = end - timedelta(hours=hours)
                    return sum(1 for t in times if t is not None and start < t <= end)

                def active(hours: float, offset: float, wallets: Any = None) -> int:
                    end = now - timedelta(hours=offset)
                    start = end - timedelta(hours=hours)
                    n = 0
                    for txs in (wallets or {}).values():
                        if any(t is not None and start < t <= end for t in txs.values()):
                            n += 1
                    return n

                block: dict[str, Any] = {"repeat_wallets_total": len(repeat)}
                for label, hours in (("24h", 24.0), ("7d", 168.0)):
                    cur = {
                        "active_repeat_wallets": active(hours, 0, repeat),
                        "transfers": window(hours, 0, transfers),
                        "new_pools": window(hours, 0, pools),
                        "new_tokens": window(hours, 0, tokens),
                    }
                    prev = {
                        "active_repeat_wallets": active(hours, hours, repeat),
                        "transfers": window(hours, hours, transfers),
                        "new_pools": window(hours, hours, pools),
                        "new_tokens": window(hours, hours, tokens),
                    }
                    block[label] = {
                        "current": cur,
                        "previous": prev,
                        "change_pct": {k: _pct_change(cur[k], prev[k]) for k in cur},
                    }
                block["evidence_class"] = "onchain_observed"
                block["note"] = (
                    "Windows are measured back from the request time, over data BIP stored. "
                    "Only repeat wallets (2 or more observed uses) count as active wallets."
                )
                result[ch] = block
        finally:
            c.close()
        return result

    # ------------------------------------------------------------------ history
    def history(self, limit: int = 200) -> list[dict[str, Any]]:
        if not self.intel_path.exists():
            return []
        conn = _connect(self.intel_path)
        try:
            rows = [
                dict(r)
                for r in conn.execute(
                    "SELECT * FROM intel_market_history ORDER BY observed_hour DESC LIMIT ?",
                    (limit,),
                )
            ]
        finally:
            conn.close()
        for r in rows:
            r["onchain"] = json.loads(r.pop("onchain_json") or "{}")
        return rows

    def record(
        self,
        now: datetime,
        fear: dict[str, Any],
        cg: float | None,
        memes: dict[str, Any],
        onchain: dict[str, Any],
    ) -> None:
        conn = _connect(self.intel_path)
        try:
            hour = now.replace(minute=0, second=0, microsecond=0).isoformat()
            compact = {
                ch: {
                    "transfers_24h": b["24h"]["current"]["transfers"],
                    "active_repeat_wallets_24h": b["24h"]["current"]["active_repeat_wallets"],
                }
                for ch, b in onchain.items()
            }
            with conn:
                conn.execute(
                    """INSERT INTO intel_market_history (observed_hour, observed_at, fear_greed,
                        fear_greed_class, coingecko_avg_change_24h, memecoin_count,
                        memecoin_median_momentum, onchain_json) VALUES (?,?,?,?,?,?,?,?)
                    ON CONFLICT(observed_hour) DO UPDATE SET observed_at=excluded.observed_at,
                        fear_greed=excluded.fear_greed,
                        fear_greed_class=excluded.fear_greed_class,
                        coingecko_avg_change_24h=excluded.coingecko_avg_change_24h,
                        memecoin_count=excluded.memecoin_count,
                        memecoin_median_momentum=excluded.memecoin_median_momentum,
                        onchain_json=excluded.onchain_json""",
                    (
                        hour,
                        now.isoformat(),
                        fear.get("value"),
                        fear.get("classification"),
                        cg,
                        memes.get("count"),
                        memes.get("median_momentum"),
                        json.dumps(compact, separators=(",", ":")),
                    ),
                )
                cutoff = (now - timedelta(days=HISTORY_DAYS)).isoformat()
                conn.execute("DELETE FROM intel_market_history WHERE observed_hour < ?", (cutoff,))
        finally:
            conn.close()

    # ------------------------------------------------------------------ shifts
    def shifts(
        self, fear: dict[str, Any], onchain: dict[str, Any], history: list[dict[str, Any]]
    ) -> list[dict[str, Any]]:
        flags: list[dict[str, Any]] = []
        hist = fear.get("history_7d") or []
        if len(hist) >= 2:
            latest = hist[0]["value"]
            oldest = hist[-1]["value"]
            diff = latest - oldest
            flags.append(
                {
                    "rule": "fear_change_7d",
                    "flagged": abs(diff) >= FEAR_SHIFT_POINTS,
                    "inputs": {
                        "latest": latest,
                        "oldest_in_7d": oldest,
                        "change_points": diff,
                        "threshold_points": FEAR_SHIFT_POINTS,
                    },
                    "evidence_class": "external_claim",
                    "explanation": (
                        f"Fear & Greed moved {diff:+d} points over the stored 7 daily readings; "
                        f"a shift is flagged at {FEAR_SHIFT_POINTS} points or more."
                    ),
                }
            )
        for ch, b in onchain.items():
            for metric in ("transfers", "active_repeat_wallets"):
                cur = b["24h"]["current"][metric]
                prev = b["24h"]["previous"][metric]
                series = [
                    h["onchain"].get(ch, {}).get(f"{metric}_24h")
                    for h in history
                    if h.get("onchain", {}).get(ch)
                ]
                series = [s for s in series if s is not None]
                flagged = False
                basis = ""
                typical = None
                if len(series) >= 4:
                    diffs = [abs(series[i] - series[i + 1]) for i in range(len(series) - 1)]
                    typical = statistics.median(diffs)
                    flagged = abs(cur - prev) > RATIO_SHIFT * typical and cur != prev
                    basis = (
                        f"change {abs(cur - prev)} compared with twice the typical change "
                        f"between stored readings ({typical})"
                    )
                elif prev > 0:
                    ratio = cur / prev
                    flagged = ratio >= RATIO_SHIFT or ratio <= 1 / RATIO_SHIFT
                    basis = (
                        f"ratio {ratio:.2f} between the last 24h and the 24h before; flagged at "
                        f"{RATIO_SHIFT}x or more, or {1 / RATIO_SHIFT}x or less (no stored "
                        "history yet)"
                    )
                elif cur > 0:
                    basis = "previous 24h had none, so no ratio is computed"
                else:
                    basis = "no activity in either 24h window"
                flags.append(
                    {
                        "rule": f"onchain_{metric}_24h",
                        "chain": ch,
                        "flagged": flagged,
                        "inputs": {
                            "last_24h": cur,
                            "previous_24h": prev,
                            "stored_readings": len(series),
                            "typical_change": typical,
                        },
                        "basis": basis,
                        "evidence_class": "onchain_observed",
                        "explanation": f"{ch} {metric.replace('_', ' ')}: {basis}.",
                    }
                )
        momentum = [h["memecoin_median_momentum"] for h in history
                    if h.get("memecoin_median_momentum") is not None]
        if len(momentum) >= 2:
            diffs = [abs(momentum[i] - momentum[i + 1]) for i in range(len(momentum) - 1)]
            typical = statistics.median(diffs[1:]) if len(diffs) > 1 else None
            change = abs(momentum[0] - momentum[1])
            flagged = typical is not None and change > RATIO_SHIFT * typical and change > 0
            flags.append(
                {
                    "rule": "memecoin_momentum",
                    "flagged": flagged,
                    "inputs": {
                        "latest": momentum[0],
                        "previous": momentum[1],
                        "typical_change": typical,
                    },
                    "evidence_class": "external_claim",
                    "explanation": (
                        "Median memecoin momentum from market feeds, compared with its typical "
                        "change across stored readings."
                    ),
                }
            )
        return flags

    def overview(self, *, record: bool = True, now: datetime | None = None) -> dict[str, Any]:
        now = now or datetime.now(UTC)
        fear = self.fear()
        cg = self.coingecko_avg_change()
        memes = self.memecoins()
        onchain = self.onchain_trends(now)
        history_before = self.history()
        if record:
            self.record(now, fear, cg, memes, onchain)
        flags = self.shifts(fear, onchain, history_before)
        return {
            "as_of": iso(now),
            "fear": fear,
            "market_feed": {
                "coingecko_top_markets_avg_change_24h_pct": cg,
                "memecoins": memes,
                "evidence_class": "external_claim",
            },
            "trends": onchain,
            "market_shifts": flags,
            "shift_flags_raised": sum(1 for f in flags if f["flagged"]),
            "history": self.history(limit=48),
            "notes": [
                "Fear is an outside index (Alternative.me), not an on-chain observation.",
                "Shift flags describe changes in the inputs shown; they are not predictions.",
            ],
        }

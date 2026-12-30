"""Whale positions: repeat wallets whose observed holdings are worth at least a USD threshold.

Definition: a whale is a repeat wallet (two or more distinct transactions observed in BIP's
stored data on that chain) whose holdings, valued at current stored prices, are at least
``min_value_usd``. The threshold is a setting shown in every response.

Holdings come from the PnL engine's FIFO positions (``qty_held``). They are net observed flows,
not balances checked on the chain, so they are labelled ``bip_derived`` until checked on chain.
Tokens without a price stay unpriced and are not counted in the USD value.

Known noise addresses (exchanges, routers, bridges, burn addresses) and one-time wallets are
left out. Snapshots are saved in ``intel_whale_positions`` so changes can be seen.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from bip.discovery.worthy_wallets import is_known_noise_address
from bip.intel.memecoin_tracker import connect_intel, intel_db_path
from bip.intel.wallet_activity import WalletActivity, norm_addr
from bip.intel.wallet_pnl import WalletPnlEngine, load_wallet_flows

DEFAULT_WHALE_USD = 100_000.0
MAX_WALLETS_SCANNED = 300

HOLDINGS_NOTE = (
    "Holdings are BIP calculations from net observed flows (bip_derived), not balances checked "
    "on the chain. Unpriced tokens are listed but not counted in USD value."
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS intel_whale_positions (
    snapshot_at TEXT NOT NULL,
    chain TEXT NOT NULL,
    address TEXT NOT NULL,
    token TEXT NOT NULL,
    qty_held REAL,
    price_usd REAL,
    value_usd REAL,
    threshold_usd REAL,
    PRIMARY KEY (snapshot_at, chain, address, token)
);
CREATE INDEX IF NOT EXISTS ix_intel_whale_positions_wallet
    ON intel_whale_positions (chain, address, snapshot_at);
"""


def _connect(path: Path) -> sqlite3.Connection:
    conn = connect_intel(path)
    conn.executescript(_SCHEMA)
    return conn


class WhalePositions:
    def __init__(self, data_root: Path, bip_db: Path) -> None:
        self.data_root = Path(data_root)
        self.bip_db = Path(bip_db)
        self.intel_path = intel_db_path(self.data_root)
        self.activity = WalletActivity(data_root, bip_db)

    def _candidates(self, chain: str | None) -> list[tuple[str, str]]:
        chains = [chain] if chain else self.activity.chains()
        out: list[tuple[str, str]] = []
        for ch in chains:
            idx = self.activity.index(ch)
            repeat = [
                (a, len(txs))
                for a, txs in idx.uses.items()
                if len(txs) >= 2 and (a in idx.stored_wallets)
            ]
            repeat.sort(key=lambda x: -x[1])
            out.extend((ch, a) for a, _ in repeat)
        return out

    def snapshot(
        self, *, chain: str | None = None, min_value_usd: float = DEFAULT_WHALE_USD
    ) -> dict[str, Any]:
        engine = WalletPnlEngine(self.data_root, self.bip_db, allow_network=False)
        cands = self._candidates(chain)[:MAX_WALLETS_SCANNED]
        flows_by_wallet = {(ch, a): load_wallet_flows(self.bip_db, ch, a) for ch, a in cands}
        from bip.intel import wallet_pnl as wp

        intel = wp._connect(self.intel_path)
        rows: list[tuple[Any, ...]] = []
        whales = 0
        skipped_noise = 0
        stamp = datetime.now(UTC).isoformat()
        try:
            pb = engine._prepare_prices(intel, flows_by_wallet)
            for (ch, a), flows in flows_by_wallet.items():
                if is_known_noise_address(ch, a):
                    skipped_noise += 1
                    continue
                res = wp.compute_pnl_from_flows(ch, a, flows, pb, engine._memecoins(intel, ch))
                positions = []
                total = 0.0
                for p in res["positions"]:
                    held = float(p.get("qty_held") or 0.0)
                    if held <= 1e-18:
                        continue
                    price = p.get("current_price_usd")
                    value = held * price if price is not None else None
                    if value is not None:
                        total += value
                    positions.append((p["token"], held, price, value))
                if total < min_value_usd:
                    continue
                whales += 1
                for tok, held, price, value in positions:
                    rows.append((stamp, ch, a, tok, held, price, value, min_value_usd))
                rows.append((stamp, ch, a, "__total__", None, None, total, min_value_usd))
        finally:
            intel.close()
        conn = _connect(self.intel_path)
        try:
            with conn:
                conn.executemany(
                    "INSERT OR REPLACE INTO intel_whale_positions (snapshot_at, chain, address, "
                    "token, qty_held, price_usd, value_usd, threshold_usd) "
                    "VALUES (?,?,?,?,?,?,?,?)",
                    rows,
                )
        finally:
            conn.close()
        return {
            "snapshot_at": stamp,
            "wallets_scanned": len(flows_by_wallet),
            "noise_addresses_skipped": skipped_noise,
            "whales": whales,
            "min_value_usd": min_value_usd,
            "prices": "stored prices only; no outside price requests",
        }

    def list_whales(
        self,
        *,
        chain: str | None = None,
        token: str | None = None,
        min_value_usd: float = DEFAULT_WHALE_USD,
        limit: int = 50,
        refresh: bool = False,
    ) -> dict[str, Any]:
        refreshed = self.snapshot(chain=chain, min_value_usd=min_value_usd) if refresh else None
        conn = _connect(self.intel_path)
        try:
            snaps = [
                r[0]
                for r in conn.execute(
                    "SELECT DISTINCT snapshot_at FROM intel_whale_positions "
                    "ORDER BY snapshot_at DESC LIMIT 2"
                )
            ]
            latest = snaps[0] if snaps else None
            previous = snaps[1] if len(snaps) > 1 else None
            current = self._load(conn, latest) if latest else {}
            prior = self._load(conn, previous) if previous else {}
        finally:
            conn.close()

        items = []
        for (ch, a), positions in current.items():
            if chain and ch != chain:
                continue
            total = positions.get("__total__", {}).get("value_usd") or 0.0
            if total < min_value_usd:
                continue
            if self.activity.class_of(ch, a) != "repeat":
                continue
            toks = []
            for tok, p in positions.items():
                if tok == "__total__":
                    continue
                if token and tok != norm_addr(ch, token):
                    continue
                before = prior.get((ch, a), {}).get(tok)
                change = None
                direction = "no_previous_snapshot"
                if before is not None and before.get("qty_held") is not None:
                    change = (p.get("qty_held") or 0.0) - (before.get("qty_held") or 0.0)
                    if change > 1e-12:
                        direction = "added"
                    elif change < -1e-12:
                        direction = "reduced"
                    else:
                        direction = "unchanged"
                elif previous is not None:
                    direction = "new_position"
                toks.append(
                    {
                        "token": tok,
                        "qty_held": p.get("qty_held"),
                        "price_usd": p.get("price_usd"),
                        "value_usd": p.get("value_usd"),
                        "priced": p.get("value_usd") is not None,
                        "qty_change_since_previous": change,
                        "change": direction,
                        "holdings_evidence": "bip_derived",
                        "checked_on_chain": False,
                    }
                )
            if token and not toks:
                continue
            prev_total = prior.get((ch, a), {}).get("__total__", {}).get("value_usd")
            items.append(
                {
                    "chain": ch,
                    "address": a,
                    "holdings_value_usd": total,
                    "previous_holdings_value_usd": prev_total,
                    "activity": self.activity.activity_fields(ch, a),
                    "positions": sorted(toks, key=lambda x: -(x["value_usd"] or 0.0)),
                    "whale_basis": "repeat wallet with priced observed holdings >= threshold",
                }
            )
        items.sort(key=lambda x: -x["holdings_value_usd"])
        out = {
            "chain": chain,
            "token": token,
            "min_value_usd": min_value_usd,
            "threshold_note": "A whale is defined by the USD value of its holdings; the threshold "
            "can be changed with min_value_usd.",
            "snapshot_at": latest,
            "previous_snapshot_at": previous,
            "total_matching": len(items),
            "count": len(items[:limit]),
            "items": items[:limit],
            "holdings_evidence": "bip_derived",
            "notes": [HOLDINGS_NOTE, "One-time wallets and known noise addresses are excluded."],
        }
        if refreshed is not None:
            out["refresh"] = refreshed
        if latest is None:
            out["notes"].append("No snapshot yet. Call with refresh=true to build one.")
        return out

    @staticmethod
    def _load(
        conn: sqlite3.Connection, snapshot_at: str
    ) -> dict[tuple[str, str], dict[str, dict[str, Any]]]:
        out: dict[tuple[str, str], dict[str, dict[str, Any]]] = {}
        for r in conn.execute(
            "SELECT chain, address, token, qty_held, price_usd, value_usd FROM "
            "intel_whale_positions WHERE snapshot_at=?",
            (snapshot_at,),
        ):
            out.setdefault((r["chain"], r["address"]), {})[r["token"]] = {
                "qty_held": r["qty_held"],
                "price_usd": r["price_usd"],
                "value_usd": r["value_usd"],
            }
        return out

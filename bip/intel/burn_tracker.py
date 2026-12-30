"""Token burn tracker built on burns BIP already observed in stored transfers.

What counts as a burn (plain words):
- BIP's parser marks an ERC-20/ERC-721 transfer as ``burn`` when the recipient is the zero
  address (``chains/ethereum/parse.py``). A burn can also show a missing recipient.
- Tokens sent to the dead address (``0x...dEaD``) cannot be moved again either. BIP's noise list
  calls it a burn address, but the parser leaves those transfers ``unclassified``. They are
  counted here and labelled ``dead_address``.

Two kinds are kept apart:
- ``token_supply_burn``: the token itself is sent to a burn address, which removes it from
  circulation.
- ``lp_token_burn``: the burned token is a liquidity-pool (LP) token, i.e. a pool address BIP
  stored in ``pool_events`` or a pair address from the memecoin tracker. Burning LP tokens locks
  liquidity; it does not reduce the supply of the pooled tokens.

What this tracker does NOT say: that a burn increased the token's value. If a price history is
stored, the price before and after each burn is shown as an observation, and any link between a
burn and a later price rise is labelled unproven.

Reads ``bip.sqlite3`` and the intel journal read-only. Nothing is written.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from bip.intel.memecoin_tracker import intel_db_path
from bip.intel.wallet_activity import columns, iso, norm_addr, parse_time, ro, tables

ZERO = "0x" + "0" * 40
DEAD = "0x" + "0" * 36 + "dead"
SOL_BURN_ADDRESSES = {"1nc1nerator11111111111111111111111111111111"}
PRICE_WINDOW = timedelta(hours=24)

VALUE_NOTE = (
    "A burn removes tokens from circulation. BIP does not claim that a burn increased the "
    "token's value. Prices before and after a burn are observations only, and any link between "
    "a burn and a later price rise is unproven."
)
LP_NOTE = (
    "LP token burns lock pool liquidity. They are listed separately and are not counted as "
    "burns of the pooled tokens' supply."
)


def _burn_target(chain: str, to_address: Any, classification: Any) -> str | None:
    to = (str(to_address).strip() if to_address is not None else "").lower()
    if to == "":
        return "missing_recipient"
    if to == ZERO:
        return "zero_address"
    if to == DEAD or to in SOL_BURN_ADDRESSES:
        return "dead_address"
    if str(classification or "") == "burn":
        return "parser_burn"
    return None


def _lp_tokens(bip: sqlite3.Connection, intel_path: Path, chain: str) -> set[str]:
    out: set[str] = set()
    if "pool_events" in tables(bip):
        for r in bip.execute("SELECT pool FROM pool_events WHERE chain=?", (chain,)):
            if r[0]:
                out.add(norm_addr(chain, r[0]))
    if intel_path.exists():
        try:
            ic = ro(intel_path)
            try:
                if "intel_memecoins" in tables(ic):
                    for r in ic.execute(
                        "SELECT pair_address FROM intel_memecoins WHERE chain=? "
                        "AND pair_address IS NOT NULL",
                        (chain,),
                    ):
                        out.add(norm_addr(chain, r[0]))
            finally:
                ic.close()
        except sqlite3.Error:
            pass
    return out


def _price_points(intel_path: Path, chain: str, token: str) -> list[tuple[int, float]]:
    if not intel_path.exists():
        return []
    try:
        ic = ro(intel_path)
    except sqlite3.Error:
        return []
    try:
        if "intel_price_history" not in tables(ic):
            return []
        return [
            (int(r[0]), float(r[1]))
            for r in ic.execute(
                "SELECT hour_ts, price_usd FROM intel_price_history WHERE chain=? AND token=? "
                "AND price_usd IS NOT NULL ORDER BY hour_ts",
                (chain, token),
            )
        ]
    except sqlite3.Error:
        return []
    finally:
        ic.close()


def _price_around(points: list[tuple[int, float]], when: datetime) -> dict[str, Any]:
    ts = int(when.timestamp())
    window = int(PRICE_WINDOW.total_seconds())
    before = [p for p in points if ts - window <= p[0] <= ts]
    after = [p for p in points if ts < p[0] <= ts + window]
    b = before[-1] if before else None
    a = after[-1] if after else None
    change = None
    if b and a and b[1] > 0:
        change = round((a[1] - b[1]) / b[1] * 100.0, 3)
    return {
        "price_before_usd": None if b is None else b[1],
        "price_before_hour": None if b is None else iso(datetime.fromtimestamp(b[0], UTC)),
        "price_after_usd": None if a is None else a[1],
        "price_after_hour": None if a is None else iso(datetime.fromtimestamp(a[0], UTC)),
        "price_change_pct_observed": change,
        "window_hours": int(PRICE_WINDOW.total_seconds() // 3600),
        "link_to_price": "unproven",
        "evidence_class": "external_claim" if (a or b) else None,
    }


def _amount(raw: Any, decimals: Any) -> float | None:
    if decimals is None:
        return None
    try:
        return int(raw) / (10 ** int(decimals))
    except (TypeError, ValueError):
        return None


class BurnTracker:
    def __init__(self, data_root: Path, bip_db: Path) -> None:
        self.data_root = Path(data_root)
        self.bip_db = Path(bip_db)
        self.intel_path = intel_db_path(self.data_root)

    def _chains(self, c: sqlite3.Connection) -> list[str]:
        return [r[0] for r in c.execute("SELECT DISTINCT chain FROM transfers ORDER BY chain")]

    def burns(
        self,
        *,
        chain: str | None = None,
        token: str | None = None,
        kind: str = "all",
        limit: int = 50,
        supply_by_token: dict[tuple[str, str], float] | None = None,
    ) -> dict[str, Any]:
        supply_tokens: dict[tuple[str, str], dict[str, Any]] = {}
        lp_tokens: dict[tuple[str, str], dict[str, Any]] = {}
        if not self.bip_db.exists():
            return self._empty(chain, token, kind)
        c = ro(self.bip_db)
        try:
            if "transfers" not in tables(c):
                return self._empty(chain, token, kind)
            cols = columns(c, "transfers")
            bt = "tr.block_time" if "block_time" in cols else "NULL"
            has_tx = "transactions" in tables(c)
            chains = [chain] if chain else self._chains(c)
            for ch in chains:
                lp = _lp_tokens(c, self.intel_path, ch)
                failed: set[str] = set()
                tx_time: dict[str, datetime | None] = {}
                if has_tx:
                    for r in c.execute(
                        "SELECT tx_id, status, block_time FROM transactions WHERE chain=?", (ch,)
                    ):
                        tx_time[str(r[0])] = parse_time(r[2])
                        if r[1] == "failed":
                            failed.add(str(r[0]))
                sql = (
                    f"SELECT tr.tx_id, tr.standard, tr.token, tr.from_address, tr.to_address, "  # noqa: S608
                    f"tr.amount_raw, tr.decimals, tr.classification, {bt} "
                    "FROM transfers tr WHERE tr.chain=?"
                )
                for r in c.execute(sql, (ch,)):
                    if str(r[0]) in failed or r[2] is None:
                        continue
                    target = _burn_target(ch, r[4], r[7])
                    if target is None:
                        continue
                    tok = norm_addr(ch, r[2])
                    if token and tok != norm_addr(ch, token):
                        continue
                    when = parse_time(r[8]) or tx_time.get(str(r[0]))
                    is_lp = tok in lp
                    bucket = lp_tokens if is_lp else supply_tokens
                    key = (ch, tok)
                    e = bucket.setdefault(
                        key,
                        {
                            "chain": ch,
                            "token": tok,
                            "burn_kind": "lp_token_burn" if is_lp else "token_supply_burn",
                            "standard": r[1],
                            "burn_count": 0,
                            "amount_burned_raw": 0,
                            "amount_burned": 0.0,
                            "decimals": None,
                            "decimals_known": True,
                            "amount_known": True,
                            "_times": [],
                            "_senders": defaultdict(lambda: {"burns": 0, "amount": 0.0}),
                            "_targets": defaultdict(int),
                            "_events": [],
                        },
                    )
                    e["burn_count"] += 1
                    e["_targets"][target] += 1
                    if r[6] is not None and e["decimals"] is None:
                        e["decimals"] = int(r[6])
                    try:
                        e["amount_burned_raw"] += int(r[5])
                    except (TypeError, ValueError):
                        e["amount_known"] = False
                    dec = r[6] if r[6] is not None else e["decimals"]
                    if dec is None:
                        dec = self._meta_decimals(ch, tok)
                        if dec is not None:
                            e["decimals"] = dec
                            e["decimals_source"] = "intel_token_meta"
                    amt = _amount(r[5], dec)
                    if amt is None:
                        e["decimals_known"] = False
                    else:
                        e["amount_burned"] += amt
                    if when is not None:
                        e["_times"].append(when)
                    sender = norm_addr(ch, r[3]) if r[3] else None
                    if sender and sender != ZERO:
                        s = e["_senders"][sender]
                        s["burns"] += 1
                        s["amount"] += amt or 0.0
                    e["_events"].append(
                        {"tx_id": r[0], "at": iso(when), "amount": amt, "burn_address": target,
                         "from_address": sender}
                    )
        finally:
            c.close()

        def finish(e: dict[str, Any]) -> dict[str, Any]:
            times = e.pop("_times")
            senders = e.pop("_senders")
            targets = e.pop("_targets")
            events = e.pop("_events")
            e["first_burn_at"] = iso(min(times)) if times else None
            e["last_burn_at"] = iso(max(times)) if times else None
            e["amount_burned_raw"] = str(e["amount_burned_raw"])
            if not e["decimals_known"]:
                e["amount_burned"] = None
            else:
                e["amount_burned"] = round(e["amount_burned"], 8)
            e["burn_addresses"] = dict(targets)
            e["burn_senders"] = [
                {"address": a, "burns": v["burns"], "amount": round(v["amount"], 8)}
                for a, v in sorted(senders.items(), key=lambda kv: -kv[1]["burns"])
            ][:50]
            e["burn_sender_count"] = len(senders)
            supply = (supply_by_token or {}).get((e["chain"], e["token"]))
            supply_source = "caller" if supply else None
            if supply is None:
                supply, supply_source = self._implied_supply(e["chain"], e["token"])
            if (
                e["burn_kind"] == "token_supply_burn"
                and supply
                and supply > 0
                and e["amount_burned"] is not None
            ):
                e["supply"] = supply
                e["supply_source"] = supply_source
                e["share_of_supply_pct"] = round(e["amount_burned"] / supply * 100.0, 6)
            else:
                e["supply"] = None
                e["supply_source"] = None
                e["share_of_supply_pct"] = None
                e["share_of_supply_note"] = (
                    "Supply is not stored for this token, so the burned share is unknown."
                    if e["burn_kind"] == "token_supply_burn"
                    else "Share of supply is not computed for LP token burns."
                )
            events.sort(key=lambda x: x["at"] or "")
            points = _price_points(self.intel_path, e["chain"], e["token"])
            for ev in events:
                t = parse_time(ev["at"])
                ev["price_observation"] = _price_around(points, t) if (points and t) else None
            e["burns"] = events[-20:]
            e["evidence_class"] = "onchain_observed"
            e["value_effect"] = "unproven"
            return e

        supply_rows = [finish(e) for e in supply_tokens.values()]
        lp_rows = [finish(e) for e in lp_tokens.values()]
        supply_rows.sort(key=lambda x: (x["last_burn_at"] or ""), reverse=True)
        lp_rows.sort(key=lambda x: (x["last_burn_at"] or ""), reverse=True)
        out: dict[str, Any] = {
            "chain": chain,
            "token": token,
            "kind": kind,
            "token_supply_burns": {
                "count": len(supply_rows),
                "items": supply_rows[:limit] if kind in ("all", "supply") else [],
            },
            "lp_token_burns": {
                "count": len(lp_rows),
                "items": lp_rows[:limit] if kind in ("all", "lp") else [],
            },
            "notes": [VALUE_NOTE, LP_NOTE],
        }
        if kind == "supply":
            out["lp_token_burns"]["items"] = []
        if kind == "lp":
            out["token_supply_burns"]["items"] = []
        return out

    def _meta_decimals(self, chain: str, token: str) -> int | None:
        if not self.intel_path.exists():
            return None
        try:
            ic = ro(self.intel_path)
        except sqlite3.Error:
            return None
        try:
            if "intel_token_meta" not in tables(ic):
                return None
            r = ic.execute(
                "SELECT decimals FROM intel_token_meta WHERE chain=? AND token=?", (chain, token)
            ).fetchone()
            return None if r is None or r[0] is None else int(r[0])
        except sqlite3.Error:
            return None
        finally:
            ic.close()

    def _implied_supply(self, chain: str, token: str) -> tuple[float | None, str | None]:
        """Supply implied by market-feed FDV / price, only if the memecoin tracker stored both."""
        if not self.intel_path.exists():
            return None, None
        try:
            ic = ro(self.intel_path)
        except sqlite3.Error:
            return None, None
        try:
            if "intel_memecoins" not in tables(ic):
                return None, None
            r = ic.execute(
                "SELECT fdv_usd, price_usd FROM intel_memecoins WHERE chain=? AND token_address=?",
                (chain, token),
            ).fetchone()
        except sqlite3.Error:
            return None, None
        finally:
            ic.close()
        if r is None or not r[0] or not r[1] or r[1] <= 0:
            return None, None
        return float(r[0]) / float(r[1]), "market_feed_fdv_divided_by_price (external)"

    def _empty(self, chain: str | None, token: str | None, kind: str) -> dict[str, Any]:
        return {
            "chain": chain,
            "token": token,
            "kind": kind,
            "token_supply_burns": {"count": 0, "items": []},
            "lp_token_burns": {"count": 0, "items": []},
            "notes": [VALUE_NOTE, LP_NOTE],
        }

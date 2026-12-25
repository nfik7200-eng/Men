"""Trader lens: smart-money flow, DEX slippage, fractional-Kelly sizing, and setup tracker."""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

FlowRegime = Literal["ACCUMULATION", "NEUTRAL", "DISTRIBUTION", "EXIT_LIQUIDITY_TRAP"]
SetupDirection = Literal["LONG", "SHORT", "WATCH"]
SetupStatus = Literal["PLANNED", "ACTIVE", "CLOSED_WIN", "CLOSED_LOSS", "CANCELLED"]

VALID_DIRECTIONS = frozenset({"LONG", "SHORT", "WATCH"})
VALID_SETUP_STATUSES = frozenset({"PLANNED", "ACTIVE", "CLOSED_WIN", "CLOSED_LOSS", "CANCELLED"})


@dataclass(frozen=True, slots=True)
class SmartMoneyEvent:
    wallet: str
    side: Literal["BUY", "SELL"]
    amount_usd: float
    is_smart_money: bool = True
    timestamp_s: float = 0.0


@dataclass(frozen=True, slots=True)
class SmartMoneyFlowAnalysis:
    regime: FlowRegime
    smart_buy_usd: float
    smart_sell_usd: float
    smart_net_usd: float
    smart_net_ratio: float
    retail_net_usd: float
    whale_divergence: float
    estimated_slippage_bps: float
    notes: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "regime": self.regime,
            "smart_buy_usd": round(self.smart_buy_usd, 2),
            "smart_sell_usd": round(self.smart_sell_usd, 2),
            "smart_net_usd": round(self.smart_net_usd, 2),
            "smart_net_ratio": round(self.smart_net_ratio, 4),
            "retail_net_usd": round(self.retail_net_usd, 2),
            "whale_divergence": round(self.whale_divergence, 4),
            "estimated_slippage_bps": round(self.estimated_slippage_bps, 2),
            "notes": list(self.notes),
        }


@dataclass(frozen=True, slots=True)
class PositionSizeResult:
    position_usd: float
    units: float
    risk_usd: float
    kelly_pct: float
    effective_risk_pct: float
    effective_rr: float
    expected_value_r: float
    estimated_slippage_bps: float | None
    warnings: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "position_usd": round(self.position_usd, 2),
            "units": round(self.units, 8),
            "risk_usd": round(self.risk_usd, 2),
            "kelly_pct": round(self.kelly_pct, 6),
            "effective_risk_pct": round(self.effective_risk_pct, 6),
            "effective_rr": round(self.effective_rr, 4),
            "expected_value_r": round(self.expected_value_r, 4),
            "estimated_slippage_bps": (
                round(self.estimated_slippage_bps, 2)
                if self.estimated_slippage_bps is not None
                else None
            ),
            "warnings": list(self.warnings),
        }


def estimate_slippage_bps(order_size_usd: float, pool_liquidity_usd: float) -> float:
    """Estimate constant-product AMM price impact in basis points (100 bps = 1%)."""
    if order_size_usd <= 0:
        return 0.0
    if pool_liquidity_usd <= 0:
        return 10_000.0
    one_side_reserve = pool_liquidity_usd / 2.0
    impact = order_size_usd / (one_side_reserve + order_size_usd)
    return min(10_000.0, impact * 10_000.0)


def _coerce_flow_event(item: SmartMoneyEvent | Mapping[str, Any]) -> SmartMoneyEvent:
    if isinstance(item, SmartMoneyEvent):
        return item
    side_raw = str(item.get("side", "BUY")).strip().upper()
    side: Literal["BUY", "SELL"] = "SELL" if side_raw == "SELL" else "BUY"
    return SmartMoneyEvent(
        wallet=str(item.get("wallet", "")).strip().lower(),
        side=side,
        amount_usd=max(0.0, float(item.get("amount_usd", 0.0))),
        is_smart_money=bool(item.get("is_smart_money", True)),
        timestamp_s=float(item.get("timestamp_s", 0.0)),
    )


def analyze_smart_money_flow(
    events: Sequence[SmartMoneyEvent | Mapping[str, Any]],
    pool_liquidity_usd: float,
    order_size_usd: float,
) -> SmartMoneyFlowAnalysis:
    """Score smart-money accumulation vs distribution, whale divergence, and DEX slippage."""
    norm = [_coerce_flow_event(e) for e in events]
    smart_buy = sum(e.amount_usd for e in norm if e.is_smart_money and e.side == "BUY")
    smart_sell = sum(e.amount_usd for e in norm if e.is_smart_money and e.side == "SELL")
    retail_buy = sum(e.amount_usd for e in norm if not e.is_smart_money and e.side == "BUY")
    retail_sell = sum(e.amount_usd for e in norm if not e.is_smart_money and e.side == "SELL")

    smart_total = smart_buy + smart_sell
    retail_total = retail_buy + retail_sell
    smart_net = smart_buy - smart_sell
    retail_net = retail_buy - retail_sell

    smart_net_ratio = (smart_net / smart_total) if smart_total > 0 else 0.0
    retail_net_ratio = (retail_net / retail_total) if retail_total > 0 else 0.0
    # Positive divergence: smart money accumulating while retail sells.
    # Negative divergence: smart money dumping into retail buying.
    whale_divergence = smart_net_ratio - retail_net_ratio

    slippage_bps = estimate_slippage_bps(order_size_usd, pool_liquidity_usd)
    notes: list[str] = []

    heavy_dump_into_retail = smart_net_ratio <= -0.35 and retail_net > 0
    heavy_dump_vs_liq = pool_liquidity_usd > 0 and (-smart_net / pool_liquidity_usd) >= 0.25

    regime: FlowRegime
    if heavy_dump_into_retail or heavy_dump_vs_liq:
        regime = "EXIT_LIQUIDITY_TRAP"
        notes.append("Smart money is aggressively distributing into retail demand or thin pool depth")
    elif smart_net_ratio >= 0.25:
        regime = "ACCUMULATION"
        notes.append("Net smart-money inflow indicates accumulation")
    elif smart_net_ratio <= -0.25:
        regime = "DISTRIBUTION"
        notes.append("Net smart-money outflow indicates distribution")
    else:
        regime = "NEUTRAL"
        notes.append("Balanced smart-money buy/sell flow")

    if slippage_bps >= 200.0:
        notes.append(f"High execution slippage ({slippage_bps:.1f} bps); split order or reduce size")
    elif slippage_bps >= 50.0:
        notes.append(f"Moderate DEX slippage ({slippage_bps:.1f} bps)")

    return SmartMoneyFlowAnalysis(
        regime=regime,
        smart_buy_usd=smart_buy,
        smart_sell_usd=smart_sell,
        smart_net_usd=smart_net,
        smart_net_ratio=smart_net_ratio,
        retail_net_usd=retail_net,
        whale_divergence=whale_divergence,
        estimated_slippage_bps=slippage_bps,
        notes=tuple(notes),
    )


def calculate_position_size(
    equity_usd: float,
    entry_price: float,
    stop_price: float,
    win_rate: float,
    avg_rr: float,
    max_risk_pct: float = 0.02,
    kelly_fraction: float = 0.25,
    pool_liquidity_usd: float | None = None,
    max_slippage_bps: float = 100.0,
) -> PositionSizeResult:
    """Fractional-Kelly position sizing capped by max risk %, equity, and DEX liquidity."""
    if equity_usd <= 0:
        raise ValueError("equity_usd must be positive")
    if entry_price <= 0 or stop_price <= 0:
        raise ValueError("entry_price and stop_price must be positive")
    if abs(entry_price - stop_price) < 1e-12:
        raise ValueError("stop_price must differ from entry_price")
    if not (0.0 <= win_rate <= 1.0):
        raise ValueError("win_rate must be in [0, 1]")
    if avg_rr <= 0:
        raise ValueError("avg_rr must be positive")
    if not (0.0 < max_risk_pct <= 1.0):
        raise ValueError("max_risk_pct must be in (0, 1]")
    if not (0.0 < kelly_fraction <= 1.0):
        raise ValueError("kelly_fraction must be in (0, 1]")

    warnings: list[str] = []
    full_kelly = win_rate - ((1.0 - win_rate) / avg_rr)
    kelly_pct = max(0.0, full_kelly * kelly_fraction)
    ev_r = (win_rate * avg_rr) - (1.0 - win_rate)
    stop_dist_pct = abs(entry_price - stop_price) / entry_price

    if kelly_pct <= 0.0:
        warnings.append("Non-positive Kelly edge (EV <= 0R); position sized to 0")
        return PositionSizeResult(
            position_usd=0.0,
            units=0.0,
            risk_usd=0.0,
            kelly_pct=0.0,
            effective_risk_pct=0.0,
            effective_rr=avg_rr,
            expected_value_r=ev_r,
            estimated_slippage_bps=0.0 if pool_liquidity_usd is not None else None,
            warnings=tuple(warnings),
        )

    effective_risk_pct = min(max_risk_pct, kelly_pct)
    if kelly_pct > max_risk_pct:
        warnings.append(
            f"Fractional Kelly ({kelly_pct * 100:.2f}%) capped at max_risk_pct ({max_risk_pct * 100:.2f}%)"
        )

    risk_budget_usd = equity_usd * effective_risk_pct
    position_usd = risk_budget_usd / stop_dist_pct

    if position_usd > equity_usd:
        position_usd = equity_usd
        warnings.append("Position capped at 100% of account equity (no implicit leverage)")

    est_slippage: float | None = None
    effective_rr = avg_rr
    if pool_liquidity_usd is not None:
        if pool_liquidity_usd <= 0:
            position_usd = 0.0
            est_slippage = 10_000.0
            warnings.append("Zero pool liquidity; position sized to 0")
        else:
            s_bps = max(1.0, min(9999.0, float(max_slippage_bps)))
            max_liq_order = (pool_liquidity_usd / 2.0) * (s_bps / (10_000.0 - s_bps))
            if position_usd > max_liq_order:
                position_usd = max_liq_order
                warnings.append(
                    f"Position capped at ${max_liq_order:,.2f} to stay within {s_bps:.0f} bps DEX slippage budget"
                )
            est_slippage = estimate_slippage_bps(position_usd, pool_liquidity_usd)
            # Round-trip slippage reduces net reward relative to stop distance
            round_trip_slip_pct = (2.0 * est_slippage) / 10_000.0
            slip_in_r = round_trip_slip_pct / stop_dist_pct
            effective_rr = max(0.0, avg_rr - slip_in_r)

    risk_usd = position_usd * stop_dist_pct
    effective_risk_pct = risk_usd / equity_usd
    units = position_usd / entry_price
    ev_r = (win_rate * effective_rr) - (1.0 - win_rate)

    return PositionSizeResult(
        position_usd=position_usd,
        units=units,
        risk_usd=risk_usd,
        kelly_pct=kelly_pct,
        effective_risk_pct=effective_risk_pct,
        effective_rr=effective_rr,
        expected_value_r=ev_r,
        estimated_slippage_bps=est_slippage,
        warnings=tuple(warnings),
    )


class TradeSetupTracker:
    """SQLite-persisted trade setup log and R-multiple expectancy analytics."""

    def __init__(self, db_path: Path) -> None:
        self._db_path = Path(db_path)
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS trade_setups (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    symbol TEXT NOT NULL,
                    chain TEXT NOT NULL,
                    direction TEXT NOT NULL CHECK (direction IN ('LONG', 'SHORT', 'WATCH')),
                    entry_price REAL NOT NULL,
                    stop_price REAL NOT NULL,
                    target_price REAL NOT NULL,
                    status TEXT NOT NULL DEFAULT 'PLANNED'
                        CHECK (status IN ('PLANNED', 'ACTIVE', 'CLOSED_WIN', 'CLOSED_LOSS', 'CANCELLED')),
                    realized_r REAL,
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        entry = float(row["entry_price"])
        stop = float(row["stop_price"])
        target = float(row["target_price"])
        risk = abs(entry - stop)
        planned_rr = round(abs(target - entry) / risk, 3) if risk > 0 else 0.0
        return {
            "id": int(row["id"]),
            "symbol": str(row["symbol"]),
            "chain": str(row["chain"]),
            "direction": str(row["direction"]),
            "entry_price": entry,
            "stop_price": stop,
            "target_price": target,
            "planned_rr": planned_rr,
            "status": str(row["status"]),
            "realized_r": float(row["realized_r"]) if row["realized_r"] is not None else None,
            "notes": str(row["notes"]),
            "created_at": str(row["created_at"]),
            "updated_at": str(row["updated_at"]),
        }

    def create(
        self,
        *,
        symbol: str,
        chain: str,
        direction: SetupDirection,
        entry_price: float,
        stop_price: float,
        target_price: float,
        status: SetupStatus = "PLANNED",
        realized_r: float | None = None,
        notes: str = "",
    ) -> dict[str, Any]:
        if direction not in VALID_DIRECTIONS:
            raise ValueError(f"invalid direction: {direction}")
        if status not in VALID_SETUP_STATUSES:
            raise ValueError(f"invalid status: {status}")
        if entry_price <= 0 or stop_price <= 0 or target_price <= 0:
            raise ValueError("entry_price, stop_price, and target_price must be positive")
        now = datetime.now(UTC).isoformat()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO trade_setups (
                    symbol, chain, direction, entry_price, stop_price, target_price,
                    status, realized_r, notes, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    symbol.strip().upper(),
                    chain.strip().lower(),
                    direction,
                    float(entry_price),
                    float(stop_price),
                    float(target_price),
                    status,
                    float(realized_r) if realized_r is not None else None,
                    notes.strip(),
                    now,
                    now,
                ),
            )
            row_id = int(cur.lastrowid or 0)
            row = conn.execute(
                "SELECT * FROM trade_setups WHERE id = ?", (row_id,)
            ).fetchone()
        assert row is not None
        return self._row_to_dict(row)

    def get(self, setup_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM trade_setups WHERE id = ?", (int(setup_id),)
            ).fetchone()
        return self._row_to_dict(row) if row is not None else None

    def list(
        self,
        *,
        status: str | None = None,
        symbol: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(status.strip().upper())
        if symbol:
            clauses.append("symbol = ?")
            params.append(symbol.strip().upper())
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, min(500, int(limit))))
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM trade_setups {where} ORDER BY id DESC LIMIT ?",
                params,
            ).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def update(
        self,
        setup_id: int,
        *,
        status: SetupStatus | None = None,
        realized_r: float | None = None,
        notes: str | None = None,
        entry_price: float | None = None,
        stop_price: float | None = None,
        target_price: float | None = None,
    ) -> dict[str, Any] | None:
        existing = self.get(setup_id)
        if existing is None:
            return None
        updates: list[str] = []
        params: list[Any] = []
        if status is not None:
            if status not in VALID_SETUP_STATUSES:
                raise ValueError(f"invalid status: {status}")
            updates.append("status = ?")
            params.append(status)
        if realized_r is not None:
            updates.append("realized_r = ?")
            params.append(float(realized_r))
        if notes is not None:
            updates.append("notes = ?")
            params.append(notes.strip())
        if entry_price is not None:
            updates.append("entry_price = ?")
            params.append(float(entry_price))
        if stop_price is not None:
            updates.append("stop_price = ?")
            params.append(float(stop_price))
        if target_price is not None:
            updates.append("target_price = ?")
            params.append(float(target_price))
        if not updates:
            return existing
        updates.append("updated_at = ?")
        params.append(datetime.now(UTC).isoformat())
        params.append(int(setup_id))
        with self._connect() as conn:
            conn.execute(
                f"UPDATE trade_setups SET {', '.join(updates)} WHERE id = ?",
                params,
            )
            row = conn.execute(
                "SELECT * FROM trade_setups WHERE id = ?", (int(setup_id),)
            ).fetchone()
        return self._row_to_dict(row) if row is not None else None

    def performance_metrics(self) -> dict[str, Any]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT status, realized_r FROM trade_setups
                WHERE realized_r IS NOT NULL AND status IN ('CLOSED_WIN', 'CLOSED_LOSS')
                ORDER BY id ASC
                """
            ).fetchall()

        rs = [float(r["realized_r"]) for r in rows]
        if not rs:
            return {
                "closed_trades": 0,
                "wins": 0,
                "losses": 0,
                "win_rate": None,
                "expectancy_r": 0.0,
                "profit_factor": None,
                "max_drawdown_r": 0.0,
                "total_r": 0.0,
            }

        wins = sum(1 for r in rs if r > 0)
        losses = sum(1 for r in rs if r < 0)
        gross_profit = sum(r for r in rs if r > 0)
        gross_loss = abs(sum(r for r in rs if r < 0))
        profit_factor = round(gross_profit / gross_loss, 4) if gross_loss > 0 else None

        cum = 0.0
        peak = 0.0
        max_dd = 0.0
        for r in rs:
            cum += r
            if cum > peak:
                peak = cum
            dd = peak - cum
            if dd > max_dd:
                max_dd = dd

        return {
            "closed_trades": len(rs),
            "wins": wins,
            "losses": losses,
            "win_rate": round(wins / len(rs), 4),
            "expectancy_r": round(sum(rs) / len(rs), 4),
            "profit_factor": profit_factor,
            "max_drawdown_r": round(max_dd, 4),
            "total_r": round(sum(rs), 4),
        }

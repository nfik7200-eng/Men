"""Investor lens: tokenomics / unlock-overhang analysis and persisted Thesis Journal."""

from __future__ import annotations

import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

ValuationStance = Literal["ASYMMETRIC", "FAIR", "STRETCHED", "DILUTIVE_TRAP"]
ThesisStatus = Literal["OPEN", "VALIDATED", "INVALIDATED", "CLOSED"]

VALID_THESIS_STATUSES = frozenset({"OPEN", "VALIDATED", "INVALIDATED", "CLOSED"})


@dataclass(frozen=True, slots=True)
class TokenomicsSnapshot:
    symbol: str
    circulating_supply: float
    total_supply: float
    price_usd: float
    unlock_12m_tokens: float = 0.0
    tvl_usd: float = 0.0
    annualized_revenue_usd: float = 0.0
    treasury_runway_months: float | None = None


@dataclass(frozen=True, slots=True)
class TokenomicsAnalysis:
    symbol: str
    market_cap_usd: float
    fdv_usd: float
    circulating_float_pct: float
    fdv_to_mcap_ratio: float
    dilution_overhang_12m_pct: float
    tvl_to_fdv_multiple: float
    revenue_to_fdv_yield_pct: float
    fundamental_quality_score: float
    valuation_stance: ValuationStance
    thesis_factors: tuple[str, ...]
    risk_factors: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbol": self.symbol,
            "market_cap_usd": round(self.market_cap_usd, 2),
            "fdv_usd": round(self.fdv_usd, 2),
            "circulating_float_pct": round(self.circulating_float_pct, 2),
            "fdv_to_mcap_ratio": round(self.fdv_to_mcap_ratio, 3),
            "dilution_overhang_12m_pct": round(self.dilution_overhang_12m_pct, 2),
            "tvl_to_fdv_multiple": round(self.tvl_to_fdv_multiple, 4),
            "revenue_to_fdv_yield_pct": round(self.revenue_to_fdv_yield_pct, 2),
            "fundamental_quality_score": round(self.fundamental_quality_score, 2),
            "valuation_stance": self.valuation_stance,
            "thesis_factors": list(self.thesis_factors),
            "risk_factors": list(self.risk_factors),
        }


def _coerce_tokenomics(snapshot: TokenomicsSnapshot | Mapping[str, Any]) -> TokenomicsSnapshot:
    if isinstance(snapshot, TokenomicsSnapshot):
        return snapshot
    runway = snapshot.get("treasury_runway_months")
    return TokenomicsSnapshot(
        symbol=str(snapshot.get("symbol", "UNKNOWN")).strip().upper(),
        circulating_supply=float(snapshot["circulating_supply"]),
        total_supply=float(snapshot["total_supply"]),
        price_usd=float(snapshot["price_usd"]),
        unlock_12m_tokens=float(snapshot.get("unlock_12m_tokens", 0.0)),
        tvl_usd=float(snapshot.get("tvl_usd", 0.0)),
        annualized_revenue_usd=float(snapshot.get("annualized_revenue_usd", 0.0)),
        treasury_runway_months=float(runway) if runway is not None else None,
    )


def analyze_tokenomics(snapshot: TokenomicsSnapshot | Mapping[str, Any]) -> TokenomicsAnalysis:
    """Compute float, FDV/MCap overhang, TVL/FDV, revenue yield, and fundamental quality score."""
    s = _coerce_tokenomics(snapshot)
    if s.total_supply <= 0 or s.circulating_supply <= 0 or s.price_usd <= 0:
        raise ValueError("circulating_supply, total_supply, and price_usd must be positive")
    if s.circulating_supply > s.total_supply * 1.0001:
        raise ValueError("circulating_supply cannot exceed total_supply")

    mcap = s.circulating_supply * s.price_usd
    fdv = s.total_supply * s.price_usd
    float_pct = min(100.0, (s.circulating_supply / s.total_supply) * 100.0)
    fdv_mcap = fdv / mcap
    dilution_pct = (max(0.0, s.unlock_12m_tokens) / s.circulating_supply) * 100.0
    tvl_fdv = max(0.0, s.tvl_usd) / fdv
    rev_yield_pct = (max(0.0, s.annualized_revenue_usd) / fdv) * 100.0

    thesis: list[str] = []
    risks: list[str] = []
    score = 50.0

    # Float health
    if float_pct >= 70.0:
        score += 15.0
        thesis.append(f"High circulating float ({float_pct:.1f}%) limits insider unlock overhang")
    elif float_pct >= 40.0:
        score += 6.0
        thesis.append(f"Healthy circulating float ({float_pct:.1f}%)")
    elif float_pct < 20.0:
        score -= 18.0
        risks.append(f"Low-float / high-FDV structure ({float_pct:.1f}% float, {fdv_mcap:.1f}x FDV/MCap)")
    else:
        score -= 6.0
        risks.append(f"Moderate float ({float_pct:.1f}%, {fdv_mcap:.1f}x FDV/MCap)")

    # 12-month dilution overhang
    if dilution_pct <= 5.0:
        score += 12.0
        thesis.append(f"Minimal 12-month supply dilution ({dilution_pct:.1f}%)")
    elif dilution_pct <= 15.0:
        score += 4.0
        thesis.append(f"Manageable 12-month unlock/emission overhang ({dilution_pct:.1f}%)")
    elif dilution_pct >= 50.0:
        score -= 22.0
        risks.append(f"Severe 12-month dilution overhang ({dilution_pct:.1f}% of circulating supply)")
    elif dilution_pct >= 25.0:
        score -= 12.0
        risks.append(f"Heavy 12-month unlock overhang ({dilution_pct:.1f}% of circulating supply)")

    # TVL / FDV backing
    if tvl_fdv >= 1.0:
        score += 13.0
        thesis.append(f"Strong TVL backing relative to FDV ({tvl_fdv:.2f}x TVL/FDV)")
    elif tvl_fdv >= 0.35:
        score += 6.0
        thesis.append(f"Solid TVL/FDV multiple ({tvl_fdv:.2f}x)")
    elif s.tvl_usd > 0 and tvl_fdv < 0.10:
        score -= 6.0
        risks.append(f"Thin TVL relative to FDV ({tvl_fdv:.2f}x TVL/FDV)")

    # Annualized revenue yield on FDV
    if rev_yield_pct >= 8.0:
        score += 15.0
        thesis.append(f"Strong cash-flow yield ({rev_yield_pct:.2f}% annualized revenue/FDV)")
    elif rev_yield_pct >= 3.0:
        score += 8.0
        thesis.append(f"Meaningful protocol revenue yield ({rev_yield_pct:.2f}% revenue/FDV)")
    elif rev_yield_pct == 0.0:
        score -= 6.0
        risks.append("No annualized protocol revenue reported")

    # Treasury runway (optional)
    if s.treasury_runway_months is not None:
        if s.treasury_runway_months >= 24.0:
            score += 5.0
            thesis.append(f"Long treasury runway ({s.treasury_runway_months:.0f} months)")
        elif s.treasury_runway_months < 9.0:
            score -= 8.0
            risks.append(f"Short treasury runway ({s.treasury_runway_months:.0f} months)")

    score = max(0.0, min(100.0, score))

    stance: ValuationStance
    if dilution_pct >= 50.0 or (float_pct < 20.0 and fdv_mcap >= 5.0):
        stance = "DILUTIVE_TRAP"
    elif score >= 70.0:
        stance = "ASYMMETRIC"
    elif score >= 45.0:
        stance = "FAIR"
    else:
        stance = "STRETCHED"

    return TokenomicsAnalysis(
        symbol=s.symbol,
        market_cap_usd=mcap,
        fdv_usd=fdv,
        circulating_float_pct=float_pct,
        fdv_to_mcap_ratio=fdv_mcap,
        dilution_overhang_12m_pct=dilution_pct,
        tvl_to_fdv_multiple=tvl_fdv,
        revenue_to_fdv_yield_pct=rev_yield_pct,
        fundamental_quality_score=score,
        valuation_stance=stance,
        thesis_factors=tuple(thesis),
        risk_factors=tuple(risks),
    )


class ThesisJournal:
    """SQLite-persisted investment thesis and post-mortem journal."""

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
                CREATE TABLE IF NOT EXISTS investment_theses (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    asset_symbol TEXT NOT NULL,
                    chain TEXT NOT NULL,
                    entry_thesis TEXT NOT NULL,
                    invalidation_criteria TEXT NOT NULL,
                    catalyst_timeline TEXT NOT NULL DEFAULT '',
                    conviction INTEGER NOT NULL CHECK (conviction BETWEEN 1 AND 5),
                    status TEXT NOT NULL DEFAULT 'OPEN'
                        CHECK (status IN ('OPEN', 'VALIDATED', 'INVALIDATED', 'CLOSED')),
                    outcome_notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )

    @staticmethod
    def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": int(row["id"]),
            "asset_symbol": str(row["asset_symbol"]),
            "chain": str(row["chain"]),
            "entry_thesis": str(row["entry_thesis"]),
            "invalidation_criteria": str(row["invalidation_criteria"]),
            "catalyst_timeline": str(row["catalyst_timeline"]),
            "conviction": int(row["conviction"]),
            "status": str(row["status"]),
            "outcome_notes": str(row["outcome_notes"]),
            "created_at": str(row["created_at"]),
            "updated_at": str(row["updated_at"]),
        }

    def create(
        self,
        *,
        asset_symbol: str,
        chain: str,
        entry_thesis: str,
        invalidation_criteria: str,
        catalyst_timeline: str = "",
        conviction: int = 3,
        status: ThesisStatus = "OPEN",
        outcome_notes: str = "",
    ) -> dict[str, Any]:
        if not 1 <= int(conviction) <= 5:
            raise ValueError("conviction must be between 1 and 5")
        if status not in VALID_THESIS_STATUSES:
            raise ValueError(f"invalid status: {status}")
        now = datetime.now(UTC).isoformat()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO investment_theses (
                    asset_symbol, chain, entry_thesis, invalidation_criteria,
                    catalyst_timeline, conviction, status, outcome_notes,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    asset_symbol.strip().upper(),
                    chain.strip().lower(),
                    entry_thesis.strip(),
                    invalidation_criteria.strip(),
                    catalyst_timeline.strip(),
                    int(conviction),
                    status,
                    outcome_notes.strip(),
                    now,
                    now,
                ),
            )
            row_id = int(cur.lastrowid or 0)
            row = conn.execute(
                "SELECT * FROM investment_theses WHERE id = ?", (row_id,)
            ).fetchone()
        assert row is not None
        return self._row_to_dict(row)

    def get(self, thesis_id: int) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM investment_theses WHERE id = ?", (int(thesis_id),)
            ).fetchone()
        return self._row_to_dict(row) if row is not None else None

    def list(
        self,
        *,
        status: str | None = None,
        asset_symbol: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if status:
            clauses.append("status = ?")
            params.append(status.strip().upper())
        if asset_symbol:
            clauses.append("asset_symbol = ?")
            params.append(asset_symbol.strip().upper())
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, min(500, int(limit))))
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM investment_theses {where} ORDER BY id DESC LIMIT ?",
                params,
            ).fetchall()
        return [self._row_to_dict(r) for r in rows]

    def update(
        self,
        thesis_id: int,
        *,
        entry_thesis: str | None = None,
        invalidation_criteria: str | None = None,
        catalyst_timeline: str | None = None,
        conviction: int | None = None,
        status: ThesisStatus | None = None,
        outcome_notes: str | None = None,
    ) -> dict[str, Any] | None:
        existing = self.get(thesis_id)
        if existing is None:
            return None
        updates: list[str] = []
        params: list[Any] = []
        if entry_thesis is not None:
            updates.append("entry_thesis = ?")
            params.append(entry_thesis.strip())
        if invalidation_criteria is not None:
            updates.append("invalidation_criteria = ?")
            params.append(invalidation_criteria.strip())
        if catalyst_timeline is not None:
            updates.append("catalyst_timeline = ?")
            params.append(catalyst_timeline.strip())
        if conviction is not None:
            if not 1 <= int(conviction) <= 5:
                raise ValueError("conviction must be between 1 and 5")
            updates.append("conviction = ?")
            params.append(int(conviction))
        if status is not None:
            if status not in VALID_THESIS_STATUSES:
                raise ValueError(f"invalid status: {status}")
            updates.append("status = ?")
            params.append(status)
        if outcome_notes is not None:
            updates.append("outcome_notes = ?")
            params.append(outcome_notes.strip())
        if not updates:
            return existing
        updates.append("updated_at = ?")
        params.append(datetime.now(UTC).isoformat())
        params.append(int(thesis_id))
        with self._connect() as conn:
            conn.execute(
                f"UPDATE investment_theses SET {', '.join(updates)} WHERE id = ?",
                params,
            )
            row = conn.execute(
                "SELECT * FROM investment_theses WHERE id = ?", (int(thesis_id),)
            ).fetchone()
        return self._row_to_dict(row) if row is not None else None

    def close(
        self,
        thesis_id: int,
        *,
        status: Literal["VALIDATED", "INVALIDATED", "CLOSED"],
        outcome_notes: str = "",
    ) -> dict[str, Any] | None:
        return self.update(thesis_id, status=status, outcome_notes=outcome_notes)

    def summary_stats(self) -> dict[str, Any]:
        with self._connect() as conn:
            rows = conn.execute("SELECT conviction, status FROM investment_theses").fetchall()
        counts = {"OPEN": 0, "VALIDATED": 0, "INVALIDATED": 0, "CLOSED": 0}
        by_conv: dict[int, dict[str, int]] = {
            c: {"total": 0, "validated": 0, "invalidated": 0, "open": 0, "closed": 0}
            for c in range(1, 6)
        }
        for r in rows:
            st = str(r["status"])
            conv = int(r["conviction"])
            counts[st] = counts.get(st, 0) + 1
            bucket = by_conv[conv]
            bucket["total"] += 1
            bucket[st.lower()] += 1

        resolved = counts["VALIDATED"] + counts["INVALIDATED"]
        win_rate = round(counts["VALIDATED"] / resolved, 4) if resolved > 0 else None

        by_conviction_out: dict[str, Any] = {}
        for c, b in by_conv.items():
            c_res = b["validated"] + b["invalidated"]
            by_conviction_out[str(c)] = {
                **b,
                "accuracy": round(b["validated"] / c_res, 4) if c_res > 0 else None,
            }

        return {
            "total": len(rows),
            "open": counts["OPEN"],
            "validated": counts["VALIDATED"],
            "invalidated": counts["INVALIDATED"],
            "closed": counts["CLOSED"],
            "resolved": resolved,
            "win_rate": win_rate,
            "by_conviction": by_conviction_out,
        }

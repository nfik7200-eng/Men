"""Blockchain & Wallet Detective API routes."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from bip.api.deps import Context, WritableContext
from bip.db.repository import canonical_address
from bip.intel.detective import WalletDetective

router = APIRouter(prefix="/detective", tags=["detective"])


class OpenCaseRequest(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    max_hops: int = Field(default=3, ge=1, le=5)


@router.get("/wallets/{chain}/{address}/case-file")
def get_wallet_case_file(
    chain: str,
    address: str,
    ctx: Context,
    max_hops: int = Query(default=3, ge=1, le=5),
    direction: Literal["inbound", "outbound", "both"] = Query(default="both"),
) -> dict[str, Any]:
    """Build a unified per-wallet Detective Case File (risk, patterns, multi-hop flows, cluster)."""
    return WalletDetective(ctx.repo).build_case_file(
        chain, address, max_hops=max_hops, direction=direction
    )


@router.get("/wallets/{chain}/{address}/trace")
def get_wallet_money_flow_trace(
    chain: str,
    address: str,
    ctx: Context,
    max_hops: int = Query(default=3, ge=1, le=5),
    direction: Literal["inbound", "outbound", "both"] = Query(default="both"),
) -> dict[str, Any]:
    """Trace multi-hop funding (inbound) and cash-out (outbound) money flows with timestamps."""
    return WalletDetective(ctx.repo).trace_money_flow(
        chain, address, direction=direction, max_hops=max_hops
    )


@router.get("/wallets/{chain}/{address}/patterns")
def get_wallet_suspicious_patterns(
    chain: str,
    address: str,
    ctx: Context,
    max_hops: int = Query(default=3, ge=1, le=5),
) -> dict[str, Any]:
    """Run all forensic suspicious-pattern detectors on a wallet."""
    det = WalletDetective(ctx.repo)
    trace = det.trace_money_flow(chain, address, direction="both", max_hops=max_hops)
    patterns = det.detect_suspicious_patterns(chain, address, trace_data=trace)
    return {"chain": trace["chain"], "address": trace["address"], "patterns": patterns}


@router.get("/wallets/{chain}/{address}/cluster")
def get_wallet_cluster_and_counterparties(
    chain: str,
    address: str,
    ctx: Context,
    limit: int = Query(default=25, ge=1, le=100),
) -> dict[str, Any]:
    """Return top counterparties and linked/clustered wallets with link reasons."""
    return WalletDetective(ctx.repo).analyze_counterparties_and_cluster(chain, address, limit=limit)


@router.get("/suspects")
def get_detective_suspects(
    ctx: Context,
    chain: str | None = Query(default=None),
    limit: int = Query(default=15, ge=1, le=50),
) -> dict[str, Any]:
    """Surface top suspicious wallets across stored signals and active transfers."""
    items = WalletDetective(ctx.repo).scan_suspects(chain=chain, limit=limit)
    return {"chain": chain or "all", "count": len(items), "items": items}


@router.post("/wallets/{chain}/{address}/open-case", status_code=201)
def open_detective_case(
    chain: str,
    address: str,
    body: OpenCaseRequest,
    ctx: WritableContext,
) -> dict[str, Any]:
    """Create a persistent investigation case pre-populated with Detective Case File findings."""
    det = WalletDetective(ctx.repo)
    cf = det.build_case_file(chain, address, max_hops=body.max_hops, direction="both")
    subj = cf["subject"]
    risk = cf["risk_assessment"]
    title = body.title or (
        f"Detective Case: {subj['address'][:10]}... ({subj['chain']}, {risk['risk_level']} risk {risk['risk_score']}/100)"
    )
    summary_lines = [
        f"Verdict: {risk['verdict']}",
        f"Roles: {', '.join(subj['roles']) or 'unclassified'}",
        f"Patterns detected: {len(cf['suspicious_patterns'])}",
        f"Linked wallets: {cf['linked_wallet_count']}",
    ]
    if risk["drivers"]:
        summary_lines.append("Risk drivers: " + "; ".join(risk["drivers"][:6]))
    inv = ctx.repo.create_investigation(
        title[:200],
        "\n".join(summary_lines),
        canonical_address(subj["chain"], subj["address"]),
    )
    return {
        "investigation_id": inv.id,
        "title": inv.title,
        "risk_score": risk["risk_score"],
        "risk_level": risk["risk_level"],
        "patterns_attached": len(cf["suspicious_patterns"]),
    }

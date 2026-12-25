"""Real historical/archive depth prober for configured Ethereum and Solana RPC providers.

Probes milestone historical positions across all healthy RPC providers and records structured
results in provider_probe_runs and provider_capability_observations so BIP knows each provider's
actual archival floor rather than guessing from documentation.
"""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import insert, select

from bip.core.logging import get_logger
from bip.db import schema
from bip.db.repository import Repository
from bip.db.types import utcnow
from bip.providers.registry import Registry
from bip.router.router import CallBudget, ProviderRouter, RoutingFailedError
from bip.rpc.jsonrpc import RpcError
from bip.rpc.transport import TransportError

log = get_logger("bip.archive_probe")

# Public Ethereum genesis-era address (Ethereum Foundation / vitalik.eth) for state archive checks
_ETH_STATE_ADDR = "0xd8da6bf26964af9d7eed9e03e53415d37aa96045"


@dataclass(slots=True)
class ProviderArchiveDepth:
    provider_id: str
    chain: str
    head: int | None = None
    oldest_block_or_slot_ok: int | None = None
    archive_state_supported: bool | None = None
    genesis_blocks_supported: bool = False
    milestones: list[dict[str, Any]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "provider_id": self.provider_id,
            "chain": self.chain,
            "head": self.head,
            "oldest_position_ok": self.oldest_block_or_slot_ok,
            "archive_state_supported": self.archive_state_supported,
            "genesis_blocks_supported": self.genesis_blocks_supported,
            "milestones": self.milestones,
            "errors": self.errors,
        }


def _classify_error(exc: Exception) -> tuple[str, int | None, str]:
    if isinstance(exc, RpcError):
        txt = str(exc).lower()
        if exc.code == -32001 or "cleaned up" in txt or "pruned" in txt or "missing trie node" in txt:
            return "pruned", exc.code, str(exc)[:200]
        if exc.code in (-32007, -32009) or "long-term storage" in txt or "skipped" in txt:
            return "skipped_or_missing", exc.code, str(exc)[:200]
        return "rpc_error", exc.code, str(exc)[:200]
    if isinstance(exc, TransportError):
        return "transport_error", None, str(exc)[:200]
    return type(exc).__name__, None, str(exc)[:200]


def probe_provider_archive_depths(
    router: ProviderRouter,
    repo: Repository,
    registry: Registry,
    *,
    chains: tuple[str, ...] = ("ethereum", "solana"),
    max_calls_per_provider: int = 10,
) -> dict[str, Any]:
    """Probe real historical depth for every eligible ETH and SOL provider and record in DB."""
    started = utcnow()
    t0 = time.monotonic()
    run_key = str(uuid.uuid4())
    results: list[ProviderArchiveDepth] = []
    total_requests = 0
    probed_ids: list[str] = []

    for chain in chains:
        method = "eth_getBlockByNumber" if chain == "ethereum" else "getBlock"
        eligible = router.eligible(chain, method)
        for spec in eligible:
            probed_ids.append(spec.id)
            depth = ProviderArchiveDepth(provider_id=spec.id, chain=chain)
            budget = CallBudget.create(max_calls_per_provider, 20.0)
            try:
                if chain == "ethereum":
                    out = router.call(chain, "eth_blockNumber", [], budget=budget, provider_id=spec.id)
                    total_requests += 1
                    head = int(str(out.result), 16)
                    depth.head = head
                    targets = [
                        ("head_minus_1k", max(1, head - 1_000)),
                        ("head_minus_100k", max(1, head - 100_000)),
                        ("head_minus_1m", max(1, head - 1_000_000)),
                        ("block_15m_2022", 15_000_000),
                        ("block_1m_2016", 1_000_000),
                        ("block_1_genesis", 1),
                    ]
                    for label, blk in targets:
                        if blk > head:
                            continue
                        try:
                            res = router.call(
                                chain,
                                "eth_getBlockByNumber",
                                [hex(blk), False],
                                budget=budget,
                                provider_id=spec.id,
                            )
                            total_requests += 1
                            ok = isinstance(res.result, dict) and bool(res.result.get("hash"))
                            depth.milestones.append(
                                {"label": label, "position": blk, "ok": ok, "kind": "ok" if ok else "empty"}
                            )
                            if ok:
                                if depth.oldest_block_or_slot_ok is None or blk < depth.oldest_block_or_slot_ok:
                                    depth.oldest_block_or_slot_ok = blk
                                if blk == 1:
                                    depth.genesis_blocks_supported = True
                        except Exception as exc:  # noqa: BLE001
                            kind, code, detail = _classify_error(exc)
                            depth.milestones.append(
                                {"label": label, "position": blk, "ok": False, "kind": kind, "code": code, "detail": detail}
                            )
                    # Archive state probe at block 1,000,000
                    try:
                        st = router.call(
                            chain,
                            "eth_getBalance",
                            [_ETH_STATE_ADDR, hex(1_000_000)],
                            budget=budget,
                            provider_id=spec.id,
                        )
                        total_requests += 1
                        depth.archive_state_supported = isinstance(st.result, str) and st.result.startswith("0x")
                    except Exception as exc:  # noqa: BLE001
                        kind, code, detail = _classify_error(exc)
                        depth.archive_state_supported = False
                        depth.errors.append(f"state_1m:{kind}:{detail[:80]}")
                else:
                    out = router.call(
                        chain, "getSlot", [{"commitment": "finalized"}], budget=budget, provider_id=spec.id
                    )
                    total_requests += 1
                    head = int(out.result)  # type: ignore[arg-type]
                    depth.head = head
                    targets = [
                        ("head_minus_10k", max(1, head - 10_000)),
                        ("head_minus_250k_1d", max(1, head - 250_000)),
                        ("head_minus_2m_9d", max(1, head - 2_000_000)),
                        ("head_minus_20m_90d", max(1, head - 20_000_000)),
                        ("slot_250m_2024", 250_000_000),
                        ("slot_100m_2021", 100_000_000),
                    ]
                    for label, sl in targets:
                        if sl > head:
                            continue
                        try:
                            res = router.call(
                                chain,
                                "getBlock",
                                [sl, {"encoding": "json", "transactionDetails": "none", "rewards": False, "maxSupportedTransactionVersion": 0}],
                                budget=budget,
                                provider_id=spec.id,
                            )
                            total_requests += 1
                            ok = isinstance(res.result, dict) and bool(res.result.get("blockhash"))
                            depth.milestones.append(
                                {"label": label, "position": sl, "ok": ok, "kind": "ok" if ok else "empty"}
                            )
                            if ok:
                                if depth.oldest_block_or_slot_ok is None or sl < depth.oldest_block_or_slot_ok:
                                    depth.oldest_block_or_slot_ok = sl
                        except Exception as exc:  # noqa: BLE001
                            kind, code, detail = _classify_error(exc)
                            depth.milestones.append(
                                {"label": label, "position": sl, "ok": False, "kind": kind, "code": code, "detail": detail}
                            )
            except Exception as exc:  # noqa: BLE001
                kind, _code, detail = _classify_error(exc)
                depth.errors.append(f"head:{kind}:{detail[:120]}")
            results.append(depth)

    duration_ms = int((time.monotonic() - t0) * 1000)
    finished = utcnow()
    summary = {
        "providers_probed": len(results),
        "eth_genesis_providers": [r.provider_id for r in results if r.chain == "ethereum" and r.genesis_blocks_supported],
        "eth_archive_state_providers": [r.provider_id for r in results if r.chain == "ethereum" and r.archive_state_supported],
        "sol_deepest_provider": min(
            (r for r in results if r.chain == "solana" and r.oldest_block_or_slot_ok is not None),
            key=lambda r: r.oldest_block_or_slot_ok or 10**18,
            default=None,
        ),
    }
    if summary["sol_deepest_provider"] is not None:
        deep = summary["sol_deepest_provider"]
        summary["sol_deepest_provider"] = {"provider_id": deep.provider_id, "oldest_slot": deep.oldest_block_or_slot_ok}

    # Persist into provider_probe_runs and provider_capability_observations
    pr = schema.provider_probe_runs
    pco = schema.provider_capability_observations
    with repo.transaction() as conn:
        run_res = conn.execute(
            insert(pr).values(
                run_key=run_key,
                started_at=started,
                finished_at=finished,
                mode="archive_depth",
                data_origin="live_rpc",
                providers_json=json.dumps(probed_ids),
                capabilities_json=json.dumps(["archive_depth_blocks", "archive_depth_state", "archive_depth_slots"]),
                budget_json=json.dumps({"max_calls_per_provider": max_calls_per_provider}),
                requests_used=total_requests,
                requests_skipped=0,
                duration_ms=duration_ms,
                status="completed",
                summary_json=json.dumps(summary),
                failure_summary=None,
            )
        )
        run_id = int(run_res.inserted_primary_key[0])
        for r in results:
            spec = registry.get(r.provider_id)
            cap = "archive_depth_blocks" if r.chain == "ethereum" else "archive_depth_slots"
            method = "eth_getBlockByNumber" if r.chain == "ethereum" else "getBlock"
            status = "supported" if r.oldest_block_or_slot_ok is not None else ("inconclusive" if r.errors else "unsupported")
            conn_state = "reachable" if r.head is not None else "provider_error"
            expl = (
                f"head={r.head}, oldest_ok={r.oldest_block_or_slot_ok}, "
                f"genesis={r.genesis_blocks_supported}, archive_state={r.archive_state_supported}"
            )
            conn.execute(
                insert(pco).values(
                    run_id=run_id,
                    provider_id=r.provider_id,
                    chain=r.chain,
                    network=getattr(spec, "network", "mainnet"),
                    infrastructure=getattr(spec, "infrastructure", None),
                    capability=cap,
                    method=method,
                    status=status,
                    connectivity=conn_state,
                    failure_kind=None if r.oldest_block_or_slot_ok is not None else "pruned_or_error",
                    environment_restricted=False,
                    explanation=expl[:500],
                    http_status=200 if r.head is not None else None,
                    rpc_error_code=None,
                    latency_ms=None,
                    response_bytes=None,
                    validation="passed" if r.oldest_block_or_slot_ok is not None else "failed",
                    reference_json=json.dumps(r.to_dict()),
                    observed_at=finished,
                )
            )
            if r.chain == "ethereum" and r.archive_state_supported is not None:
                conn.execute(
                    insert(pco).values(
                        run_id=run_id,
                        provider_id=r.provider_id,
                        chain="ethereum",
                        network=getattr(spec, "network", "mainnet"),
                        infrastructure=getattr(spec, "infrastructure", None),
                        capability="archive_depth_state",
                        method="eth_getBalance",
                        status="supported" if r.archive_state_supported else "unsupported",
                        connectivity=conn_state,
                        failure_kind=None if r.archive_state_supported else "pruned",
                        environment_restricted=False,
                        explanation=f"eth_getBalance at block 1,000,000: {'supported' if r.archive_state_supported else 'unsupported'}",
                        http_status=200 if r.head is not None else None,
                        rpc_error_code=None,
                        latency_ms=None,
                        response_bytes=None,
                        validation="passed" if r.archive_state_supported else "failed",
                        reference_json=json.dumps({"block": 1_000_000, "supported": r.archive_state_supported}),
                        observed_at=finished,
                    )
                )

    return {
        "run_id": run_id,
        "run_key": run_key,
        "requests_used": total_requests,
        "duration_ms": duration_ms,
        "summary": summary,
        "providers": [r.to_dict() for r in results],
    }


def latest_archive_depths(repo: Repository) -> list[dict[str, Any]]:
    """Read the most recent archive depth observation per provider from provider_capability_observations."""
    pco = schema.provider_capability_observations
    with repo.transaction() as conn:
        rows = conn.execute(
            select(pco)
            .where(pco.c.capability.in_(("archive_depth_blocks", "archive_depth_slots")))
            .order_by(pco.c.observed_at.desc(), pco.c.id.desc())
        ).mappings().all()
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for r in rows:
        pid = str(r["provider_id"])
        if pid in seen:
            continue
        seen.add(pid)
        ref = {}
        if r["reference_json"]:
            try:
                ref = json.loads(r["reference_json"])
            except ValueError:
                ref = {}
        out.append(
            {
                "provider_id": pid,
                "chain": r["chain"],
                "capability": r["capability"],
                "status": r["status"],
                "explanation": r["explanation"],
                "observed_at": r["observed_at"].isoformat() if r["observed_at"] else None,
                "oldest_position_ok": ref.get("oldest_position_ok"),
                "head": ref.get("head"),
                "genesis_blocks_supported": ref.get("genesis_blocks_supported", False),
                "archive_state_supported": ref.get("archive_state_supported"),
            }
        )
    return out


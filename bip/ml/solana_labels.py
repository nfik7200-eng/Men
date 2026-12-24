"""Real-data Solana account-type labels for the wallet classifier.

The Ethereum classifier is trained on ``account_type`` labels derived from on-chain state
(``chain_state:eth_getCode``). Solana had no equivalent, so ``wallet_labels`` held no Solana rows
and scheduled training always saw 0 eligible examples.

This module derives the Solana equivalents from real chain state read with
``getMultipleAccounts`` (``dataSlice`` length 0, so no account data is transferred or stored)
plus stored fee-payer evidence:

* system-owned, non-executable account          -> ``wallet_account`` = 1
* account missing now, but it paid fees for a
  stored transaction (it signed; closed later)  -> ``wallet_account`` = 1
* SPL Token / Token-2022 account, 165/170 bytes -> ``token_account`` = 1
* executable account                           -> ``solana_program`` = 1
* anything else (e.g. mints, program-owned PDAs,
  missing accounts that never signed)           -> left unlabelled (never guessed)

Only compact ``wallet_labels`` rows are written (one per applicable label, with the complementary
0 values, mirroring the Ethereum EOA / smart-contract pairs). No raw RPC payloads are stored.
Labels already recorded from the same source with the same value are not written again.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import select

from bip.db import schema
from bip.db.types import utcnow
from bip.ml.labels import LabelIn, LabelStore

J = dict[str, Any]
SYSTEM_PROGRAM = "11111111111111111111111111111111"
TOKEN_PROGRAMS = frozenset(
    {
        "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
        "TokenzQdBNbLqP5VEhdkAS6EPFLC1PHnBqCXEpPxuEb",
    }
)
TOKEN_ACCOUNT_SIZES = frozenset({165, 170})  # SPL Token account; Token-2022 account minimum
SOURCE = "chain_state:getMultipleAccounts"
SOURCE_SIGNED = "chain_state:getMultipleAccounts+stored_fee_payer"
SOLANA_ACCOUNT_LABELS = ("wallet_account", "token_account", "solana_program")
BATCH = 100


def classify_account(state: Mapping[str, Any] | None, *, fee_payer: bool) -> tuple[str, str] | None:
    """Return ``(label, basis)`` for one real account state, or ``None`` when undetermined."""
    if state is None or not state.get("exists", True):
        return ("wallet_account", "closed_fee_payer") if fee_payer else None
    owner, executable, space = state.get("owner"), bool(state.get("executable")), state.get("space")
    if executable:
        return "solana_program", "executable"
    if owner == SYSTEM_PROGRAM:
        return "wallet_account", "system_owned"
    if owner in TOKEN_PROGRAMS and space in TOKEN_ACCOUNT_SIZES:
        return "token_account", "token_program_owned"
    return None


def fetch_account_states(adapter: Any, addresses: Sequence[str]) -> tuple[dict[str, J | None], J]:
    """Batched ``getMultipleAccounts`` via BIP's router; keeps only owner/executable/space."""
    out: dict[str, J | None] = {}
    meta: J = {"providers": Counter(), "slots": set(), "errors": [], "observed_at": utcnow()}
    for i in range(0, len(addresses), BATCH):
        chunk = list(addresses[i : i + BATCH])
        try:
            res, src = adapter.call(
                "getMultipleAccounts",
                [
                    chunk,
                    {
                        "encoding": "base64",
                        "commitment": "finalized",
                        "dataSlice": {"offset": 0, "length": 0},
                    },
                ],
            )
        except Exception as exc:  # noqa: BLE001 - record, never guess
            meta["errors"].append(f"{type(exc).__name__}: {str(exc)[:160]}")
            continue
        meta["providers"][src.provider_id] += 1
        slot = (res.get("context") or {}).get("slot") if isinstance(res, dict) else None
        if slot is not None:
            meta["slots"].add(int(slot))
        values = res.get("value") if isinstance(res, dict) else None
        if not isinstance(values, list) or len(values) != len(chunk):
            meta["errors"].append("unexpected getMultipleAccounts response shape")
            continue
        for addr, acc in zip(chunk, values, strict=True):
            if acc is None:
                out[addr] = {"exists": False, "slot": slot, "provider": src.provider_id}
            elif isinstance(acc, dict):
                out[addr] = {
                    "exists": True,
                    "owner": acc.get("owner"),
                    "executable": acc.get("executable"),
                    "space": acc.get("space"),
                    "slot": slot,
                    "provider": src.provider_id,
                }
    meta["providers"] = dict(meta["providers"])
    meta["slots"] = sorted(meta["slots"])
    return out, meta


def fee_payers(repo: Any, addresses: Iterable[str]) -> set[str]:
    t = schema.transactions
    wanted = set(addresses)
    with repo.transaction() as conn:
        rows = conn.execute(select(t.c.from_address).where(t.c.chain == "solana").distinct()).all()
    return {r[0] for r in rows if r[0] in wanted}


def tracked_solana_wallets(repo: Any) -> list[str]:
    w = schema.wallets
    with repo.transaction() as conn:
        return [
            r[0]
            for r in conn.execute(select(w.c.address).where(w.c.chain == "solana").order_by(w.c.id))
        ]


def _existing(repo: Any) -> dict[tuple[str, str], tuple[bool, datetime]]:
    """Latest (value, observed_at) per (address, label) among Solana chain-state labels."""
    t = schema.wallet_labels
    latest: dict[tuple[str, str], tuple[bool, datetime]] = {}
    with repo.transaction() as conn:
        rows = conn.execute(
            select(t.c.address, t.c.label, t.c.value, t.c.observed_at)
            .where(t.c.chain == "solana", t.c.source.in_([SOURCE, SOURCE_SIGNED]))
            .order_by(t.c.observed_at, t.c.id)
        ).all()
    for addr, lab, val, obs in rows:
        latest[(addr, lab)] = (bool(val), obs)
    return latest


def derive_labels(
    repo: Any,
    states: Mapping[str, J | None],
    *,
    observed_at: datetime | None = None,
    apply: bool = False,
) -> J:
    observed_at = observed_at or utcnow()
    payers = fee_payers(repo, states.keys())
    basis_counts: Counter[str] = Counter()
    label_counts: Counter[str] = Counter()
    items: list[LabelIn] = []
    existing = _existing(repo)
    unchanged = 0
    for addr, state in states.items():
        got = classify_account(state, fee_payer=addr in payers)
        if got is None:
            basis_counts["unlabelled"] += 1
            continue
        lab, basis = got
        basis_counts[basis] += 1
        source = SOURCE_SIGNED if basis == "closed_fee_payer" else SOURCE
        slot = (state or {}).get("slot")
        provider = (state or {}).get("provider")
        ref = f"{provider} getMultipleAccounts finalized slot {slot}; basis={basis}"
        for other in SOLANA_ACCOUNT_LABELS:
            value = other == lab
            prev = existing.get((addr, other))
            if prev is not None and prev[0] == value:
                unchanged += 1
                continue
            label_counts[f"{other}={int(value)}"] += 1
            items.append(
                LabelIn(
                    chain="solana",
                    address=addr,
                    label=other,
                    value=value,
                    status="verified",
                    source=source,
                    source_ref=ref[:500],
                    observed_at=observed_at,
                    note=(
                        "Solana account type from finalized chain state"
                        + (" and stored fee-payer evidence" if source == SOURCE_SIGNED else "")
                        + "; account type only, no owner or operator implied"
                    ),
                )
            )
    result: J = {
        "accounts": len(states),
        "basis": dict(basis_counts),
        "new_label_rows": dict(label_counts),
        "unchanged_rows": unchanged,
        "applied": False,
    }
    if apply and items:
        result["write"] = LabelStore(repo).add(items)
        result["applied"] = True
    return result


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="Derive real Solana account-type labels (dry run by default)."
    )
    ap.add_argument("--apply", action="store_true", help="write labels to wallet_labels")
    args = ap.parse_args(argv)
    from bip.chains.solana.adapter import SolanaAdapter
    from bip.config.settings import load_settings
    from bip.db.engine import create_db_engine
    from bip.db.repository import Repository
    from bip.providers.registry import default_registry
    from bip.providers.state import ProviderStateStore
    from bip.router.router import CallBudget, ProviderRouter
    from bip.rpc.transport import HttpsTransport

    settings = load_settings()
    repo = Repository(create_db_engine(settings))
    router = ProviderRouter(
        default_registry(), settings, HttpsTransport(use_env_proxy=False), ProviderStateStore(repo)
    )
    adapter = SolanaAdapter(router, raw_sink=None, budget=CallBudget.create(40, 300))
    addresses = tracked_solana_wallets(repo)
    states, meta = fetch_account_states(adapter, addresses)
    report = derive_labels(repo, states, observed_at=meta["observed_at"], apply=args.apply)
    report.update(
        tracked_wallets=len(addresses),
        resolved=len(states),
        providers=meta["providers"],
        slots=meta["slots"],
        errors=meta["errors"],
    )
    sys.stdout.write(json.dumps(report, indent=2, default=str) + "\n")
    return 0 if not meta["errors"] else 1


if __name__ == "__main__":
    sys.exit(main())

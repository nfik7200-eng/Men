"""Correlation engine linking extracted web entities to BIP's Ethereum & Solana tables.

Strictly read-only against BIP's core intelligence tables (wallets, watchlist_entries,
entities, wallet_labels). NEVER promotes an unverified web claim into a verified wallet label.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import Connection, select

from bip.contracts.blockchain import KNOWN_CHAINS, is_evm_chain
from bip.db import schema


@dataclass(slots=True)
class CorrelationMatch:
    correlated_wallet_id: int | None = None
    correlated_entity_id: int | None = None
    on_watchlist: bool = False
    corroboration_notes: str | None = None


def correlate_entity(
    conn: Connection,
    *,
    chain: str,
    entity_type: str,
    normalized_value: str,
) -> CorrelationMatch:
    """Look up an extracted address/contract in BIP's wallets, entities, watchlist, and labels."""
    if entity_type not in {"eth_address", "contract_address", "sol_address"}:
        return CorrelationMatch()
    if chain not in KNOWN_CHAINS:
        return CorrelationMatch()

    addr_candidates = [normalized_value]
    if is_evm_chain(chain):
        addr_candidates = list({normalized_value, normalized_value.lower()})

    wallet_row = conn.execute(
        select(schema.wallets.c.id, schema.wallets.c.address).where(
            schema.wallets.c.chain == chain,
            schema.wallets.c.address.in_(addr_candidates),
        )
    ).first()

    entity_row = conn.execute(
        select(schema.entities.c.id, schema.entities.c.kind).where(
            schema.entities.c.chain == chain,
            schema.entities.c.ref.in_(addr_candidates),
        )
    ).first()

    watchlist_row = conn.execute(
        select(schema.watchlist_entries.c.id).where(
            schema.watchlist_entries.c.chain == chain,
            schema.watchlist_entries.c.address.in_(addr_candidates),
        )
    ).first()

    labels = conn.execute(
        select(schema.wallet_labels.c.label, schema.wallet_labels.c.status).where(
            schema.wallet_labels.c.chain == chain,
            schema.wallet_labels.c.address.in_(addr_candidates),
            schema.wallet_labels.c.value.is_(True),
        )
    ).all()

    notes_parts: list[str] = []
    if wallet_row is not None:
        notes_parts.append(f"matched BIP wallet #{wallet_row.id}")
    if entity_row is not None:
        notes_parts.append(f"matched BIP entity #{entity_row.id} ({entity_row.kind})")
    if watchlist_row is not None:
        notes_parts.append("on active watchlist")
    if labels:
        label_str = ", ".join(f"{r.label}[{r.status}]" for r in labels[:5])
        notes_parts.append(f"existing BIP labels: {label_str}")

    if notes_parts:
        notes_parts.append("web claim remains unverified until independently corroborated")
        notes = "; ".join(notes_parts)
    else:
        notes = None

    return CorrelationMatch(
        correlated_wallet_id=int(wallet_row.id) if wallet_row is not None else None,
        correlated_entity_id=int(entity_row.id) if entity_row is not None else None,
        on_watchlist=watchlist_row is not None,
        corroboration_notes=notes,
    )

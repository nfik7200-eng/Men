"""Chain handling for classification, driven by the chain registry (``KNOWN_CHAINS``).

Nothing here names a concrete chain. A concept's chain list is interpreted by *family*:

* a list that covers every EVM chain and every Solana chain known today (historically written
  as ``("ethereum", "solana")``) means "all chains";
* a list that covers every EVM chain known today but no Solana chain (historically
  ``("ethereum",)``) means "all EVM chains";
* a list that covers every Solana-family chain but no EVM chain means "all Solana chains";
* any other list is an explicit set of chains.

When a new chain is registered in ``KNOWN_CHAINS``, concepts expand to it on the next seed.
"""

from __future__ import annotations

from bip.contracts.blockchain import KNOWN_CHAINS, ChainFamily

ALL = "*"


def known_chains() -> tuple[str, ...]:
    return tuple(KNOWN_CHAINS)


def chains_of_family(family: ChainFamily) -> tuple[str, ...]:
    return tuple(c for c, spec in KNOWN_CHAINS.items() if spec.family is family)


def family_of_chain(chain: str) -> ChainFamily | None:
    spec = KNOWN_CHAINS.get(chain)
    return spec.family if spec else None


def is_known(chain: str) -> bool:
    return chain in KNOWN_CHAINS


def is_evm(chain: str) -> bool:
    return family_of_chain(chain) is ChainFamily.EVM


def normalize_ref(chain: str, ref: str) -> str:
    """EVM addresses and pool ids are case-insensitive; other families keep their case."""
    return ref.lower() if is_evm(chain) and ref else ref


def expand_chains(chains: tuple[str, ...] | list[str]) -> tuple[str, ...]:
    """Expand a seed chain list to every registered chain of the families it covers."""
    given = tuple(chains)
    if ALL in given:
        return (ALL,)
    g = set(given)
    evm = set(chains_of_family(ChainFamily.EVM))
    sol = set(chains_of_family(ChainFamily.SOLANA))
    # Legacy seed lists name Ethereum as the stand-in for the EVM family.
    legacy_evm = next(iter(c for c, s in KNOWN_CHAINS.items() if s.family is ChainFamily.EVM), None)
    covers_evm = (bool(evm) and evm <= g) or (
        legacy_evm in g and g <= evm | sol and legacy_evm is not None
    )
    covers_sol = bool(sol) and sol <= g
    if not g <= evm | sol:
        return tuple(sorted(g))  # explicit list naming chains outside the registry families
    if covers_evm and covers_sol:
        return tuple(sorted(evm | sol))
    if covers_evm:
        return tuple(sorted(evm))
    if covers_sol:
        return tuple(sorted(sol))
    return tuple(sorted(g))

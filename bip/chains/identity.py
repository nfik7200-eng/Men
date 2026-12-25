"""Expected network identity per chain, checked before a provider's data is trusted.

EVM mainnets: eth_chainId must return the canonical EIP-155 chain id
(ethereum=0x1, base=0x2105, arbitrum=0xa4b1, bnb=0x38).
Solana mainnet-beta: getGenesisHash must return the mainnet-beta genesis hash.
"""

from __future__ import annotations

from dataclasses import dataclass

from bip.contracts.blockchain import ChainFamily, family_of


@dataclass(frozen=True, slots=True)
class IdentityCheck:
    method: str
    expected: str
    label: str


EXPECTED_IDENTITY: dict[str, IdentityCheck] = {
    "ethereum": IdentityCheck("eth_chainId", "0x1", "chain id 1 (Ethereum mainnet)"),
    "base": IdentityCheck("eth_chainId", "0x2105", "chain id 8453 (Base mainnet)"),
    "arbitrum": IdentityCheck("eth_chainId", "0xa4b1", "chain id 42161 (Arbitrum One)"),
    "bnb": IdentityCheck("eth_chainId", "0x38", "chain id 56 (BNB Smart Chain mainnet)"),
    "solana": IdentityCheck(
        "getGenesisHash",
        "5eykt4UsFv8P8NJdTREpY1vzqKqZKvdpKuc147dw2N9d",
        "mainnet-beta genesis hash",
    ),
}


def identity_matches(chain: str, result: object) -> bool:
    check = EXPECTED_IDENTITY[chain]
    if not isinstance(result, str):
        return False
    try:
        is_evm = family_of(chain) is ChainFamily.EVM
    except ValueError:
        is_evm = check.method == "eth_chainId"
    if is_evm:
        try:
            return int(result, 16) == int(check.expected, 16)
        except ValueError:
            return False
    return result == check.expected

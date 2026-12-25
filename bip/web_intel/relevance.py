"""Relevance gate for BIP's Web Intelligence Scraper.

BIP only stores crawled pages that carry at least one signal relevant to its goals:
wallet intelligence, clustering, source tracing, money-movement signals,
ecosystems/devs/investors, and protocol/security intelligence.

A page is relevant when ANY of the following holds:

1. At least one extracted crypto entity (ETH/SOL address, contract, tx hash/signature,
   or known protocol name).
2. At least one extracted entity that correlates with a known BIP wallet/entity or is on a
   watchlist.
3. At least `min_keyword_hits` distinct domain keyword hits from the goal keyword groups
   (protocols/chains, security incidents, wallets/validators/bridges/DEX/DeFi, smart
   contracts, funding/investors/ecosystems/developers, money movement).
4. A watchlist name/note or non-generic wallet label term appears in the page.

Otherwise the page is treated as boilerplate/navigation/off-topic and is not persisted.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

RELEVANCE_KEYWORD_GROUPS: dict[str, tuple[str, ...]] = {
    "protocol_chain": (
        "blockchain",
        "ethereum",
        "solana",
        "mainnet",
        "testnet",
        "layer 2",
        "layer-2",
        "rollup",
        "protocol",
        "on-chain",
        "onchain",
        "evm",
        "tokenomics",
        "stablecoin",
        "erc-20",
        "erc20",
        "spl token",
    ),
    "security_incident": (
        "exploit",
        "exploited",
        "vulnerability",
        "advisory",
        "incident",
        "post-mortem",
        "postmortem",
        "hack",
        "hacked",
        "drained",
        "rug pull",
        "rugpull",
        "cve-",
        "security audit",
        "phishing",
        "private key",
        "attack",
        "attacker",
    ),
    "wallets_infra": (
        "wallet",
        "wallets",
        "validator",
        "validators",
        "bridge",
        "bridges",
        "dex",
        "defi",
        "liquidity pool",
        "staking",
        "multisig",
        "mixer",
        "exchange wallet",
        "airdrop",
    ),
    "smart_contracts": (
        "smart contract",
        "smart contracts",
        "contract address",
        "bytecode",
        "solidity",
        "deployer",
        "proxy contract",
        "upgradeable",
    ),
    "ecosystem_funding": (
        "funding round",
        "seed round",
        "series a",
        "investor",
        "investors",
        "venture",
        "ecosystem",
        "developer",
        "developers",
        "foundation grant",
        "grant program",
        "treasury",
        "token launch",
        "mainnet launch",
    ),
    "money_movement": (
        "transaction hash",
        "funds transferred",
        "transferred funds",
        "inflow",
        "outflow",
        "whale",
        "money laundering",
        "stolen funds",
        "laundering",
    ),
}

_COMPILED: dict[str, tuple[tuple[str, re.Pattern[str]], ...]] = {
    group: tuple(
        (
            kw,
            re.compile(
                r"(?<![a-z0-9])" + re.escape(kw) + ("" if kw.endswith("-") else r"(?![a-z0-9])"),
                re.IGNORECASE,
            ),
        )
        for kw in kws
    )
    for group, kws in RELEVANCE_KEYWORD_GROUPS.items()
}

# Generic label values that would match almost any page; never used as watch terms.
_GENERIC_TERMS = frozenset(
    {
        "smart_contract",
        "externally_owned_account",
        "unknown",
        "wallet",
        "contract",
        "token",
        "exchange",
        "bot",
        "other",
        "none",
        "true",
        "false",
    }
)


@dataclass(frozen=True)
class RelevanceDecision:
    relevant: bool
    reasons: tuple[str, ...] = field(default_factory=tuple)
    keyword_hits: tuple[str, ...] = field(default_factory=tuple)

    def as_dict(self) -> dict[str, Any]:
        return {
            "relevant": self.relevant,
            "reasons": list(self.reasons),
            "keyword_hits": list(self.keyword_hits[:12]),
        }


def normalize_watch_terms(terms: Iterable[str | None], *, min_len: int = 5) -> tuple[str, ...]:
    out: list[str] = []
    seen: set[str] = set()
    for term in terms:
        if term is None:
            continue
        t = str(term).strip().lower()
        if len(t) < min_len or t in _GENERIC_TERMS or t in seen:
            continue
        if t.replace(".", "", 1).isdigit():
            continue
        seen.add(t)
        out.append(t)
    return tuple(out)


def assess_relevance(
    *,
    title: str | None,
    description: str | None,
    text: str | None,
    entities: Iterable[Any] = (),
    correlated: bool = False,
    watch_terms: Iterable[str] = (),
    min_keyword_hits: int = 2,
) -> RelevanceDecision:
    """Decide whether a crawled page is relevant enough to persist."""
    reasons: list[str] = []
    if any(True for _ in entities):
        reasons.append("crypto_entities")
    if correlated:
        reasons.append("bip_correlation_or_watchlist")

    haystack = "\n".join(p for p in (title or "", description or "", text or "") if p)
    hits: set[str] = set()
    for pairs in _COMPILED.values():
        for kw, pat in pairs:
            if pat.search(haystack):
                hits.add(kw)
    if len(hits) >= max(1, int(min_keyword_hits)):
        reasons.append("domain_keywords")

    lowered = haystack.lower()
    for term in watch_terms:
        if term and term in lowered:
            reasons.append("watchlist_or_label_term")
            break

    return RelevanceDecision(
        relevant=bool(reasons),
        reasons=tuple(reasons),
        keyword_hits=tuple(sorted(hits)),
    )


_TAG_RE = re.compile(r"<[^>]+>")
_SCRIPT_RE = re.compile(r"<(script|style)\b[^>]*>.*?</\1>", re.IGNORECASE | re.DOTALL)


def compact_evidence_excerpt(body: str, text_content: str, limit: int) -> str:
    """Return a compact evidence excerpt that never stores raw HTML markup.

    Prefers the extracted visible text; falls back to tag-stripped body text.
    """
    limit = max(0, int(limit))
    source = text_content or ""
    if not source and body:
        source = _TAG_RE.sub(" ", _SCRIPT_RE.sub(" ", body))
    source = re.sub(r"[ \t\r\f\v]+", " ", source)
    source = re.sub(r"\n\s*\n+", "\n", source).strip()
    return source[:limit]


def cap_text(value: str | None, limit: int) -> str | None:
    if value is None:
        return None
    return value if len(value) <= limit else value[:limit]

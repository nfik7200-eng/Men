"""BIP Web Intelligence Scraper subsystem.

Collects, extracts, normalizes, and correlates publicly available web intelligence
(blockchain documentation, security advisories, incident reports, RSS/Atom feeds, sitemaps)
with BIP's existing Ethereum and Solana intelligence tables.

Strictly separated from blockchain RPC ingestion. Every extracted claim/entity is labeled
verification_status="unverified" until independently corroborated.
"""

from bip.web_intel.service import WebIntelService

__all__ = ["WebIntelService"]

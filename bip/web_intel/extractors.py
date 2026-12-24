"""HTML, Sitemap, RSS/Atom, and crypto entity extractors for BIP Web Intelligence.

Uses parsel (lxml-backed, installed with Scrapy) for HTML parsing and defusedxml
for safe XML sitemap/feed parsing. All extracted crypto entities are labeled
verification_status="unverified" until independently corroborated.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin

import defusedxml.ElementTree as ET
from parsel import Selector

_ETH_TX_RE = re.compile(r"\b0x[a-fA-F0-9]{64}\b")
_ETH_ADDR_RE = re.compile(r"\b0x[a-fA-F0-9]{40}\b")
_SOL_SIG_RE = re.compile(r"\b[1-9A-HJ-NP-Za-km-z]{85,90}\b")
_SOL_ADDR_RE = re.compile(r"\b[1-9A-HJ-NP-Za-km-z]{32,44}\b")

_BASE58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_BASE58_MAP = {ch: idx for idx, ch in enumerate(_BASE58_ALPHABET)}

_CONTRACT_CONTEXT_WORDS = frozenset(
    {
        "contract",
        "proxy",
        "router",
        "vault",
        "pool",
        "factory",
        "token",
        "bridge",
        "erc20",
        "erc-20",
        "implementation",
        "treasury",
        "program",
    }
)

_SOLANA_CONTEXT_WORDS = frozenset(
    {
        "solana",
        "sol",
        "spl",
        "mint",
        "program",
        "pubkey",
        "wallet",
        "address",
        "attacker",
        "exploiter",
        "vault",
        "authority",
        "treasury",
        "raydium",
        "jupiter",
        "orca",
        "drift",
    }
)

KNOWN_PROTOCOLS: tuple[tuple[str, str], ...] = (
    ("Uniswap", "ethereum"),
    ("Aave", "ethereum"),
    ("Compound", "ethereum"),
    ("Curve", "ethereum"),
    ("MakerDAO", "ethereum"),
    ("Lido", "ethereum"),
    ("EigenLayer", "ethereum"),
    ("Chainlink", "multi"),
    ("Arbitrum", "ethereum"),
    ("Optimism", "ethereum"),
    ("Pendle", "ethereum"),
    ("Morpho", "ethereum"),
    ("Ethena", "ethereum"),
    ("Wormhole", "multi"),
    ("LayerZero", "multi"),
    ("OpenZeppelin", "ethereum"),
    ("Jupiter", "solana"),
    ("Raydium", "solana"),
    ("Orca", "solana"),
    ("Drift", "solana"),
    ("Marinade", "solana"),
    ("Jito", "solana"),
    ("Kamino", "solana"),
    ("Meteora", "solana"),
    ("Pump.fun", "solana"),
    ("Solana", "solana"),
    ("Ethereum", "ethereum"),
)


def _b58decode_len(value: str) -> int | None:
    """Decode base58 string and return decoded byte length, or None if invalid."""
    n = 0
    for ch in value:
        digit = _BASE58_MAP.get(ch)
        if digit is None:
            return None
        n = n * 58 + digit
    leading_zeros = 0
    for ch in value:
        if ch == "1":
            leading_zeros += 1
        else:
            break
    raw = n.to_bytes((n.bit_length() + 7) // 8, "big") if n > 0 else b""
    return leading_zeros + len(raw)


def _looks_like_solana_address(candidate: str, context_lower: str) -> bool:
    """Strict filter to avoid matching English words or hex/random slugs as Solana addresses."""
    if len(candidate) < 32 or len(candidate) > 44:
        return False
    if candidate.startswith("0x"):
        return False
    has_upper = any(c.isupper() for c in candidate)
    has_lower = any(c.islower() for c in candidate)
    has_digit = any(c.isdigit() for c in candidate)
    if (int(has_upper) + int(has_lower) + int(has_digit)) < 2:
        return False
    if not (has_digit or any(w in context_lower for w in _SOLANA_CONTEXT_WORDS)):
        return False
    byte_len = _b58decode_len(candidate)
    return byte_len == 32


@dataclass(slots=True)
class ExtractedDocument:
    title: str | None
    description: str | None
    author: str | None
    published_at: str | None
    canonical_link: str | None
    text_content: str
    metadata: dict[str, Any] = field(default_factory=dict)
    links: list[dict[str, str]] = field(default_factory=list)
    tables: list[dict[str, Any]] = field(default_factory=list)


@dataclass(slots=True)
class ExtractedEntity:
    entity_type: str
    chain: str
    value: str
    normalized_value: str
    context_snippet: str
    extraction_method: str = "regex"
    confidence: float = 0.85
    verification_status: str = "unverified"


def _clean_ws(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def extract_html(
    html: str, base_url: str, selectors: dict[str, str] | None = None
) -> ExtractedDocument:
    """Extract clean text, metadata, outbound links, and structured tables from HTML."""
    sel = Selector(text=html or "")
    custom = selectors or {}

    title = (
        _clean_ws(
            sel.css(custom["title"]).xpath("string(.)").get("")
            if "title" in custom
            else (sel.css("title::text").get("") or sel.css("h1::text").get("") or "")
        )
        or None
    )

    meta: dict[str, Any] = {}
    for m in sel.css("meta"):
        name = (m.attrib.get("name") or m.attrib.get("property") or "").strip().lower()
        content = (m.attrib.get("content") or "").strip()
        if name and content:
            meta[name] = content[:1000]

    description = meta.get("description") or meta.get("og:description")
    author = meta.get("author") or meta.get("article:author")
    published_at = (
        meta.get("article:published_time")
        or meta.get("pubdate")
        or meta.get("date")
        or sel.css("time::attr(datetime)").get()
    )
    canonical_href = sel.css('link[rel="canonical"]::attr(href)').get()
    canonical_link = urljoin(base_url, canonical_href.strip()) if canonical_href else None

    if "content" in custom:
        text_nodes = (
            sel.css(custom["content"])
            .xpath(
                ".//text()[not(ancestor::script or ancestor::style or ancestor::noscript or ancestor::svg)]"
            )
            .getall()
        )
    else:
        text_nodes = sel.xpath(
            "//body//text()[not(ancestor::script or ancestor::style or ancestor::noscript or ancestor::svg)]"
        ).getall()
        if not text_nodes:
            text_nodes = sel.xpath(
                "//text()[not(ancestor::script or ancestor::style or ancestor::noscript)]"
            ).getall()
    text_content = _clean_ws(" ".join(text_nodes))

    links: list[dict[str, str]] = []
    seen_hrefs: set[str] = set()
    for a in sel.css("a[href]"):
        raw_href = (a.attrib.get("href") or "").strip()
        if not raw_href or raw_href.startswith(("javascript:", "mailto:", "tel:", "#")):
            continue
        abs_url = urljoin(base_url, raw_href)
        if abs_url in seen_hrefs:
            continue
        seen_hrefs.add(abs_url)
        anchor = _clean_ws("".join(a.xpath(".//text()").getall()))[:200]
        links.append({"url": abs_url, "text": anchor})
        if len(links) >= 250:
            break

    tables: list[dict[str, Any]] = []
    for tbl in sel.css("table")[:25]:
        headers = [_clean_ws("".join(th.xpath(".//text()").getall())) for th in tbl.css("thead th")]
        if not headers:
            first_tr = tbl.css("tr")
            if first_tr:
                ths = first_tr[0].css("th")
                if ths:
                    headers = [_clean_ws("".join(th.xpath(".//text()").getall())) for th in ths]
        rows: list[list[str]] = []
        for tr in tbl.css("tbody tr") or tbl.css("tr"):
            cells = [_clean_ws("".join(td.xpath(".//text()").getall())) for td in tr.css("td")]
            if cells:
                rows.append(cells)
        if headers or rows:
            tables.append({"headers": headers, "rows": rows[:100]})

    return ExtractedDocument(
        title=title,
        description=description,
        author=author,
        published_at=published_at,
        canonical_link=canonical_link,
        text_content=text_content,
        metadata=meta,
        links=links,
        tables=tables,
    )


def parse_sitemap(xml_text: str) -> tuple[list[str], list[str]]:
    """Parse sitemap.xml or sitemap index. Returns (page_urls, child_sitemap_urls)."""
    page_urls: list[str] = []
    child_sitemaps: list[str] = []
    try:
        root = ET.fromstring(xml_text.encode("utf-8", errors="ignore"))
    except Exception:
        return page_urls, child_sitemaps

    for elem in root.iter():
        tag = elem.tag.rsplit("}", 1)[-1].lower()
        if tag == "sitemap":
            for child in elem:
                if child.tag.rsplit("}", 1)[-1].lower() == "loc" and child.text:
                    child_sitemaps.append(child.text.strip())
        elif tag == "url":
            for child in elem:
                if child.tag.rsplit("}", 1)[-1].lower() == "loc" and child.text:
                    page_urls.append(child.text.strip())
    return page_urls, child_sitemaps


def feed_entry_synthetic_url(feed_url: str, item: dict[str, Any]) -> str:
    """Build a stable synthetic URL for an RSS/Atom entry that has no individual link.

    Uses a SHA-256 digest of the entry guid/title/published date (never Python's
    per-process randomized ``hash()``) so the same entry maps to the same
    ``<feed_url>#item-<id>`` URL across crawl runs.
    """
    basis = "|".join(str(item.get(k) or "").strip() for k in ("guid", "title", "published_at"))
    if not basis.strip("|"):
        basis = str(item.get("summary") or "")
    digest = hashlib.sha256(basis.encode("utf-8", errors="ignore")).hexdigest()[:16]
    return f"{feed_url}#item-{digest}"


def parse_feed(xml_text: str) -> list[dict[str, str | None]]:
    """Parse RSS 2.0 or Atom XML feed into normalized item dicts."""
    items: list[dict[str, str | None]] = []
    try:
        root = ET.fromstring(xml_text.encode("utf-8", errors="ignore"))
    except Exception:
        return items

    root_tag = root.tag.rsplit("}", 1)[-1].lower()
    if root_tag == "feed":
        for entry in root:
            if entry.tag.rsplit("}", 1)[-1].lower() != "entry":
                continue
            title = summary = link = published = author = guid = None
            for child in entry:
                ctag = child.tag.rsplit("}", 1)[-1].lower()
                if ctag == "title" and child.text:
                    title = _clean_ws(child.text)
                elif ctag in {"summary", "content"} and child.text and not summary:
                    summary = _clean_ws(child.text)
                elif ctag == "link":
                    href = child.attrib.get("href") or (child.text.strip() if child.text else None)
                    if href and not link:
                        link = href.strip()
                elif ctag in {"published", "updated"} and child.text and not published:
                    published = child.text.strip()
                elif ctag == "id" and child.text:
                    guid = child.text.strip()
                elif ctag == "author":
                    for sub in child:
                        if sub.tag.rsplit("}", 1)[-1].lower() == "name" and sub.text:
                            author = sub.text.strip()
            if link or title:
                items.append(
                    {
                        "title": title,
                        "url": link,
                        "summary": summary,
                        "published_at": published,
                        "author": author,
                        "guid": guid,
                    }
                )
    else:
        for item in root.iter():
            if item.tag.rsplit("}", 1)[-1].lower() != "item":
                continue
            title = summary = link = published = author = guid = None
            for child in item:
                ctag = child.tag.rsplit("}", 1)[-1].lower()
                if ctag == "title" and child.text:
                    title = _clean_ws(child.text)
                elif ctag in {"description", "encoded"} and child.text and not summary:
                    summary = _clean_ws(child.text)
                elif ctag == "link" and child.text:
                    link = child.text.strip()
                elif ctag in {"pubdate", "date"} and child.text:
                    published = child.text.strip()
                elif ctag in {"author", "creator"} and child.text:
                    author = child.text.strip()
                elif ctag == "guid" and child.text:
                    guid = child.text.strip()
            if link or title:
                items.append(
                    {
                        "title": title,
                        "url": link,
                        "summary": summary,
                        "published_at": published,
                        "author": author,
                        "guid": guid,
                    }
                )
    return items


def _snippet(text: str, start: int, end: int, radius: int = 80) -> str:
    lo = max(0, start - radius)
    hi = min(len(text), end + radius)
    return _clean_ws(text[lo:hi])


def extract_crypto_entities(
    text: str,
    tables: list[dict[str, Any]] | None = None,
) -> list[ExtractedEntity]:
    """Extract ETH/SOL addresses, contract addresses, tx hashes, and protocol names.

    Every returned entity is explicitly stamped verification_status="unverified".
    """
    combined = text or ""
    table_text_parts: list[str] = []
    for tbl in tables or []:
        hdr = " ".join(tbl.get("headers") or [])
        for row in tbl.get("rows") or []:
            table_text_parts.append(f"{hdr}: " + " | ".join(row))
    if table_text_parts:
        combined = combined + "\n" + "\n".join(table_text_parts)

    results: list[ExtractedEntity] = []
    seen: set[tuple[str, str]] = set()

    def _add(ent: ExtractedEntity) -> None:
        key = (ent.entity_type, ent.normalized_value)
        if key not in seen:
            seen.add(key)
            results.append(ent)

    tx_spans: list[tuple[int, int]] = []
    for m in _ETH_TX_RE.finditer(combined):
        val = m.group(0)
        tx_spans.append((m.start(), m.end()))
        _add(
            ExtractedEntity(
                entity_type="eth_tx_hash",
                chain="ethereum",
                value=val,
                normalized_value=val.lower(),
                context_snippet=_snippet(combined, m.start(), m.end()),
                extraction_method="regex",
                confidence=0.92,
                verification_status="unverified",
            )
        )

    for m in _ETH_ADDR_RE.finditer(combined):
        if any(s <= m.start() and m.end() <= e for s, e in tx_spans):
            continue
        val = m.group(0)
        snip = _snippet(combined, m.start(), m.end())
        snip_lower = snip.lower()
        is_contract = any(w in snip_lower for w in _CONTRACT_CONTEXT_WORDS)
        etype = "contract_address" if is_contract else "eth_address"
        _add(
            ExtractedEntity(
                entity_type=etype,
                chain="ethereum",
                value=val,
                normalized_value=val.lower(),
                context_snippet=snip,
                extraction_method="regex",
                confidence=0.90 if is_contract else 0.88,
                verification_status="unverified",
            )
        )

    sol_sig_spans: list[tuple[int, int]] = []
    for m in _SOL_SIG_RE.finditer(combined):
        val = m.group(0)
        if _b58decode_len(val) == 64:
            sol_sig_spans.append((m.start(), m.end()))
            _add(
                ExtractedEntity(
                    entity_type="sol_tx_sig",
                    chain="solana",
                    value=val,
                    normalized_value=val,
                    context_snippet=_snippet(combined, m.start(), m.end()),
                    extraction_method="regex",
                    confidence=0.88,
                    verification_status="unverified",
                )
            )

    for m in _SOL_ADDR_RE.finditer(combined):
        if any(s <= m.start() and m.end() <= e for s, e in sol_sig_spans):
            continue
        val = m.group(0)
        snip = _snippet(combined, m.start(), m.end())
        if _looks_like_solana_address(val, snip.lower()):
            _add(
                ExtractedEntity(
                    entity_type="sol_address",
                    chain="solana",
                    value=val,
                    normalized_value=val,
                    context_snippet=snip,
                    extraction_method="regex",
                    confidence=0.82,
                    verification_status="unverified",
                )
            )

    for proto_name, proto_chain in KNOWN_PROTOCOLS:
        pat = re.compile(rf"\b{re.escape(proto_name)}\b", re.IGNORECASE)
        m = pat.search(combined)
        if m:
            _add(
                ExtractedEntity(
                    entity_type="protocol_name",
                    chain=proto_chain,
                    value=proto_name,
                    normalized_value=proto_name.lower(),
                    context_snippet=_snippet(combined, m.start(), m.end()),
                    extraction_method="regex",
                    confidence=0.85,
                    verification_status="unverified",
                )
            )

    return results

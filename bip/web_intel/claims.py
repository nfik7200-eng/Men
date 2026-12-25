"""External classification claims derived from Web Intelligence documents.

Every row produced here is an EXTERNAL CLAIM: ``evidence_class='external_claim'``,
``assertion='claimed'``, ``verification_status='unverified'`` and ``review_status='proposed'``.
Nothing in this module writes to BIP's wallet/entity label tables, and a claim never becomes a
verified label automatically. A reviewer (or a future classification engine applying its own
corroboration rules against on-chain observations) decides what to do with a claim.

Storage: one additive table ``web_intel_claims`` created idempotently on first use
(``CREATE TABLE IF NOT EXISTS``). It is deliberately NOT registered as a numbered migration,
because the classification proposal reserves v30-v32; see the improvement report.

Claims are compact: one row per (document, subject, candidate label) with a short evidence
snippet, provenance (source URL, fetched_at, content hash, source reliability, category), and
first/last seen timestamps. Re-processing the same document version only refreshes
``last_seen_at``; a changed document marks claims that are no longer supported as superseded.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast

from sqlalchemy import text

CLAIMS_TABLE = "web_intel_claims"
EXTRACTOR_VERSION = "claims-v3"
MAX_CLAIMS_PER_DOCUMENT = 60
MAX_SNIPPET_CHARS = 300
EXTERNAL_CLAIM_CONFIDENCE_CAP = 0.6

_DDL = (
    f"""
    CREATE TABLE IF NOT EXISTS {CLAIMS_TABLE} (
        id INTEGER PRIMARY KEY,
        document_id INTEGER NOT NULL REFERENCES web_intel_documents(id) ON DELETE CASCADE,
        source_id INTEGER NOT NULL REFERENCES web_intel_sources(id) ON DELETE CASCADE,
        subject_kind TEXT NOT NULL,
        subject_type TEXT NOT NULL,
        chain TEXT NOT NULL,
        subject_value TEXT NOT NULL,
        taxonomy_domain TEXT NOT NULL,
        candidate_label TEXT NOT NULL,
        rule_id TEXT NOT NULL,
        evidence_snippet TEXT NOT NULL,
        source_url TEXT NOT NULL,
        source_category TEXT NOT NULL,
        fetched_at TEXT NOT NULL,
        content_hash TEXT NOT NULL,
        source_reliability REAL NOT NULL,
        signal_strength REAL NOT NULL,
        confidence REAL NOT NULL,
        evidence_class TEXT NOT NULL DEFAULT 'external_claim'
            CHECK (evidence_class = 'external_claim'),
        assertion TEXT NOT NULL DEFAULT 'claimed' CHECK (assertion = 'claimed'),
        verification_status TEXT NOT NULL DEFAULT 'unverified'
            CHECK (verification_status IN ('unverified', 'corroborated', 'disputed')),
        review_status TEXT NOT NULL DEFAULT 'proposed'
            CHECK (review_status IN ('proposed', 'accepted', 'rejected', 'superseded')),
        extractor_version TEXT NOT NULL,
        correlated_wallet_id INTEGER,
        correlated_entity_id INTEGER,
        on_watchlist INTEGER NOT NULL DEFAULT 0,
        first_seen_at TEXT NOT NULL,
        last_seen_at TEXT NOT NULL,
        UNIQUE (document_id, subject_kind, subject_type, subject_value, candidate_label)
    )
    """,
    f"CREATE INDEX IF NOT EXISTS ix_web_intel_claims_subject "
    f"ON {CLAIMS_TABLE}(chain, subject_value)",
    f"CREATE INDEX IF NOT EXISTS ix_web_intel_claims_label ON {CLAIMS_TABLE}(candidate_label)",
    f"CREATE INDEX IF NOT EXISTS ix_web_intel_claims_domain ON {CLAIMS_TABLE}(taxonomy_domain)",
    f"CREATE INDEX IF NOT EXISTS ix_web_intel_claims_review ON {CLAIMS_TABLE}(review_status)",
)


def ensure_claims_table(conn: Any) -> None:
    for stmt in _DDL:
        conn.execute(text(stmt))


def claims_table_exists(conn: Any) -> bool:
    row = conn.execute(
        text("SELECT 1 FROM sqlite_master WHERE type='table' AND name=:n"), {"n": CLAIMS_TABLE}
    ).first()
    return row is not None


# ------------------------------------------------------------------ reliability

# Priors for how much weight an external claim from a source category deserves. These are
# design priors, not measured precision.
CATEGORY_RELIABILITY: dict[str, float] = {
    "docs": 0.75,
    "security_advisory": 0.75,
    "incident_report": 0.65,
    "feed": 0.50,
    "general": 0.45,
}

# Per-source overrides (an operator can also set selectors.reliability on a source row).
SOURCE_RELIABILITY: dict[str, float] = {
    "ethereum_docs": 0.80,
    "solana_docs": 0.80,
    "eips_ethereum": 0.80,
    "openzeppelin_security": 0.78,
    "trail_of_bits_blog": 0.72,
    "ethereum_foundation_blog": 0.75,
    "rekt_news_rss": 0.62,
    "rekt_leaderboard": 0.65,
    "immunefi_medium": 0.60,
    "slowmist_medium": 0.60,
}


def source_reliability(source: dict[str, Any]) -> float:
    selectors = source.get("selectors")
    raw = (
        cast(dict[str, Any], selectors).get("reliability") if isinstance(selectors, dict) else None
    )
    if raw is not None:
        try:
            return max(0.0, min(1.0, float(raw)))
        except (TypeError, ValueError):
            pass
    key = str(source.get("source_key") or "")
    if key in SOURCE_RELIABILITY:
        return SOURCE_RELIABILITY[key]
    return CATEGORY_RELIABILITY.get(str(source.get("category") or "general"), 0.45)


# ------------------------------------------------------------------ candidate labels

# (taxonomy domain, candidate label, keyword patterns, base signal strength)
_SIGNALS: tuple[tuple[str, str, tuple[str, ...], float], ...] = (
    (
        "security",
        "security.exploit",
        (
            "exploit",
            "exploited",
            "exploiter",
            "hack",
            "hacked",
            "hacker",
            "hackers",
            "attack",
            "attacker",
            "attackers",
            "drained",
            "stolen",
            "theft",
        ),
        0.7,
    ),
    (
        "security",
        "security.vulnerability",
        (
            "vulnerability",
            "vulnerabilities",
            "vulnerable",
            "cve",
            "advisory",
            "disclosure",
            "security flaw",
        ),
        0.6,
    ),
    (
        "security",
        "security.rug_pull",
        ("rug pull", "rugpull", "rug-pull", "rugged", "exit scam"),
        0.75,
    ),
    (
        "security",
        "security.phishing",
        ("phishing", "phisher", "drainer", "wallet drainer", "address poisoning"),
        0.75,
    ),
    (
        "security",
        "security.private_key_compromise",
        (
            "private key compromise",
            "compromised private key",
            "private key leak",
            "leaked private key",
            "seed phrase",
            "key compromise",
        ),
        0.7,
    ),
    ("security", "security.scam", ("scam", "scammer", "scammers", "ponzi", "honeypot"), 0.65),
    ("security", "security.sanctioned", ("sanctioned", "ofac", "lazarus"), 0.7),
    ("security", "security.mixer_usage", ("tornado cash", "mixer", "mixing service"), 0.6),
    ("mev", "mev.sandwich", ("sandwich", "sandwiched", "sandwich attack"), 0.75),
    (
        "mev",
        "mev.frontrun",
        ("frontrun", "frontrunning", "front-run", "front-running", "backrun", "backrunning"),
        0.7,
    ),
    ("mev", "mev.arbitrage", ("arbitrage", "arbitrageur", "arbitrageurs"), 0.7),
    (
        "mev",
        "mev.participant",
        ("mev", "maximal extractable value", "searcher", "searchers", "block builder", "flashbots"),
        0.6,
    ),
    ("venue", "venue.bridge", ("bridge", "bridges", "bridging"), 0.6),
    ("venue", "venue.exchange", ("exchange", "cex", "centralized exchange", "hot wallet"), 0.5),
    ("venue", "venue.dex", ("dex", "decentralized exchange", "amm"), 0.55),
    (
        "venue",
        "venue.liquidity_pool",
        (
            "liquidity pool",
            "liquidity pools",
            "lp token",
            "liquidity provider",
            "liquidity providers",
        ),
        0.55,
    ),
    (
        "xchain",
        "xchain.cross_chain",
        ("cross-chain", "cross chain", "multichain", "multi-chain", "interoperability"),
        0.6,
    ),
    (
        "defi",
        "defi.lending",
        ("lending", "borrowing", "collateral", "liquidation", "liquidations"),
        0.55,
    ),
    ("defi", "defi.flash_loan", ("flash loan", "flashloan", "flash loans", "flash-loan"), 0.75),
    ("defi", "defi.staking", ("staking", "staked", "liquid staking", "restaking"), 0.55),
    (
        "defi",
        "defi.oracle",
        ("oracle", "oracles", "price feed", "price manipulation", "oracle manipulation"),
        0.6,
    ),
    ("defi", "defi.protocol", ("defi",), 0.45),
    (
        "token",
        "token.memecoin",
        ("memecoin", "memecoins", "meme coin", "meme coins", "pump.fun"),
        0.7,
    ),
    ("token", "token.stablecoin", ("stablecoin", "stablecoins"), 0.65),
    ("token", "token.airdrop", ("airdrop", "airdrops"), 0.6),
    (
        "token",
        "token.launch",
        ("token launch", "fair launch", "token generation event", "presale"),
        0.55,
    ),
    ("trade", "trade.whale", ("whale", "whales"), 0.65),
    ("trade", "trade.sniper", ("sniper", "snipers", "sniping", "sniper bot"), 0.7),
    ("trade", "trade.wash_trading", ("wash trading", "wash trade", "wash trades"), 0.7),
    (
        "trade",
        "trade.high_frequency",
        ("high-frequency trading", "trading bot", "trading bots"),
        0.6,
    ),
    ("entity", "entity.deployer", ("deployer", "deployed by", "contract creator"), 0.6),
    ("entity", "entity.multisig", ("multisig", "multi-sig", "gnosis safe"), 0.65),
    ("entity", "entity.treasury", ("treasury",), 0.5),
    (
        "code",
        "code.smart_contract",
        ("smart contract", "smart contracts", "solidity", "upgradeable proxy"),
        0.45,
    ),
    ("code", "code.solana_program", ("solana program", "anchor program", "bpf program"), 0.55),
    ("gov", "gov.governance", ("governance", "dao", "governance proposal", "delegates"), 0.55),
    (
        "nft",
        "nft.digital_asset",
        ("nft", "nfts", "erc-721", "erc721", "erc-1155", "non-fungible"),
        0.65,
    ),
    ("tx", "tx.money_laundering", ("money laundering", "laundering", "laundered"), 0.7),
)


def _compile(p: str) -> re.Pattern[str]:
    return re.compile(r"(?<![a-z0-9])" + re.escape(p) + r"(?![a-z0-9])", re.IGNORECASE)


_COMPILED = tuple(
    (domain, label, tuple(_compile(p) for p in pats), strength)
    for domain, label, pats, strength in _SIGNALS
)

# Negation / hypothetical markers shortly before a keyword weaken the signal.
_NEGATION_RE = re.compile(
    r"(?<![a-z])(not|no|never|without|prevent\w*|mitigat\w*|protect\w*|avoid\w*|against)"
    r"\s+(\w+\s+){0,2}$",
    re.IGNORECASE,
)

# Role phrases that tie an address to a role when they appear shortly BEFORE the address.
_ROLE_RULES: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    (
        "security",
        "security.exploiter_address",
        re.compile(r"(attacker|exploiter|hacker)('s)?(\s+\w+){0,3}[:\s(]*$", re.IGNORECASE),
    ),
    (
        "entity",
        "entity.deployer",
        re.compile(r"(deployer|deployed by|creator)(\s+\w+){0,3}[:\s(]*$", re.IGNORECASE),
    ),
    (
        "code",
        "code.token_contract",
        re.compile(
            r"(token|mint|erc-?20|spl token)(\s+(contract|address)){0,2}[:\s(]*$", re.IGNORECASE
        ),
    ),
    (
        "code",
        "code.proxy_contract",
        re.compile(r"(proxy|implementation)(\s+(contract|address)){0,2}[:\s(]*$", re.IGNORECASE),
    ),
    (
        "venue",
        "venue.liquidity_pool",
        re.compile(r"(pool|pair)(\s+(contract|address)){0,2}[:\s(]*$", re.IGNORECASE),
    ),
    (
        "venue",
        "venue.bridge",
        re.compile(r"(bridge)(\s+(contract|address)){0,2}[:\s(]*$", re.IGNORECASE),
    ),
    ("code", "code.solana_program", re.compile(r"(program|program id)[:\s(]*$", re.IGNORECASE)),
    (
        "entity",
        "entity.multisig",
        re.compile(r"(multisig|multi-sig|safe)(\s+(wallet|address)){0,2}[:\s(]*$", re.IGNORECASE),
    ),
)

# Boilerplate phrases that contain a signal keyword but carry no classification meaning.
_BOILERPLATE_PHRASES: tuple[str, ...] = ("hacker news", "news.ycombinator")

# Keyword matching alone is noisy, so document-level keyword claims are damped.
DOC_KEYWORD_FACTOR = 0.6

_ADDRESS_SUBJECT_TYPES = frozenset(
    {"eth_address", "contract_address", "sol_address", "sol_program", "ens_name"}
)

_DOC_CATEGORY_PRIOR: dict[str, tuple[str, str, float]] = {
    "incident_report": ("security", "security.incident_report", 0.6),
    "security_advisory": ("security", "security.advisory_document", 0.5),
    "docs": ("code", "code.documentation", 0.4),
}


@dataclass(slots=True)
class CandidateClaim:
    subject_kind: str  # 'document' | 'entity'
    subject_type: str
    chain: str
    subject_value: str
    taxonomy_domain: str
    candidate_label: str
    rule_id: str
    evidence_snippet: str
    signal_strength: float


def _clean(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def _signals_in(text_value: str) -> list[tuple[str, str, float, str, str]]:
    """Return (domain, label, strength, matched_keyword, snippet) for signals in text."""
    out: list[tuple[str, str, float, str, str]] = []
    for domain, label, pats, strength in _COMPILED:
        for pat in pats:
            m = None
            for cand in pat.finditer(text_value):
                around = text_value[max(0, cand.start() - 12) : cand.end() + 12].lower()
                if any(b in around for b in _BOILERPLATE_PHRASES):
                    continue
                m = cand
                break
            if m is None:
                continue
            before = text_value[max(0, m.start() - 40) : m.start()]
            s = strength * (0.5 if _NEGATION_RE.search(before) else 1.0)
            lo = max(0, m.start() - 120)
            hi = min(len(text_value), m.end() + 120)
            out.append((domain, label, s, m.group(0), _clean(text_value[lo:hi])))
            break
    return out


def _window(text_value: str, needle: str, radius: int = 220) -> str | None:
    if not needle:
        return None
    idx = text_value.lower().find(needle.lower())
    if idx < 0:
        return None
    lo = max(0, idx - radius)
    hi = min(len(text_value), idx + len(needle) + radius)
    return text_value[lo:hi]


# Contexts that are page furniture or credit lists rather than statements about an address.
_BOILERPLATE_CONTEXT_RE = re.compile(
    r"(donat\w*|all rights reserved|copyright|©|tip jar|support (?:us|rekt))", re.IGNORECASE
)
_CREDIT_LIST_RE = re.compile(r"\(\s*@|<[^>]*@[^>]*>|[\w.+-]+@[\w-]+\.[a-z]{2,}", re.IGNORECASE)


def _is_credit_or_boilerplate(window: str) -> bool:
    """True for donation footers and author/credit lists (e.g. EIP author lines)."""
    if _BOILERPLATE_CONTEXT_RE.search(window):
        return True
    return len(_CREDIT_LIST_RE.findall(window)) >= 2


# Chain names are listed as protocol names by the entity extractor, but a mention of a chain
# is not a protocol classification.
_CHAIN_NAME_SUBJECTS = frozenset({"ethereum", "solana", "arbitrum", "optimism"})


# Max character distance between a protocol-name mention and a keyword attributed to it.
CONTEXT_KEYWORD_RADIUS = 60
_PROXIMITY_SUBJECT_TYPES = frozenset(
    {"protocol_name", "eth_address", "contract_address", "sol_address", "sol_program"}
)


def _keyword_near(window: str, subject: str, keyword: str, radius: int) -> bool:
    """True if some occurrence of keyword lies within radius chars of some occurrence of subject."""
    if not subject or not keyword:
        return False
    low = window.lower()
    subj_positions = [m.start() for m in re.finditer(re.escape(subject.lower()), low)]
    kw_positions = [(m.start(), m.end()) for m in re.finditer(re.escape(keyword.lower()), low)]
    for sp in subj_positions:
        se = sp + len(subject)
        for ks, ke in kw_positions:
            if ks >= se:
                gap = ks - se
            elif ke <= sp:
                gap = sp - ke
            else:
                gap = 0
            if gap <= radius:
                return True
    return False


def derive_claims(
    *,
    title: str | None,
    text_value: str,
    source_category: str,
    entities: list[dict[str, Any]],
) -> list[CandidateClaim]:
    """Derive candidate classification claims from a document and its extracted entities.

    ``entities`` items: dicts with entity_type, chain, value, normalized_value, context_snippet.
    All results are external claims (callers stamp provenance and statuses).
    """
    claims: list[CandidateClaim] = []
    seen: set[tuple[str, str, str, str]] = set()

    def add(c: CandidateClaim) -> None:
        key = (c.subject_kind, c.subject_type, c.subject_value, c.candidate_label)
        if key not in seen and len(claims) < MAX_CLAIMS_PER_DOCUMENT:
            seen.add(key)
            claims.append(c)

    head = "\n".join(p for p in (title or "", text_value or "") if p)

    prior = _DOC_CATEGORY_PRIOR.get(source_category)
    if prior is not None:
        add(
            CandidateClaim(
                "document",
                "document",
                "unknown",
                "",
                prior[0],
                prior[1],
                f"source_category:{source_category}",
                (title or "")[:MAX_SNIPPET_CHARS],
                prior[2],
            )
        )
    doc_signals = _signals_in(head)
    for domain, label, strength, kw, snippet in doc_signals:
        add(
            CandidateClaim(
                "document",
                "document",
                "unknown",
                "",
                domain,
                label,
                f"keyword:{kw.lower()}",
                snippet[:MAX_SNIPPET_CHARS],
                round(strength * DOC_KEYWORD_FACTOR, 3),
            )
        )

    strong_doc = [(d, lab, s) for d, lab, s, _, _ in doc_signals if s >= 0.6]
    for ent in entities:
        etype = str(ent.get("entity_type") or "")
        chain = str(ent.get("chain") or "unknown")
        value = str(ent.get("normalized_value") or ent.get("value") or "")
        if not value:
            continue
        if etype == "protocol_name" and value.lower() in _CHAIN_NAME_SUBJECTS:
            continue  # a chain mention is not a protocol subject
        snippet = str(ent.get("context_snippet") or "")
        raw_value = str(ent.get("value") or value)
        window = _window(text_value or "", raw_value) or snippet
        local = _signals_in(window)
        if etype in _PROXIMITY_SUBJECT_TYPES:
            # List/table/index pages (incident leaderboards, the EIP index) put unrelated
            # entries within the context window; keep only keywords close to this subject.
            local = [
                x for x in local if _keyword_near(window, raw_value, x[3], CONTEXT_KEYWORD_RADIUS)
            ]
        # ENS names in crawled pages are overwhelmingly author credits (e.g. EIP author
        # lists); nearby keywords describe neighbouring proposals, not the name's owner.
        if etype == "ens_name":
            local = []
        for domain, label, strength, kw, _ in local:
            add(
                CandidateClaim(
                    "entity",
                    etype,
                    chain,
                    value,
                    domain,
                    label,
                    f"entity_context:{kw.lower()}",
                    _clean(window)[:MAX_SNIPPET_CHARS],
                    round(strength, 3),
                )
            )
        # Document-level topics are only weakly attributed to an address, and never to an
        # ENS name (usually an author credit) or to addresses in boilerplate / credit lists.
        if (
            not local
            and etype in _ADDRESS_SUBJECT_TYPES
            and etype != "ens_name"
            and not _is_credit_or_boilerplate(window)
        ):
            for domain, label, strength in strong_doc[:3]:
                add(
                    CandidateClaim(
                        "entity",
                        etype,
                        chain,
                        value,
                        domain,
                        label,
                        "document_signal",
                        _clean(snippet or window)[:MAX_SNIPPET_CHARS],
                        round(strength * 0.6, 3),
                    )
                )
        pos = window.lower().find(raw_value.lower())
        if pos > 0 and etype in {"eth_address", "contract_address", "sol_address", "sol_program"}:
            before = window[max(0, pos - 60) : pos]
            for domain, label, pat in _ROLE_RULES:
                if pat.search(before):
                    if label == "code.solana_program" and chain != "solana":
                        continue
                    add(
                        CandidateClaim(
                            "entity",
                            etype,
                            chain,
                            value,
                            domain,
                            label,
                            "role_phrase",
                            _clean(window)[:MAX_SNIPPET_CHARS],
                            0.75,
                        )
                    )
        if etype == "token_symbol":
            add(
                CandidateClaim(
                    "entity",
                    etype,
                    chain,
                    value,
                    "token",
                    "token.symbol_mention",
                    "cashtag",
                    snippet[:MAX_SNIPPET_CHARS],
                    0.5,
                )
            )
        if etype == "protocol_name":
            add(
                CandidateClaim(
                    "entity",
                    etype,
                    chain,
                    value,
                    "defi",
                    "defi.protocol_mention",
                    "protocol_dictionary",
                    snippet[:MAX_SNIPPET_CHARS],
                    0.5,
                )
            )
    return claims


def claim_confidence(signal_strength: float, reliability: float, extraction_conf: float) -> float:
    """External-claim confidence, capped so a web claim never looks like verified fact."""
    raw = max(0.0, signal_strength) * max(0.0, reliability) * max(0.0, extraction_conf) / 0.75
    return round(min(EXTERNAL_CLAIM_CONFIDENCE_CAP, raw), 4)


def _iso(dt: datetime | str) -> str:
    return dt.isoformat() if isinstance(dt, datetime) else str(dt)


def store_claims(
    conn: Any,
    *,
    document_id: int,
    source: dict[str, Any],
    source_url: str,
    content_hash: str,
    fetched_at: datetime | str,
    claims: list[CandidateClaim],
    extraction_conf: dict[tuple[str, str], float] | None = None,
    correlations: dict[tuple[str, str], tuple[int | None, int | None, bool]] | None = None,
) -> dict[str, int]:
    """Upsert claims for one document version. Returns counts."""
    ensure_claims_table(conn)
    now = _iso(fetched_at)
    reliability = source_reliability(source)
    category = str(source.get("category") or "general")
    inserted = updated = 0
    current_keys: set[tuple[str, str, str, str]] = set()
    for c in claims:
        key = (c.subject_kind, c.subject_type, c.subject_value, c.candidate_label)
        current_keys.add(key)
        econf = 0.8
        if extraction_conf and c.subject_kind == "entity":
            econf = extraction_conf.get((c.subject_type, c.subject_value), 0.8)
        conf = claim_confidence(c.signal_strength, reliability, econf)
        corr = (correlations or {}).get((c.subject_type, c.subject_value), (None, None, False))
        params = {
            "d": document_id,
            "sk": c.subject_kind,
            "st": c.subject_type,
            "sv": c.subject_value,
            "cl": c.candidate_label,
        }
        existing = conn.execute(
            text(
                f"SELECT id, review_status FROM {CLAIMS_TABLE} WHERE document_id=:d "  # noqa: S608
                "AND subject_kind=:sk AND subject_type=:st AND subject_value=:sv "
                "AND candidate_label=:cl"
            ),
            params,
        ).first()
        if existing is None:
            conn.execute(
                text(
                    f"INSERT INTO {CLAIMS_TABLE} (document_id, source_id, subject_kind, "  # noqa: S608
                    "subject_type, chain, subject_value, taxonomy_domain, candidate_label, "
                    "rule_id, evidence_snippet, source_url, source_category, fetched_at, "
                    "content_hash, source_reliability, signal_strength, confidence, "
                    "evidence_class, assertion, verification_status, review_status, "
                    "extractor_version, correlated_wallet_id, correlated_entity_id, "
                    "on_watchlist, first_seen_at, last_seen_at) VALUES (:d, :sid, :sk, :st, "
                    ":ch, :sv, :dom, :cl, :rule, :snip, :url, :cat, :fa, :hash, :rel, :sig, "
                    ":conf, 'external_claim', 'claimed', 'unverified', 'proposed', :ev, :cw, "
                    ":ce, :wl, :fa, :fa)"
                ),
                {
                    **params,
                    "sid": int(source["id"]),
                    "ch": c.chain,
                    "dom": c.taxonomy_domain,
                    "rule": c.rule_id,
                    "snip": c.evidence_snippet[:MAX_SNIPPET_CHARS],
                    "url": source_url,
                    "cat": category,
                    "fa": now,
                    "hash": content_hash,
                    "rel": reliability,
                    "sig": c.signal_strength,
                    "conf": conf,
                    "ev": EXTRACTOR_VERSION,
                    "cw": corr[0],
                    "ce": corr[1],
                    "wl": 1 if corr[2] else 0,
                },
            )
            inserted += 1
        else:
            review = str(existing.review_status)
            conn.execute(
                text(
                    f"UPDATE {CLAIMS_TABLE} SET last_seen_at=:fa, fetched_at=:fa, "  # noqa: S608
                    "content_hash=:hash, evidence_snippet=:snip, confidence=:conf, "
                    "source_reliability=:rel, correlated_wallet_id=:cw, "
                    "correlated_entity_id=:ce, on_watchlist=:wl, review_status=:rs, "
                    "extractor_version=:ev WHERE id=:id"
                ),
                {
                    "fa": now,
                    "hash": content_hash,
                    "snip": c.evidence_snippet[:MAX_SNIPPET_CHARS],
                    "conf": conf,
                    "rel": reliability,
                    "cw": corr[0],
                    "ce": corr[1],
                    "wl": 1 if corr[2] else 0,
                    "rs": "proposed" if review == "superseded" else review,
                    "ev": EXTRACTOR_VERSION,
                    "id": existing.id,
                },
            )
            updated += 1

    superseded = 0
    rows = conn.execute(
        text(
            f"SELECT id, subject_kind, subject_type, subject_value, candidate_label "  # noqa: S608
            f"FROM {CLAIMS_TABLE} WHERE document_id=:d AND review_status='proposed'"
        ),
        {"d": document_id},
    ).all()
    for r in rows:
        if (r.subject_kind, r.subject_type, r.subject_value, r.candidate_label) not in current_keys:
            conn.execute(
                text(f"UPDATE {CLAIMS_TABLE} SET review_status='superseded' WHERE id=:id"),  # noqa: S608
                {"id": r.id},
            )
            superseded += 1
    return {"inserted": inserted, "updated": updated, "superseded": superseded}

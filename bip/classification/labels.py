"""Dynamic label engine: hierarchical taxonomy registry with stable IDs, synonyms,
duplicate detection, versioning, lifecycle and honest concept counts.

Definitions are data. Seeding maps BIP's existing taxonomies (``bip.ml.taxonomy``,
``bip.entities.labels`` categories, source-tracer roles, worthy-wallet noise categories,
discovery detectors and intelligence-memory facts) onto concepts; it never generates
concepts combinatorially, and token/pool-specific labels are assignment qualifiers, not
concepts.
"""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import Connection

from bip.classification.chains import expand_chains, known_chains
from bip.db.types import utcnow
from bip.entities.labels import CATEGORIES as ENTITY_LABEL_CATEGORIES
from bip.ml import taxonomy as ml_taxonomy

J = dict[str, Any]

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"

DOMAINS: tuple[tuple[str, str, str], ...] = (
    ("entity", "Wallets and entities", "Account types and entity roles."),
    ("token", "Tokens", "Token categories including memecoins and token activity."),
    ("code", "Smart contracts and programs", "Contract and Solana program classifications."),
    ("defi", "DeFi protocols and applications", "Protocols, pools and DeFi activity."),
    ("venue", "Exchanges, bridges and liquidity venues", "Exchange, bridge and venue roles."),
    ("tx", "Transactions and execution patterns", "Transaction-level patterns and signals."),
    ("trade", "Trading and financial behaviour", "Trading behaviour and activity patterns."),
    ("mev", "MEV and arbitrage", "MEV and arbitrage participation."),
    ("security", "Scams, exploits and security indicators", "Risk and security indicators."),
    ("gov", "Governance and ecosystem activity", "DAO and ecosystem activity."),
    ("nft", "NFTs and digital assets", "NFT-related behaviour."),
    ("xchain", "Cross-chain relationships", "Funding, deployment and interaction relationships."),
    ("unknown", "Unknown and emerging activity", "Candidates proposed by unknown discovery."),
)

# Domain placement of the existing ML taxonomy labels (the ML dimension is kept separately).
_ML_DOMAIN: dict[str, str] = {
    "exchange_hot_wallet": "venue",
    "exchange_cold_wallet": "venue",
    "exchange_deposit_wallet": "venue",
    "defi_trader": "defi",
    "high_frequency_activity": "trade",
    "arbitrage_participant": "mev",
    "mev_participant": "mev",
    "market_maker": "trade",
    "liquidity_provider": "defi",
    "high_value_participant": "trade",
    "long_term_holder": "trade",
    "short_term_trader": "trade",
    "automated_bot": "trade",
    "treasury_wallet": "entity",
    "dao_related": "gov",
    "protocol_operator": "defi",
    "token_or_nft_deployer": "entity",
    "contract_deployer": "entity",
    "bridge_related": "xchain",
    "staking_participant": "defi",
    "validator_related": "entity",
    "miner_related": "entity",
    "fund_or_institutional_treasury": "entity",
    "low_activity_or_new": "trade",
    "potentially_malicious_behaviour": "security",
    "smart_contract": "code",
    "token_contract": "token",
    "defi_protocol_contract": "defi",
    "bridge_contract": "xchain",
    "solana_program": "code",
}

_ENTITY_CATEGORY_DOMAIN = {
    "exchange": "venue",
    "protocol": "defi",
    "bridge": "xchain",
    "market_maker": "trade",
    "treasury": "entity",
    "team": "entity",
    "other": "entity",
}


ALL_CHAINS: tuple[str, ...] = known_chains()


@dataclass(frozen=True)
class Concept:
    key: str
    name: str
    description: str
    subject_kinds: tuple[str, ...]
    chains: tuple[str, ...] = ALL_CHAINS
    parent: str | None = None
    dimension: str | None = None
    kind: str = "concept"
    sensitive: bool = False
    sources: tuple[tuple[str, str], ...] = ()
    synonyms: tuple[str, ...] = ()
    slots: tuple[tuple[str, str], ...] = ()
    definition: dict[str, Any] = field(default_factory=dict)


def normalize(value: str) -> str:
    """Unicode NFKC, casefold, trim, collapse separators/punctuation to single spaces."""
    v = unicodedata.normalize("NFKC", value).casefold().strip()
    v = re.sub(r"[\s_\-./:;,()\[\]{}]+", " ", v)
    return re.sub(r"\s+", " ", v).strip()


def slugify(value: str) -> str:
    return normalize(value).replace(" ", "_")


def canonical_key(domain: str, slug: str) -> str:
    return f"{slugify(domain)}.{slugify(slug)}"


def label_uid(key: str) -> str:
    """Stable, deterministic UID derived from the canonical key (never changes on rename)."""
    digest = hashlib.sha256(("bip-label:" + key).encode()).digest()
    n = int.from_bytes(digest[:16], "big")
    out = []
    for _ in range(26):
        out.append(_CROCKFORD[n & 31])
        n >>= 5
    return "bip:lbl:" + "".join(reversed(out))


def tokens(value: str) -> set[str]:
    stop = {"a", "an", "the", "of", "or", "and", "with", "in", "to", "for", "by", "is", "behaviour"}
    return {t for t in normalize(value).split() if t not in stop}


def jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def is_human(actor: str) -> bool:
    a = (actor or "").strip().lower()
    if not a:
        return False
    return not a.startswith(("ai:", "signal:", "bip:", "ml:", "llm:", "system", "discovery"))


class ReviewError(ValueError):
    pass


def seed_concepts() -> list[Concept]:
    out: list[Concept] = []
    for lab in ml_taxonomy.ALL:
        dom = _ML_DOMAIN.get(lab.id, "entity")
        kinds: tuple[str, ...] = (
            ("wallet", "contract") if lab.dimension == "account_type" else ("wallet",)
        )
        if lab.id in (
            "smart_contract",
            "token_contract",
            "defi_protocol_contract",
            "bridge_contract",
        ):
            kinds = ("contract", "wallet")
        if lab.id == "solana_program":
            kinds = ("program", "wallet")
        out.append(
            Concept(
                key=f"{dom}.{lab.id}",
                name=lab.id.replace("_", " "),
                description=lab.description,
                subject_kinds=kinds,
                chains=tuple(lab.chains),
                dimension=lab.dimension,
                sensitive=lab.sensitive,
                sources=(("bip.ml.taxonomy", lab.id),),
                synonyms=(lab.id,),
                definition={
                    "ml_taxonomy_id": lab.id,
                    "ml_taxonomy_version": ml_taxonomy.TAXONOMY_VERSION,
                    "rule_detectable": lab.rule_detectable,
                },
            )
        )
    for cat in ENTITY_LABEL_CATEGORIES:
        syn = (f"entity_label:{cat}",)
        reuse = {"market_maker": "trade.market_maker"}.get(cat)
        if reuse:  # same role as an ML concept: add provenance, do not duplicate
            out.append(
                Concept(
                    key=reuse,
                    name="",
                    description="",
                    subject_kinds=(),
                    sources=(("bip.entities.labels", cat),),
                    synonyms=syn,
                )
            )
            continue
        dom = _ENTITY_CATEGORY_DOMAIN[cat]
        out.append(
            Concept(
                key=f"{dom}.attributed_{cat}",
                name=f"attributed {cat.replace('_', ' ')}",
                description=(
                    f"Reviewed attribution: the entity is attributed to a {cat.replace('_', ' ')} "
                    "(from BIP reviewed entity labels)."
                ),
                subject_kinds=("wallet", "contract", "token", "pool", "program"),
                sources=(("bip.entities.labels", cat),),
                synonyms=syn,
            )
        )
    W, C = ("wallet",), ("wallet", "contract")
    extra: list[Concept] = [
        # source-tracer operational roles
        Concept(
            "trade.exchange_sweeper",
            "exchange sweeper",
            "Deposit/collection wallet that sweeps funds onward (source-tracer role).",
            W,
            parent="venue.exchange_deposit_wallet",
            sources=(("bip.intel.source_tracer", "exchange_sweeper"),),
        ),
        Concept(
            "mev.mev_arb_bot",
            "MEV / arbitrage bot",
            "Automated high-frequency wallet with MEV or arbitrage-like flow (source-tracer role).",
            W,
            parent="mev.mev_participant",
            sensitive=True,
            sources=(("bip.intel.source_tracer", "mev_arb_bot"),),
        ),
        Concept(
            "trade.trading_bot",
            "trading bot",
            "Automated trading wallet (source-tracer role).",
            W,
            parent="trade.automated_bot",
            sources=(("bip.intel.source_tracer", "trading_bot"),),
        ),
        Concept(
            "xchain.bridge_or_relayer",
            "bridge or relayer",
            "Bridge or relayer-like operational wallet (source-tracer role).",
            W,
            parent="xchain.bridge_related",
            sources=(("bip.intel.source_tracer", "bridge_or_relayer"),),
        ),
        Concept(
            "entity.whale_or_treasury",
            "whale or treasury",
            "Large-balance wallet with treasury-like flows (source-tracer role).",
            W,
            sources=(("bip.intel.source_tracer", "whale_or_treasury"),),
        ),
        Concept(
            "trade.unknown_high_volume",
            "high-volume wallet, role unknown",
            "High-volume wallet whose operational role could not be determined.",
            W,
            sources=(("bip.intel.source_tracer", "unknown_high_volume"),),
        ),
        Concept(
            "entity.cold_wallet_or_treasury",
            "cold wallet or treasury",
            "Large, rarely moving wallet that funds other wallets (source-tracer funder role).",
            W,
            sources=(("bip.intel.source_tracer", "cold_wallet_or_treasury"),),
        ),
        # worthy-wallet noise registry categories (known infrastructure addresses)
        Concept(
            "venue.cex_exchange_address",
            "known exchange address",
            "Address listed in BIP's known-noise registry as an exchange (CEX) address.",
            C,
            parent="venue.exchange_hot_wallet",
            synonyms=("cex",),
            sources=(("bip.discovery.worthy_wallets", "cex_*"),),
        ),
        Concept(
            "defi.dex_router",
            "DEX router or aggregator",
            "Address listed as a DEX router, aggregator, AMM program or pool manager.",
            ("contract", "program", "wallet"),
            sources=(("bip.discovery.worthy_wallets", "dex_*"),),
        ),
        Concept(
            "xchain.bridge_infrastructure",
            "bridge infrastructure",
            "Known bridge contract or gateway.",
            C,
            parent="xchain.bridge_contract",
            sources=(("bip.discovery.worthy_wallets", "bridge_*"),),
        ),
        Concept(
            "code.system_program_or_contract",
            "system program or contract",
            "Chain system program, wrapped-native contract or compute-budget program.",
            ("contract", "program", "token"),
            sources=(("bip.discovery.worthy_wallets", "system_*"),),
        ),
        Concept(
            "entity.burn_address",
            "burn or null address",
            "Null or burn address.",
            W,
            sources=(("bip.discovery.worthy_wallets", "burn_address"),),
        ),
        # intelligence-memory facts
        Concept(
            "code.contract",
            "contract",
            "Address observed as a deployed contract.",
            ("contract",),
            sources=(("bip.intel.memory", "kind=contract"),),
        ),
        Concept(
            "venue.liquidity_pool",
            "liquidity pool",
            "Address observed as a liquidity pool.",
            ("pool",),
            sources=(("bip.intel.memory", "pool"),),
        ),
        Concept(
            "token.token",
            "token",
            "Address or mint observed as a token.",
            ("token",),
            sources=(("bip.intel.memory", "kind=token"),),
        ),
        Concept(
            "code.solana_program_deployment",
            "Solana program deployment",
            "Program observed in Solana discovery.",
            ("program",),
            chains=("solana",),
            sources=(("bip.intel.memory", "announced=program"),),
        ),
        Concept(
            "token.mint_announced",
            "newly announced mint",
            "SPL/Token-2022 mint observed at creation by the Solana collector.",
            ("token",),
            chains=("solana",),
            parent="token.token",
            sources=(("bip.intel.memory", "announced=mint"),),
        ),
        Concept(
            "token.token_2022_mint",
            "Token-2022 mint",
            "Mint created with the Token-2022 program.",
            ("token",),
            chains=("solana",),
            parent="token.token",
            sources=(("bip.intel.memory", "announced.token_program"),),
        ),
        Concept(
            "entity.contract_deployer",
            "contract deployer",
            "Wallet that deployed one or more contracts.",
            W,
            synonyms=("deployer",),
            sources=(("bip.intel.memory", "role:deployer"), ("bip.ml.rules", "contract_deployer")),
        ),
        Concept(
            "entity.repeat_contract_deployer",
            "repeat contract deployer",
            "Wallet that deployed several (3 or more) contracts.",
            W,
            parent="entity.contract_deployer",
            sources=(("bip.intel.memory", "role:deployer>=3"),),
        ),
        Concept(
            "entity.serial_deployer",
            "serial deployer",
            "Wallet that deployed many contracts (10 or more observed).",
            W,
            parent="entity.repeat_contract_deployer",
            sources=(("bip.intel.memory", "role:deployer>=10"),),
        ),
        Concept(
            "token.active_token",
            "token with stored transfer activity",
            "Token with stored transfers.",
            ("token",),
            sources=(("bip.intel.memory", "token_activity"),),
        ),
        Concept(
            "entity.active_wallet",
            "wallet with stored transfers",
            "Wallet or contract with stored incoming or outgoing transfers.",
            C,
            sources=(("bip.intel.memory", "activity"),),
        ),
        Concept(
            "entity.high_activity_wallet",
            "high stored activity",
            "Entity whose stored transfer activity reached a high power-of-two level.",
            C,
            parent="entity.active_wallet",
            sources=(("bip.intel.memory", "activity.level"),),
        ),
        Concept(
            "xchain.funded_by",
            "funded by",
            "Received its first stored native funding from a given wallet (parameterised; the "
            "funder is an assignment qualifier, not a concept).",
            C,
            kind="parameterized",
            slots=(("funder", "wallet"),),
            sources=(("bip.intel.memory", "funded_by:*"),),
        ),
        Concept(
            "xchain.deployed_by",
            "deployed by",
            "Contract created by a given deployer (parameterised).",
            ("contract", "token", "pool"),
            kind="parameterized",
            slots=(("deployer", "wallet"),),
            sources=(("bip.intel.memory", "deployed_by"),),
        ),
        Concept(
            "xchain.common_funding_recipient",
            "recipient of a common funding source",
            "Wallet funded by a source that funded several newly seen wallets (hypothesis; "
            "parameterised by the funder).",
            W,
            kind="parameterized",
            slots=(("funder", "wallet"),),
            sources=(("entity_relationships", "funded_by:hypothesis"),),
        ),
        Concept(
            "xchain.common_funding_source",
            "common funding source",
            "Wallet that sent native funds to several wallets with no earlier stored activity.",
            W,
            sources=(("bip.discovery.detectors", "common_funding_source"),),
        ),
        Concept(
            "xchain.shared_neighbourhood",
            "shares a neighbourhood with other entities",
            "Entity that shares counterparties with other entities (discovery expansion).",
            C,
            sources=(("bip.discovery.expansion", "expansion_shared_neighbourhood"),),
        ),
        # discovery detector signals
        Concept(
            "code.newly_deployed_contract",
            "newly deployed contract",
            "Contract deployment flagged by the new-contract detector.",
            ("contract",),
            sources=(("bip.discovery.detectors", "new_contract_deployment"),),
        ),
        Concept(
            "token.newly_active_token",
            "newly active token",
            "Token flagged by the new-token-activity detector.",
            ("token",),
            sources=(("bip.discovery.detectors", "new_token_activity"),),
        ),
        Concept(
            "token.newly_discovered_solana_entity",
            "newly discovered Solana entity",
            "Mint, program or pool flagged by the Solana new-entities detector.",
            ("token", "program", "pool", "contract"),
            chains=("solana",),
            sources=(("bip.discovery.detectors", "solana_new_entities"),),
        ),
        Concept(
            "venue.newly_created_pool",
            "newly created liquidity pool",
            "Pool creation flagged by the new-liquidity-pool detector.",
            ("pool",),
            sources=(("bip.discovery.detectors", "new_liquidity_pool"),),
        ),
        Concept(
            "venue.pool_reserve_change",
            "significant pool reserve change",
            "Pool whose reserves changed significantly.",
            ("pool",),
            sources=(("bip.discovery.detectors", "pool_reserve_change"),),
        ),
        Concept(
            "token.concentrated_holders",
            "concentrated token holders",
            "Token whose stored holders are concentrated.",
            ("token",),
            sources=(("bip.discovery.detectors", "holder_concentration"),),
        ),
        Concept(
            "tx.large_transfer_outlier",
            "large transfer outlier",
            "Asset with a transfer that is a robust outlier versus its baseline.",
            ("token", "wallet", "contract"),
            sources=(("bip.discovery.detectors", "large_transfer_mad"),),
        ),
        Concept(
            "entity.dormant_reactivation",
            "dormant wallet reactivation",
            "Wallet that became active again after dormancy.",
            W,
            sources=(("bip.discovery.detectors", "dormant_reactivation"),),
        ),
        Concept(
            "entity.activity_burst",
            "activity burst",
            "Wallet with a burst of activity versus its baseline.",
            W,
            sources=(("bip.discovery.detectors", "activity_burst"),),
        ),
        # external provider claims (always stored as external_claim evidence)
        Concept(
            "security.provider_flagged_risk",
            "risk flagged by an external provider",
            "An external security provider (GoPlus, RugCheck) reported one or more risks.",
            ("wallet", "contract", "token"),
            sensitive=True,
            sources=(("external_intel_snapshots", "goplus/rugcheck"),),
        ),
        Concept(
            "security.phishing_or_stealing_flag",
            "phishing or stealing-attack flag",
            "External provider flagged phishing or stealing-attack association.",
            ("wallet", "contract", "token"),
            parent="security.provider_flagged_risk",
            sensitive=True,
            sources=(("external_intel_snapshots", "goplus.risk_flags"),),
        ),
        Concept(
            "security.low_liquidity_token",
            "low liquidity token",
            "External provider reported low liquidity.",
            ("token",),
            sources=(("external_intel_snapshots", "rugcheck.risk_names"),),
        ),
        Concept(
            "token.single_holder_ownership",
            "single holder ownership",
            "External provider reported single-holder ownership.",
            ("token",),
            sources=(("external_intel_snapshots", "rugcheck.risk_names"),),
        ),
        Concept(
            "security.creator_history_of_rugged_tokens",
            "creator history of rugged tokens",
            "External provider reported the creator has rugged tokens before.",
            ("token",),
            parent="security.provider_flagged_risk",
            sensitive=True,
            sources=(("external_intel_snapshots", "rugcheck.risk_names"),),
        ),
        Concept(
            "token.copycat_token",
            "copycat token",
            "External provider reported the token imitates another token.",
            ("token",),
            sensitive=True,
            sources=(("external_intel_snapshots", "rugcheck.risk_names"),),
        ),
        Concept(
            "code.verified_contract_source",
            "verified contract source",
            "External provider reports verified source code.",
            ("contract",),
            sources=(("external_intel_snapshots", "sourcify"),),
        ),
        Concept(
            "venue.provider_reported_pool_activity",
            "pool activity reported by a provider",
            "External pool-flow snapshot mentions this pool or token.",
            ("pool", "token", "contract"),
            sources=(("external_intel_snapshots", "geckoterminal.pool_flow"),),
        ),
        Concept(
            "venue.provider_reported_trending_pool",
            "trending pool reported by a provider",
            "An external provider listed this pool among its trending pools. A provider claim,",
            ("pool",),
            sources=(("external_intel_snapshots", "geckoterminal.trending_pools"),),
        ),
        Concept(
            "trade.provider_labelled_money_flow_breakout",
            "money-flow breakout labelled by a provider",
            "A stored training sample labelled this pool as a money-flow breakout from outside"
            " provider data. Kept as an external claim, never as verified on-chain evidence.",
            ("pool",),
            sources=(("ml_training_samples", "money_flow_breakout"),),
        ),
        # ML outputs
        Concept(
            "unknown.ml_anomalous_behaviour",
            "anomalous behaviour (ML novelty)",
            "Wallet scored as unusual by BIP's anomaly model (IsolationForest). A prediction, "
            "not evidence of wrongdoing.",
            W,
            sources=(("wallet_classifications", "anomaly"),),
        ),
    ]
    out.extend(extra)
    return out


RELATIONS: tuple[tuple[str, str, str], ...] = (
    ("entity.token_or_nft_deployer", "entity.contract_deployer", "implies"),
    ("entity.serial_deployer", "entity.repeat_contract_deployer", "implies"),
    ("entity.repeat_contract_deployer", "entity.contract_deployer", "implies"),
    ("venue.exchange_hot_wallet", "venue.exchange_cold_wallet", "excludes"),
    ("entity.externally_owned_account", "code.smart_contract", "excludes"),
    ("entity.wallet_account", "code.solana_program", "excludes"),
    ("entity.wallet_account", "entity.token_account", "excludes"),
    ("entity.token_account", "code.solana_program", "excludes"),
    ("trade.low_activity_or_new", "trade.high_frequency_activity", "excludes"),
    ("entity.contract_deployer", "code.contract", "related"),
    ("mev.mev_arb_bot", "mev.arbitrage_participant", "implies"),
    ("trade.exchange_sweeper", "venue.exchange_deposit_wallet", "implies"),
    ("venue.cex_exchange_address", "venue.exchange_hot_wallet", "related"),
)


def iso(dt: datetime) -> str:
    return dt.isoformat(timespec="microseconds")


class LabelEngine:
    """Registry operations over a SQLAlchemy connection."""

    def __init__(self, conn: Connection) -> None:
        self.conn = conn

    def seed_domains(self, now: str) -> int:
        n = 0
        for code, name, desc in DOMAINS:
            r = self.conn.execute(
                text(
                    "INSERT OR IGNORE INTO taxonomy_domains(code,name,description,status,created_at,updated_at)"
                    " VALUES (:c,:n,:d,'active',:t,:t)"
                ),
                {"c": code, "n": name, "d": desc, "t": now},
            )
            n += r.rowcount or 0
        return n

    def domain_id(self, code: str) -> int:
        v = self.conn.execute(
            text("SELECT id FROM taxonomy_domains WHERE code=:c"), {"c": code}
        ).scalar()
        if v is None:  # new domains can be added as data
            now = iso(utcnow())
            self.conn.execute(
                text(
                    "INSERT INTO taxonomy_domains(code,name,description,status,created_at,updated_at)"
                    " VALUES (:c,:c,NULL,'active',:t,:t)"
                ),
                {"c": code, "t": now},
            )
            v = self.conn.execute(
                text("SELECT id FROM taxonomy_domains WHERE code=:c"), {"c": code}
            ).scalar()
        return int(v or 0)

    def get(self, key_or_uid: str) -> J | None:
        row = (
            self.conn.execute(
                text("SELECT * FROM taxonomy_labels WHERE canonical_key=:k OR label_uid=:k"),
                {"k": key_or_uid},
            )
            .mappings()
            .first()
        )
        return dict(row) if row else None

    def resolve(self, term: str) -> list[J]:
        """Exact key/uid/slug, then synonyms (legacy names). Several rows = ambiguity."""
        t = term.strip()
        rows = (
            self.conn.execute(
                text("SELECT * FROM taxonomy_labels WHERE canonical_key=:t OR label_uid=:t"),
                {"t": t},
            )
            .mappings()
            .all()
        )
        if rows:
            return [dict(r) for r in rows]
        rows = (
            self.conn.execute(
                text(
                    "SELECT DISTINCT l.* FROM taxonomy_label_synonyms s JOIN taxonomy_labels l "
                    "ON l.id=s.label_id WHERE s.synonym_norm=:n"
                ),
                {"n": normalize(t)},
            )
            .mappings()
            .all()
        )
        if rows:
            return [dict(r) for r in rows]
        rows = (
            self.conn.execute(
                text("SELECT * FROM taxonomy_labels WHERE slug=:s OR lower(name)=:n"),
                {"s": slugify(t), "n": t.lower()},
            )
            .mappings()
            .all()
        )
        return [dict(r) for r in rows]

    def add_synonym(self, label_id: int, raw: str, source: str, now: str) -> None:
        self.conn.execute(
            text(
                "INSERT OR IGNORE INTO taxonomy_label_synonyms"
                "(label_id,synonym_norm,synonym_raw,language,source,created_at)"
                " VALUES (:l,:n,:r,'en',:s,:t)"
            ),
            {"l": label_id, "n": normalize(raw), "r": raw, "s": source, "t": now},
        )

    def create(
        self,
        *,
        key: str,
        name: str,
        description: str,
        subject_kinds: tuple[str, ...] | list[str],
        chains: tuple[str, ...] | list[str],
        parent_key: str | None,
        dimension: str | None,
        kind: str,
        sensitive: bool,
        origin: str,
        curation_status: str,
        lifecycle: str,
        actor: str,
        now: str,
        definition: dict[str, Any] | None = None,
    ) -> tuple[int, bool]:
        """Idempotent insert keyed by canonical_key (exact duplicate detection)."""
        existing = self.get(key)
        if existing:
            return int(existing["id"]), False
        domain = key.split(".", 1)[0]
        parent_id = None
        parent_path = f"/{domain}"
        if parent_key:
            p = self.get(parent_key)
            if p:
                parent_id = int(p["id"])
                parent_path = str(p["path"])
        slug = key.split(".", 1)[1]
        dj = json.dumps(definition or {}, sort_keys=True)
        res = self.conn.execute(
            text(
                "INSERT INTO taxonomy_labels(label_uid,canonical_key,slug,domain_id,parent_id,path,kind,"
                "subject_kinds,chains,dimension,name,description,definition_json,origin,curation_status,"
                "dataset_kind,lifecycle,sensitive,current_version,first_seen_at,last_seen_at,created_at,updated_at)"
                " VALUES (:u,:k,:s,:d,:p,:path,:kind,:sk,:ch,:dim,:n,:ds,:dj,:o,:cs,'production',:lc,:se,1,:t,:t,:t,:t)"
            ),
            {
                "u": label_uid(key),
                "k": key,
                "s": slug,
                "d": self.domain_id(domain),
                "p": parent_id,
                "path": f"{parent_path}/{slug}",
                "kind": kind,
                "sk": json.dumps(list(subject_kinds)),
                "ch": json.dumps(list(chains)),
                "dim": dimension,
                "n": name,
                "ds": description,
                "dj": dj,
                "o": origin,
                "cs": curation_status,
                "lc": lifecycle,
                "se": int(sensitive),
                "t": now,
            },
        )
        lid = int(res.lastrowid or 0)
        self.conn.execute(
            text(
                "INSERT INTO taxonomy_label_versions(label_id,version,definition_json,name,description,"
                "parent_id,change_kind,changed_by,change_note,created_at)"
                " VALUES (:l,1,:dj,:n,:ds,:p,'created',:a,'created',:t)"
            ),
            {
                "l": lid,
                "dj": dj,
                "n": name,
                "ds": description,
                "p": parent_id,
                "a": actor,
                "t": now,
            },
        )
        self.conn.execute(
            text(
                "INSERT INTO taxonomy_label_events(label_id,event,actor,note,from_state,to_state,at)"
                " VALUES (:l,:e,:a,NULL,NULL,:s,:t)"
            ),
            {
                "l": lid,
                "e": "approved" if lifecycle == "active" else "proposed",
                "a": actor,
                "s": lifecycle,
                "t": now,
            },
        )
        return lid, True

    def seed(self) -> J:
        now = iso(utcnow())
        domains = self.seed_domains(now)
        created = 0
        chains_updated = 0
        concepts = seed_concepts()
        merged: dict[str, set[str]] = {}
        for c in concepts:
            merged.setdefault(c.key, set()).update(expand_chains(c.chains))
        chains_for = {k: (("*",) if "*" in v else tuple(sorted(v))) for k, v in merged.items()}
        for c in concepts:
            if not c.name:  # provenance/synonym-only alias of an existing concept
                lab = self.get(c.key)
                if lab is None:
                    continue
                lid = int(lab["id"])
            else:
                lid, new = self.create(
                    key=c.key,
                    name=c.name,
                    description=c.description,
                    subject_kinds=c.subject_kinds,
                    chains=chains_for[c.key],
                    parent_key=c.parent,
                    dimension=c.dimension,
                    kind=c.kind,
                    sensitive=c.sensitive,
                    origin="seed_existing",
                    curation_status="seed_existing",
                    lifecycle="active",
                    actor="bip:seed",
                    now=now,
                    definition=c.definition,
                )
                created += int(new)
                if not new:  # widen applicability when the chain registry grew
                    want = json.dumps(list(chains_for[c.key]))
                    cur = self.conn.execute(
                        text("SELECT chains, origin FROM taxonomy_labels WHERE id=:i"),
                        {"i": lid},
                    ).one()
                    if cur[1] == "seed_existing" and cur[0] != want:
                        self.conn.execute(
                            text("UPDATE taxonomy_labels SET chains=:c WHERE id=:i"),
                            {"c": want, "i": lid},
                        )
                        chains_updated += 1
            for sname, sref in c.sources:
                self.conn.execute(
                    text(
                        "INSERT OR IGNORE INTO taxonomy_concept_provenance"
                        "(label_id,source_kind,source_name,source_ref,imported_at)"
                        " VALUES (:l,'bip_existing',:n,:r,:t)"
                    ),
                    {"l": lid, "n": sname, "r": sref, "t": now},
                )
            for syn in c.synonyms:
                self.add_synonym(lid, syn, "seed", now)
            for pos, (pname, rkind) in enumerate(c.slots):
                self.conn.execute(
                    text(
                        "INSERT OR IGNORE INTO taxonomy_concept_parameter_slots"
                        "(label_id,position,param_name,allowed_ref_kind) VALUES (:l,:p,:n,:k)"
                    ),
                    {"l": lid, "p": pos, "n": pname, "k": rkind},
                )
        for c in concepts:
            if c.parent:
                child, parent = self.get(c.key), self.get(c.parent)
                if child and parent and child["parent_id"] != parent["id"]:
                    self.conn.execute(
                        text("UPDATE taxonomy_labels SET parent_id=:p, path=:path WHERE id=:i"),
                        {
                            "p": parent["id"],
                            "path": f"{parent['path']}/{child['slug']}",
                            "i": child["id"],
                        },
                    )
        for a, b, rel in RELATIONS:
            la, lb = self.get(a), self.get(b)
            if la and lb and la["id"] != lb["id"]:
                self.conn.execute(
                    text(
                        "INSERT OR IGNORE INTO taxonomy_label_relations"
                        "(from_label_id,to_label_id,relation,confidence,source,created_at)"
                        " VALUES (:a,:b,:r,NULL,'seed',:t)"
                    ),
                    {"a": la["id"], "b": lb["id"], "r": rel, "t": now},
                )
        total = self.conn.execute(text("SELECT COUNT(*) FROM taxonomy_labels")).scalar()
        return {
            "domains_created": domains,
            "concepts_created": created,
            "concepts_total": total,
            "chains_updated": chains_updated,
        }

    def revise(
        self,
        key: str,
        *,
        actor: str,
        note: str,
        name: str | None = None,
        description: str | None = None,
        definition: dict[str, Any] | None = None,
        new_slug: str | None = None,
    ) -> J:
        """Create a new immutable version. The stable UID and canonical key never change."""
        lab = self.get(key)
        if lab is None:
            raise KeyError(key)
        now = iso(utcnow())
        version = int(lab["current_version"]) + 1
        new_name = name if name is not None else lab["name"]
        new_desc = description if description is not None else lab["description"]
        new_def = (
            json.dumps(definition, sort_keys=True)
            if definition is not None
            else lab["definition_json"]
        )
        change = "definition_changed"
        slug = lab["slug"]
        if new_slug and slugify(new_slug) != slug:
            self.add_synonym(int(lab["id"]), str(slug), "legacy:slug", now)
            slug = slugify(new_slug)
            change = "renamed"
        elif name is not None and name != lab["name"]:
            self.add_synonym(int(lab["id"]), str(lab["name"]), "legacy:name", now)
            change = "renamed"
        path = str(lab["path"]).rsplit("/", 1)[0] + "/" + str(slug)
        self.conn.execute(
            text(
                "UPDATE taxonomy_labels SET name=:n, description=:d, definition_json=:dj, slug=:s,"
                " path=:p, current_version=:v, updated_at=:t WHERE id=:i"
            ),
            {
                "n": new_name,
                "d": new_desc,
                "dj": new_def,
                "s": slug,
                "p": path,
                "v": version,
                "t": now,
                "i": lab["id"],
            },
        )
        self.conn.execute(
            text(
                "INSERT INTO taxonomy_label_versions(label_id,version,definition_json,name,description,"
                "parent_id,change_kind,changed_by,change_note,created_at)"
                " VALUES (:l,:v,:dj,:n,:d,:p,:c,:a,:no,:t)"
            ),
            {
                "l": lab["id"],
                "v": version,
                "dj": new_def,
                "n": new_name,
                "d": new_desc,
                "p": lab["parent_id"],
                "c": change,
                "a": actor,
                "no": note,
                "t": now,
            },
        )
        self.conn.execute(
            text(
                "INSERT INTO taxonomy_label_events(label_id,event,actor,note,from_state,to_state,at)"
                " VALUES (:l,'edited',:a,:n,:s,:s,:t)"
            ),
            {"l": lab["id"], "a": actor, "n": note, "s": lab["lifecycle"], "t": now},
        )
        return self.get(key) or {}

    def near_duplicates(self, threshold: float = 0.6, limit: int = 100) -> list[J]:
        """Token-set Jaccard over name + key tokens + description words. Queued for review,
        never auto-merged."""
        rows = (
            self.conn.execute(
                text(
                    "SELECT id, canonical_key, name, description FROM taxonomy_labels "
                    "WHERE lifecycle NOT IN ('merged','rejected') AND dataset_kind='production'"
                )
            )
            .mappings()
            .all()
        )
        toks = []
        for r in rows:
            key_tokens = tokens(r["canonical_key"].split(".", 1)[-1])
            desc = {t for t in tokens(r["description"] or "") if len(t) > 3}
            toks.append((r, tokens(r["name"] or "") | key_tokens | desc))
        out: list[J] = []
        for i in range(len(toks)):
            for j in range(i + 1, len(toks)):
                s = jaccard(toks[i][1], toks[j][1])
                if s >= threshold:
                    out.append(
                        {
                            "a": toks[i][0]["canonical_key"],
                            "b": toks[j][0]["canonical_key"],
                            "similarity": round(s, 3),
                            "status": "possible_duplicate",
                        }
                    )
        out.sort(key=lambda d: (-d["similarity"], d["a"], d["b"]))
        return out[:limit]

    def merge(self, source_key: str, target_key: str, *, reviewer: str, note: str) -> J:
        if not is_human(reviewer):
            raise ReviewError("only a human reviewer may merge concepts")
        if len(note.strip()) < 10:
            raise ReviewError("a merge needs a note of at least 10 characters")
        src, dst = self.get(source_key), self.get(target_key)
        if not src or not dst or src["id"] == dst["id"]:
            raise ReviewError("unknown or identical concepts")
        now = iso(utcnow())
        self.conn.execute(
            text(
                "UPDATE taxonomy_labels SET lifecycle='merged', merged_into_id=:d, updated_at=:t WHERE id=:i"
            ),
            {"d": dst["id"], "t": now, "i": src["id"]},
        )
        self.add_synonym(int(dst["id"]), str(src["canonical_key"]), "legacy:merged", now)
        if src["name"]:
            self.add_synonym(int(dst["id"]), str(src["name"]), "legacy:merged", now)
        self.conn.execute(
            text(
                "INSERT INTO taxonomy_label_events(label_id,event,actor,note,from_state,to_state,at)"
                " VALUES (:l,'merged',:a,:n,:s,'merged',:t)"
            ),
            {"l": src["id"], "a": reviewer, "n": note, "s": src["lifecycle"], "t": now},
        )
        self.conn.execute(
            text(
                "INSERT INTO classification_reviews(target_type,target_id,decision,reviewer,note,reviewed_at)"
                " VALUES ('label',:i,'merge',:r,:n,:t)"
            ),
            {"i": src["id"], "r": reviewer, "n": note, "t": now},
        )
        # assignments of the merged concept are superseded, never deleted
        self.conn.execute(
            text(
                "UPDATE classification_assignments SET status='superseded', superseded_at=:t, valid_to=:t "
                "WHERE label_id=:i AND status IN ('active','proposed')"
            ),
            {"t": now, "i": src["id"]},
        )
        return {"merged": src["canonical_key"], "into": dst["canonical_key"]}

    def counts(self) -> J:
        """Honest concept counts. Curated = production + curated + active + reviewed."""
        c = self.conn

        def one(q: str) -> int:
            return int(c.execute(text(q)).scalar() or 0)

        base = "FROM taxonomy_labels WHERE dataset_kind='production'"
        return {
            "curated_concepts": one(
                f"SELECT COUNT(*) {base} AND curation_status='curated' AND lifecycle='active'"
            ),
            "seed_existing_concepts": one(
                f"SELECT COUNT(*) {base} AND curation_status='seed_existing' AND lifecycle='active'"
            ),
            "imported_pending_review": one(
                f"SELECT COUNT(*) {base} AND curation_status='imported_pending_review'"
            ),
            "discovered_proposed": one(
                f"SELECT COUNT(*) {base} AND curation_status='discovered_proposed'"
            ),
            "rejected_or_merged_or_deprecated": one(
                f"SELECT COUNT(*) {base} AND (lifecycle IN ('rejected','merged','deprecated','retired')"
                " OR curation_status='rejected')"
            ),
            "concepts_total_production": one(f"SELECT COUNT(*) {base}"),
            "capacity_test_rows": one(
                "SELECT COUNT(*) FROM taxonomy_labels WHERE dataset_kind='capacity_test'"
            ),
            "parameterized_concepts": one(f"SELECT COUNT(*) {base} AND kind='parameterized'"),
            "note": (
                "Curated concepts count only human-reviewed concepts. Seeded concepts from BIP's "
                "existing taxonomies are reported separately. Qualified assignments (concept + "
                "token/pool referent) are not concepts and never count."
            ),
        }

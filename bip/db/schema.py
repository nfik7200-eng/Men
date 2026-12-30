"""Operational database schema (current version: 2).

Table objects describe the *current* schema and are used for queries. The DDL that creates them
lives in versioned migrations (``bip/db/engine.py``): v1 is frozen SQL, v2+ are explicit steps.

Conventions:
- Chain identifiers (tx hash or Solana signature, address, mint) are stored as canonical text,
  normalized by the contracts (EVM lower-case hex, Solana base58 unchanged).
- EVM ``block_number`` and Solana ``slot`` are separate nullable columns, and exactly one is set.
- Raw on-chain amounts are decimal **strings** (uint256 does not fit SQLite INTEGER).
- Provenance is stored as validated JSON of :class:`bip.contracts.provenance.Provenance`.
- Natural-key UNIQUE constraints make repeated inserts of the same record no-ops.
"""

from __future__ import annotations

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
)

from bip.db.types import UTCDateTime

SCHEMA_VERSION = 32

metadata = MetaData(
    naming_convention={
        "ix": "ix_%(table_name)s_%(column_0_N_name)s",
        "uq": "uq_%(table_name)s_%(column_0_N_name)s",
        "ck": "ck_%(table_name)s_%(constraint_name)s",
        "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
        "pk": "pk_%(table_name)s",
    }
)

app_metadata = Table(
    "app_metadata",
    metadata,
    Column("key", String(64), primary_key=True),
    Column("value", Text, nullable=False),
    Column("updated_at", UTCDateTime, nullable=False),
)

schema_migrations = Table(
    "schema_migrations",
    metadata,
    Column("version", Integer, primary_key=True),
    Column("applied_at", UTCDateTime, nullable=False),
    Column("description", String(200), nullable=False),
)

wallets = Table(
    "wallets",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("chain", String(32), nullable=False),
    Column("address", String(64), nullable=False),
    Column("first_observed_at", UTCDateTime, nullable=True),
    Column("last_observed_at", UTCDateTime, nullable=True),
    Column("first_provenance_json", Text, nullable=False),
    Column("created_at", UTCDateTime, nullable=False),
    UniqueConstraint("chain", "address"),
)

transactions = Table(
    "transactions",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("chain", String(32), nullable=False),
    Column("tx_id", String(100), nullable=False),
    Column("block_number", Integer, nullable=True),
    Column("slot", Integer, nullable=True),
    Column("block_time", UTCDateTime, nullable=True),
    Column("from_address", String(64), nullable=True),
    Column("to_address", String(64), nullable=True),
    Column("status", String(16), nullable=True),
    Column("provenance_json", Text, nullable=False),
    Column("stored_at", UTCDateTime, nullable=False),
    # --- v2 ---
    Column("network", String(32), nullable=True),
    Column("block_hash", String(100), nullable=True),
    Column("finality", String(16), nullable=True),
    Column("parse_status", String(16), nullable=False, server_default="complete"),
    Column("value_raw", String(80), nullable=True),
    Column("fee_raw", String(80), nullable=True),
    Column("gas_used", String(80), nullable=True),
    Column("instruction_count", Integer, nullable=True),
    Column("unknown_instruction_count", Integer, nullable=True),
    Column("program_ids_json", Text, nullable=True),
    Column("raw_ref", String(100), nullable=True),
    Column("run_id", Integer, nullable=True),
    # v3: EVM receipt.contractAddress for contract-creation transactions (NULL = none/unknown)
    Column("created_contract", String(64), nullable=True),
    UniqueConstraint("chain", "tx_id"),
    CheckConstraint("(block_number IS NULL) != (slot IS NULL)", name="one_position"),
    Index(None, "chain", "from_address"),
    Index(None, "chain", "to_address"),
)

transfers = Table(
    "transfers",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("chain", String(32), nullable=False),
    Column("tx_id", String(100), nullable=False),
    Column("event_key", String(32), nullable=False),
    Column("block_number", Integer, nullable=True),
    Column("slot", Integer, nullable=True),
    Column("standard", String(32), nullable=False),
    Column("token", String(64), nullable=True),
    Column("from_address", String(64), nullable=True),
    Column("to_address", String(64), nullable=True),
    Column("amount_raw", String(80), nullable=False),
    Column("decimals", Integer, nullable=True),
    Column("token_id", String(80), nullable=True),
    Column("classification", String(32), nullable=False),
    Column("provenance_json", Text, nullable=False),
    Column("stored_at", UTCDateTime, nullable=False),
    # --- v2 ---
    Column("observation_kind", String(40), nullable=False, server_default="unspecified"),
    Column("parse_status", String(16), nullable=False, server_default="complete"),
    Column("block_time", UTCDateTime, nullable=True),
    Column("raw_ref", String(100), nullable=True),
    UniqueConstraint("chain", "tx_id", "event_key"),
    CheckConstraint("(block_number IS NULL) != (slot IS NULL)", name="one_position"),
    Index(None, "chain", "from_address"),
    Index(None, "chain", "to_address"),
    Index(None, "chain", "token"),
)

watchlists = Table(
    "watchlists",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("name", String(100), nullable=False, unique=True),
    Column("description", Text, nullable=True),
    Column("created_at", UTCDateTime, nullable=False),
    Column("updated_at", UTCDateTime, nullable=False),
)

watchlist_entries = Table(
    "watchlist_entries",
    metadata,
    Column("id", Integer, primary_key=True),
    Column(
        "watchlist_id",
        Integer,
        ForeignKey("watchlists.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("chain", String(32), nullable=False),
    Column("address", String(64), nullable=False),
    Column("note", Text, nullable=True),
    Column("added_at", UTCDateTime, nullable=False),
    UniqueConstraint("watchlist_id", "chain", "address"),
    Index(None, "chain", "address"),
)

investigations = Table(
    "investigations",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("title", String(200), nullable=False),
    Column("description", Text, nullable=True),
    Column("status", String(16), nullable=False),
    Column("subject_chain", String(32), nullable=True),
    Column("subject_address", String(64), nullable=True),
    Column("created_at", UTCDateTime, nullable=False),
    Column("updated_at", UTCDateTime, nullable=False),
    CheckConstraint("status IN ('open', 'in_progress', 'closed')", name="status"),
    CheckConstraint("(subject_chain IS NULL) = (subject_address IS NULL)", name="subject_pair"),
    Index(None, "status"),
)

findings = Table(
    "findings",
    metadata,
    Column("id", Integer, primary_key=True),
    Column(
        "investigation_id",
        Integer,
        ForeignKey("investigations.id", ondelete="CASCADE"),
        nullable=True,
    ),
    Column("finding_id", String(128), nullable=False, unique=True),
    Column("finding_type", String(64), nullable=False),
    Column("status", String(32), nullable=False),
    Column("detected_at", UTCDateTime, nullable=False),
    Column("payload_json", Text, nullable=False),
    Column("created_at", UTCDateTime, nullable=False),
    Index(None, "detected_at"),
)

evidence_refs = Table(
    "evidence_refs",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("finding_pk", Integer, ForeignKey("findings.id", ondelete="CASCADE"), nullable=False),
    Column("evidence_id", String(128), nullable=False),
    Column("kind", String(32), nullable=False),
    Column("locator", Text, nullable=False),
    Column("verified", Boolean, nullable=False),
    Column("provenance_json", Text, nullable=True),
    UniqueConstraint("finding_pk", "evidence_id"),
)

provider_checks = Table(
    "provider_checks",
    metadata,
    Column("provider_id", String(64), primary_key=True),
    Column("last_check_at", UTCDateTime, nullable=True),
    Column("last_success_at", UTCDateTime, nullable=True),
    Column("last_outcome", String(32), nullable=True),
    # --- v2 ---
    Column("last_failure_at", UTCDateTime, nullable=True),
    Column("consecutive_failures", Integer, nullable=False, server_default="0"),
    Column("last_latency_ms", Integer, nullable=True),
)
"""Results of real provider checks. Empty until the capability prober (Stage 4) exists."""

activity_log = Table(
    "activity_log",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("event_type", String(64), nullable=False),
    Column("summary", String(300), nullable=False),
    Column("created_at", UTCDateTime, nullable=False),
    Index(None, "created_at"),
)
"""Append-only record of user actions (watchlist and investigation changes)."""


# ============================================================================ v2 tables
# Created by migration v2. Changing them later requires a new migration.

provider_health_checks = Table(
    "provider_health_checks",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("provider_id", String(64), nullable=False),
    Column("checked_at", UTCDateTime, nullable=False),
    Column("ok", Boolean, nullable=False),
    Column("latency_ms", Integer, nullable=True),
    Column("outcome", String(40), nullable=False),
    Column("detail", String(300), nullable=True),
    Column("observed_network", String(100), nullable=True),
    Column("head_block", Integer, nullable=True),
    Column("head_slot", Integer, nullable=True),
    Index(None, "provider_id", "checked_at"),
)
"""Explicit, bounded health checks (API-triggered or live smoke test)."""

provider_overrides = Table(
    "provider_overrides",
    metadata,
    Column("provider_id", String(64), primary_key=True),
    Column("enabled", Boolean, nullable=False),
    Column("reason", String(200), nullable=True),
    Column("updated_at", UTCDateTime, nullable=False),
)
"""Operator enable/disable decisions that override the registry default."""

network_observations = Table(
    "network_observations",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("chain", String(32), nullable=False),
    Column("network", String(32), nullable=False),
    Column("provider_id", String(64), nullable=False),
    Column("observed_at", UTCDateTime, nullable=False),
    Column("identity", String(100), nullable=False),
    Column("head_block", Integer, nullable=True),
    Column("head_slot", Integer, nullable=True),
    Column("head_hash", String(100), nullable=True),
    Column("head_time", UTCDateTime, nullable=True),
    Column("finalized_block", Integer, nullable=True),
    Column("commitment", String(16), nullable=True),
    CheckConstraint("(head_block IS NULL) != (head_slot IS NULL)", name="one_head"),
    Index(None, "chain", "observed_at"),
)
"""Verified network identity and head position as reported by one provider at one time."""

blocks = Table(
    "blocks",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("chain", String(32), nullable=False),
    Column("block_number", Integer, nullable=True),
    Column("slot", Integer, nullable=True),
    Column("block_hash", String(100), nullable=False),
    Column("parent_hash", String(100), nullable=True),
    Column("block_time", UTCDateTime, nullable=True),
    Column("tx_count", Integer, nullable=True),
    Column("finality", String(16), nullable=False),
    Column("provenance_json", Text, nullable=False),
    Column("stored_at", UTCDateTime, nullable=False),
    UniqueConstraint("chain", "block_hash"),
    CheckConstraint("(block_number IS NULL) != (slot IS NULL)", name="one_position"),
    Index(None, "chain", "block_number"),
    Index(None, "chain", "slot"),
)

balance_changes = Table(
    "balance_changes",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("chain", String(32), nullable=False),
    Column("tx_id", String(100), nullable=False),
    Column("slot", Integer, nullable=True),
    Column("block_number", Integer, nullable=True),
    Column("block_time", UTCDateTime, nullable=True),
    Column("account", String(64), nullable=False),
    Column("owner", String(64), nullable=True),
    Column("mint", String(64), nullable=True),
    Column("observation_kind", String(40), nullable=False),
    Column("pre_raw", String(80), nullable=True),
    Column("post_raw", String(80), nullable=True),
    Column("delta_raw", String(81), nullable=True),
    Column("decimals", Integer, nullable=True),
    Column("parse_status", String(16), nullable=False),
    Column("provenance_json", Text, nullable=False),
    Column("stored_at", UTCDateTime, nullable=False),
    UniqueConstraint("chain", "tx_id", "account", "mint", "observation_kind"),
    Index(None, "chain", "account"),
    Index(None, "chain", "owner"),
)
"""Observed balance changes (Solana pre/post balances). Not transfers: no sender/recipient
pairing is implied."""

raw_payloads = Table(
    "raw_payloads",
    metadata,
    Column("sha256", String(64), primary_key=True),
    Column("chain", String(32), nullable=False),
    Column("provider_id", String(64), nullable=False),
    Column("method", String(64), nullable=False),
    Column("fetched_at", UTCDateTime, nullable=False),
    Column("size_bytes", Integer, nullable=False),
    Column("body_zlib", LargeBinary, nullable=False),
)
"""Compressed raw JSON-RPC results that normalized records reference (provenance raw_ref)."""

ingestion_runs = Table(
    "ingestion_runs",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("chain", String(32), nullable=False),
    Column("address", String(64), nullable=False),
    Column("status", String(16), nullable=False),
    Column("requested_limit", Integer, nullable=False),
    Column("started_at", UTCDateTime, nullable=False),
    Column("finished_at", UTCDateTime, nullable=True),
    Column("providers_json", Text, nullable=False, server_default="[]"),
    Column("rpc_calls", Integer, nullable=False, server_default="0"),
    Column("transactions_seen", Integer, nullable=False, server_default="0"),
    Column("transactions_stored", Integer, nullable=False, server_default="0"),
    Column("transfers_stored", Integer, nullable=False, server_default="0"),
    Column("balance_changes_stored", Integer, nullable=False, server_default="0"),
    Column("error_count", Integer, nullable=False, server_default="0"),
    Column("coverage_json", Text, nullable=True),
    Column("message", String(500), nullable=True),
    CheckConstraint("status IN ('running', 'succeeded', 'partial', 'failed')", name="status"),
    Index(None, "chain", "address"),
    Index(None, "started_at"),
)

ingestion_errors = Table(
    "ingestion_errors",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("run_id", Integer, ForeignKey("ingestion_runs.id", ondelete="CASCADE"), nullable=False),
    Column("occurred_at", UTCDateTime, nullable=False),
    Column("stage", String(40), nullable=False),
    Column("item_ref", String(120), nullable=True),
    Column("error_code", String(40), nullable=False),
    Column("detail", String(500), nullable=False),
)

wallet_cursors = Table(
    "wallet_cursors",
    metadata,
    Column("chain", String(32), primary_key=True),
    Column("address", String(64), primary_key=True),
    Column("newest_tx_id", String(100), nullable=True),
    Column("newest_position", Integer, nullable=True),
    Column("oldest_tx_id", String(100), nullable=True),
    Column("oldest_position", Integer, nullable=True),
    Column("scanned_from_block", Integer, nullable=True),
    Column("scanned_to_block", Integer, nullable=True),
    Column("last_run_id", Integer, nullable=True),
    Column("updated_at", UTCDateTime, nullable=False),
)
"""Per-wallet progress so repeated or interrupted runs resume instead of restarting."""

wallet_activity = Table(
    "wallet_activity",
    metadata,
    Column("chain", String(32), primary_key=True),
    Column("address", String(64), primary_key=True),
    Column("tx_id", String(100), primary_key=True),
    Column("discovered_by", String(40), nullable=False),
    Column("first_run_id", Integer, nullable=True),
    Column("first_seen_at", UTCDateTime, nullable=False),
    Index(None, "chain", "tx_id"),
)
"""Which transactions were discovered for which wallet, and how (signature list, Transfer log).
Links a wallet to transactions even when no transfer or balance change for it was decoded."""

V2_TABLES = (
    provider_health_checks,
    provider_overrides,
    network_observations,
    blocks,
    balance_changes,
    raw_payloads,
    ingestion_runs,
    ingestion_errors,
    wallet_cursors,
    wallet_activity,
)


# ============================================================================ v3 tables
# Stage 3: verification and intelligence. Source observations are never modified by these.

provider_observations = Table(
    "provider_observations",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("chain", String(32), nullable=False),
    Column("tx_id", String(100), nullable=False),
    Column("provider_id", String(64), nullable=False),
    Column("infrastructure", String(40), nullable=True),
    Column("fetched_at", UTCDateTime, nullable=False),
    Column("found", Boolean, nullable=False),
    Column("fields_json", Text, nullable=True),
    Column("raw_ref", String(100), nullable=True),
    Column("verification_id", Integer, nullable=True),
    Index(None, "chain", "tx_id"),
)
"""What one provider reported for one transaction during a corroboration check."""

evidence_verifications = Table(
    "evidence_verifications",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("chain", String(32), nullable=False),
    Column("tx_id", String(100), nullable=False),
    Column("checked_at", UTCDateTime, nullable=False),
    Column("outcome", String(16), nullable=False),
    Column("independent_providers", Integer, nullable=False),
    Column("providers_json", Text, nullable=False),
    Column("differences_json", Text, nullable=False),
    Column("note", String(300), nullable=True),
    CheckConstraint(
        "outcome IN ('unverified', 'cross_verified', 'conflict', 'invalidated')", name="outcome"
    ),
    Index(None, "chain", "tx_id", "checked_at"),
)
"""Outcome of comparing stored evidence with independent providers. The latest row per
(chain, tx_id) is the evidence's effective verification status."""

analysis_runs = Table(
    "analysis_runs",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("chain", String(32), nullable=False),
    Column("address", String(64), nullable=False),
    Column("analyzer_version", String(32), nullable=False),
    Column("input_hash", String(64), nullable=False),
    Column("params_json", Text, nullable=False),
    Column("started_at", UTCDateTime, nullable=False),
    Column("finished_at", UTCDateTime, nullable=True),
    Column("status", String(16), nullable=False),
    Column("result_json", Text, nullable=True),
    Index(None, "chain", "address", "started_at"),
    Index(None, "chain", "address", "input_hash", "analyzer_version"),
)
"""Reproducible analysis snapshots: same inputs + same analyzer version => same result."""

anomaly_observations = Table(
    "anomaly_observations",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("run_id", Integer, ForeignKey("analysis_runs.id", ondelete="CASCADE"), nullable=False),
    Column("chain", String(32), nullable=False),
    Column("address", String(64), nullable=False),
    Column("detector_id", String(64), nullable=False),
    Column("detector_version", String(16), nullable=False),
    Column("status", String(24), nullable=False),
    Column("severity", String(16), nullable=True),
    Column("confidence", String(8), nullable=True),
    Column("window_start", UTCDateTime, nullable=True),
    Column("window_end", UTCDateTime, nullable=True),
    Column("payload_json", Text, nullable=False),
    Column("finding_id", String(128), nullable=True),
    Column("created_at", UTCDateTime, nullable=False),
    Index(None, "chain", "address"),
    Index(None, "status"),
)

opportunity_candidates = Table(
    "opportunity_candidates",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("candidate_key", String(64), nullable=False, unique=True),
    Column("kind", String(48), nullable=False),
    Column("chain", String(32), nullable=False),
    Column("subject", String(100), nullable=False),
    Column("first_detected_at", UTCDateTime, nullable=False),
    Column("last_detected_at", UTCDateTime, nullable=False),
    Column("window_start", UTCDateTime, nullable=True),
    Column("window_end", UTCDateTime, nullable=True),
    Column("score", String(16), nullable=False),
    Column("verification", String(24), nullable=False),
    Column("payload_json", Text, nullable=False),
    Index(None, "chain", "subject"),
)

V3_TABLES = (
    provider_observations,
    evidence_verifications,
    analysis_runs,
    anomaly_observations,
    opportunity_candidates,
)


# ============================================================================ v4 tables
# Stage 4: provider capability probing and reliability intelligence. These are diagnostics about
# providers; they never modify chain observations or evidence verification records.

CAPABILITY_STATUSES = ("supported", "unsupported", "inconclusive", "not_tested")
CONNECTIVITY_STATES = (
    "reachable",
    "network_blocked",
    "authentication_required",
    "unauthorized",
    "rate_limited",
    "timeout",
    "tls_error",
    "provider_error",
    "invalid_response",
    "wrong_network",
    "not_tested",
)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


provider_probe_runs = Table(
    "provider_probe_runs",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("run_key", String(36), nullable=False, unique=True),
    Column("started_at", UTCDateTime, nullable=False),
    Column("finished_at", UTCDateTime, nullable=True),
    Column("mode", String(16), nullable=False),
    Column("data_origin", String(32), nullable=False),
    Column("providers_json", Text, nullable=False),
    Column("capabilities_json", Text, nullable=False),
    Column("budget_json", Text, nullable=False),
    Column("requests_used", Integer, nullable=False, server_default="0"),
    Column("requests_skipped", Integer, nullable=False, server_default="0"),
    Column("duration_ms", Integer, nullable=True),
    Column("status", String(16), nullable=False),
    Column("summary_json", Text, nullable=True),
    Column("failure_summary", String(500), nullable=True),
    CheckConstraint(_in("status", ("running", "completed", "partial", "failed")), name="status"),
    Index(None, "started_at"),
)
"""One bounded, manually started probe run."""

provider_capability_observations = Table(
    "provider_capability_observations",
    metadata,
    Column("id", Integer, primary_key=True),
    Column(
        "run_id",
        Integer,
        ForeignKey("provider_probe_runs.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("provider_id", String(64), nullable=False),
    Column("chain", String(32), nullable=False),
    Column("network", String(32), nullable=True),
    Column("infrastructure", String(40), nullable=True),
    Column("capability", String(48), nullable=False),
    Column("method", String(64), nullable=True),
    Column("status", String(16), nullable=False),
    Column("connectivity", String(32), nullable=False),
    Column("failure_kind", String(40), nullable=True),
    Column("environment_restricted", Boolean, nullable=False, server_default="0"),
    Column("explanation", String(500), nullable=False),
    Column("http_status", Integer, nullable=True),
    Column("rpc_error_code", Integer, nullable=True),
    Column("latency_ms", Integer, nullable=True),
    Column("response_bytes", Integer, nullable=True),
    Column("validation", String(16), nullable=False),
    Column("reference_json", Text, nullable=True),
    Column("observed_at", UTCDateTime, nullable=False),
    CheckConstraint(_in("status", CAPABILITY_STATUSES), name="status"),
    CheckConstraint(_in("connectivity", CONNECTIVITY_STATES), name="connectivity"),
    CheckConstraint(_in("validation", ("passed", "failed", "not_applicable")), name="validation"),
    UniqueConstraint("run_id", "provider_id", "capability"),
    Index(None, "provider_id", "capability", "observed_at"),
)
"""What one probe request (or a deliberate skip) established about one capability."""

provider_reliability_observations = Table(
    "provider_reliability_observations",
    metadata,
    Column("id", Integer, primary_key=True),
    Column(
        "run_id",
        Integer,
        ForeignKey("provider_probe_runs.id", ondelete="CASCADE"),
        nullable=True,
    ),
    Column("provider_id", String(64), nullable=False),
    Column("computed_at", UTCDateTime, nullable=False),
    Column("method_version", String(16), nullable=False),
    Column("window_start", UTCDateTime, nullable=True),
    Column("window_end", UTCDateTime, nullable=True),
    Column("state", String(24), nullable=False),
    Column("sample_size", Integer, nullable=False),
    Column("payload_json", Text, nullable=False),
    Index(None, "provider_id", "computed_at"),
)
"""Reliability snapshot computed from capability observations (method, window, sample size)."""

provider_consistency_checks = Table(
    "provider_consistency_checks",
    metadata,
    Column("id", Integer, primary_key=True),
    Column(
        "run_id",
        Integer,
        ForeignKey("provider_probe_runs.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("chain", String(32), nullable=False),
    Column("comparison", String(48), nullable=False),
    Column("provider_a", String(64), nullable=False),
    Column("provider_b", String(64), nullable=False),
    Column("infrastructure_a", String(40), nullable=True),
    Column("infrastructure_b", String(40), nullable=True),
    Column("independent", Boolean, nullable=False),
    Column("reference", String(100), nullable=True),
    Column("value_a", String(200), nullable=True),
    Column("value_b", String(200), nullable=True),
    Column("outcome", String(16), nullable=False),
    Column("note", String(300), nullable=False),
    Column("checked_at", UTCDateTime, nullable=False),
    CheckConstraint(_in("outcome", ("consistent", "conflict", "inconclusive")), name="outcome"),
    Index(None, "chain", "checked_at"),
)
"""Like-for-like comparison of two providers within one probe run (provider diagnostics only)."""

V4_TABLES = (
    provider_probe_runs,
    provider_capability_observations,
    provider_reliability_observations,
    provider_consistency_checks,
)


# ============================================================================ v5 tables
# Stage 5: ML wallet classification and AI research. Derived data only: these tables never
# modify chain observations, evidence verifications or provider observations.

LABEL_STATUSES = (
    "verified",  # strongly attributed by an independently verifiable public source
    "corroborated",  # independently corroborated by two or more sources
    "analyst_reviewed",  # accepted by a human reviewer
    "inferred",  # derived by a deterministic rule from stored evidence
    "weak",  # weak or noisy label (heuristic, third-party list of unknown quality)
    "unknown",
)

wallet_features = Table(
    "wallet_features",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("chain", String(32), nullable=False),
    Column("address", String(64), nullable=False),
    Column("feature_version", String(16), nullable=False),
    Column("as_of", UTCDateTime, nullable=False),
    Column("digest", String(64), nullable=False),
    Column("data_kind", String(24), nullable=False),
    Column("payload_json", Text, nullable=False),
    Column("created_at", UTCDateTime, nullable=False),
    UniqueConstraint("chain", "address", "feature_version", "digest"),
    Index(None, "chain", "address", "as_of"),
)
"""A feature vector snapshot (values, availability, window, coverage)."""

wallet_labels = Table(
    "wallet_labels",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("chain", String(32), nullable=False),
    Column("address", String(64), nullable=False),
    Column("dimension", String(24), nullable=False),
    Column("label", String(48), nullable=False),
    # value: True = the wallet has the label; False = it is a confirmed negative example
    Column("value", Boolean, nullable=False),
    Column("status", String(24), nullable=False),
    Column("source", String(120), nullable=False),
    Column("source_ref", String(500), nullable=True),
    # observed_at: when the label applies (training features use it as as_of: no leakage)
    Column("observed_at", UTCDateTime, nullable=False),
    Column("data_kind", String(24), nullable=False),
    Column("created_at", UTCDateTime, nullable=False),
    Column("note", String(500), nullable=True),
    CheckConstraint(_in("status", LABEL_STATUSES), name="status"),
    CheckConstraint(_in("dimension", ("account_type", "behavioural_role")), name="dimension"),
    CheckConstraint(_in("data_kind", ("real", "synthetic")), name="data_kind"),
    UniqueConstraint("chain", "address", "label", "source", "observed_at"),
    Index(None, "chain", "label"),
)
"""Training/evaluation labels with provenance. Model predictions are never written here."""

wallet_label_reviews = Table(
    "wallet_label_reviews",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("label_id", Integer, ForeignKey("wallet_labels.id", ondelete="CASCADE"), nullable=False),
    Column("decision", String(16), nullable=False),
    Column("reviewer", String(80), nullable=False),
    Column("note", String(500), nullable=True),
    Column("reviewed_at", UTCDateTime, nullable=False),
    CheckConstraint(_in("decision", ("accepted", "rejected", "needs_evidence")), name="decision"),
)
"""Append-only reviewer decisions; the original label row is never edited."""

ml_models = Table(
    "ml_models",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("name", String(64), nullable=False),
    Column("version", String(32), nullable=False),
    Column("kind", String(24), nullable=False),
    Column("chain", String(32), nullable=False),
    Column("status", String(24), nullable=False),
    Column("feature_version", String(16), nullable=False),
    Column("taxonomy_version", String(16), nullable=False),
    Column("dataset_version", String(64), nullable=True),
    Column("data_kind", String(24), nullable=False),
    Column("artifact_path", String(300), nullable=True),
    Column("artifact_sha256", String(64), nullable=True),
    Column("params_json", Text, nullable=False),
    Column("labels_json", Text, nullable=False),
    Column("thresholds_json", Text, nullable=False),
    Column("training_run_id", Integer, nullable=True),
    Column("created_at", UTCDateTime, nullable=False),
    Column("note", String(500), nullable=True),
    UniqueConstraint("name", "version"),
    CheckConstraint(
        _in(
            "status",
            ("trained", "experimental_synthetic", "rule_based", "insufficient_data", "retired"),
        ),
        name="status",
    ),
)
"""Model registry: every version, with artifact integrity hash and provenance."""

ml_training_runs = Table(
    "ml_training_runs",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("model_name", String(64), nullable=False),
    Column("chain", String(32), nullable=False),
    Column("started_at", UTCDateTime, nullable=False),
    Column("finished_at", UTCDateTime, nullable=True),
    Column("status", String(24), nullable=False),
    Column("data_kind", String(24), nullable=False),
    Column("dataset_version", String(64), nullable=True),
    Column("dataset_json", Text, nullable=True),
    Column("params_json", Text, nullable=False),
    Column("message", String(500), nullable=True),
    CheckConstraint(
        _in("status", ("running", "succeeded", "insufficient_data", "failed")), name="status"
    ),
)

ml_evaluation_results = Table(
    "ml_evaluation_results",
    metadata,
    Column("id", Integer, primary_key=True),
    Column(
        "training_run_id",
        Integer,
        ForeignKey("ml_training_runs.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("model_name", String(64), nullable=False),
    Column("model_version", String(32), nullable=True),
    Column("split", String(24), nullable=False),
    Column("label", String(48), nullable=False),
    Column("data_kind", String(24), nullable=False),
    Column("payload_json", Text, nullable=False),
    Index(None, "model_name", "model_version"),
)
"""Per-label metrics for one split (precision, recall, F1, confusion, calibration)."""

wallet_classifications = Table(
    "wallet_classifications",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("classification_key", String(36), nullable=False, unique=True),
    Column("chain", String(32), nullable=False),
    Column("address", String(64), nullable=False),
    Column("classified_at", UTCDateTime, nullable=False),
    Column("as_of", UTCDateTime, nullable=False),
    Column("feature_version", String(16), nullable=False),
    Column("feature_digest", String(64), nullable=False),
    Column("models_json", Text, nullable=False),
    Column("status", String(24), nullable=False),
    Column("data_origin", String(32), nullable=False),
    Column("payload_json", Text, nullable=False),
    Index(None, "chain", "address", "classified_at"),
)
"""Every classification result (append-only history)."""

RESEARCH_STATES = (
    "queued",
    "planning",
    "collecting_evidence",
    "classifying",
    "analysing",
    "synthesizing",
    "completed",
    "completed_with_limitations",
    "failed",
    "cancelled",
)

research_runs = Table(
    "research_runs",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("run_key", String(36), nullable=False, unique=True),
    Column("parent_run_key", String(36), nullable=True),
    Column("chain", String(32), nullable=False),
    Column("address", String(64), nullable=False),
    Column("question", String(1000), nullable=False),
    Column("request_json", Text, nullable=False),
    Column("state", String(32), nullable=False),
    Column("progress_json", Text, nullable=True),
    Column("budget_json", Text, nullable=False),
    Column("usage_json", Text, nullable=True),
    Column("data_origin", String(32), nullable=False),
    Column("cancel_requested", Boolean, nullable=False, server_default="0"),
    Column("created_at", UTCDateTime, nullable=False),
    Column("started_at", UTCDateTime, nullable=True),
    Column("finished_at", UTCDateTime, nullable=True),
    Column("error", String(500), nullable=True),
    Column("limitations_json", Text, nullable=True),
    CheckConstraint(_in("state", RESEARCH_STATES), name="state"),
    Index(None, "created_at"),
)

research_plans = Table(
    "research_plans",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("run_id", Integer, ForeignKey("research_runs.id", ondelete="CASCADE"), nullable=False),
    Column("plan_json", Text, nullable=False),
    Column("created_at", UTCDateTime, nullable=False),
)

research_tool_calls = Table(
    "research_tool_calls",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("run_id", Integer, ForeignKey("research_runs.id", ondelete="CASCADE"), nullable=False),
    Column("seq", Integer, nullable=False),
    Column("specialist", String(48), nullable=False),
    Column("tool", String(64), nullable=False),
    Column("args_json", Text, nullable=False),
    Column("status", String(16), nullable=False),
    Column("output_json", Text, nullable=True),
    Column("output_bytes", Integer, nullable=True),
    Column("truncated", Boolean, nullable=False, server_default="0"),
    Column("duration_ms", Integer, nullable=True),
    Column("error", String(300), nullable=True),
    Column("created_at", UTCDateTime, nullable=False),
    UniqueConstraint("run_id", "seq"),
)

research_claims = Table(
    "research_claims",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("run_id", Integer, ForeignKey("research_runs.id", ondelete="CASCADE"), nullable=False),
    Column("claim_key", String(24), nullable=False),
    Column("specialist", String(48), nullable=False),
    Column("kind", String(32), nullable=False),
    Column("status", String(24), nullable=False),
    Column("statement", String(1000), nullable=False),
    Column("confidence", String(8), nullable=True),
    Column("evidence_json", Text, nullable=False),
    Column("contradicts_json", Text, nullable=False),
    CheckConstraint(
        _in(
            "status",
            (
                "verified",
                "corroborated",
                "unverified",
                "inferred",
                "conflicted",
                "invalidated",
                "insufficient_evidence",
            ),
        ),
        name="status",
    ),
    UniqueConstraint("run_id", "claim_key"),
)

research_reports = Table(
    "research_reports",
    metadata,
    Column("id", Integer, primary_key=True),
    Column(
        "run_id",
        Integer,
        ForeignKey("research_runs.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    ),
    Column("report_json", Text, nullable=False),
    Column("markdown", Text, nullable=False),
    Column("bytes", Integer, nullable=False),
    Column("created_at", UTCDateTime, nullable=False),
)

research_model_usage = Table(
    "research_model_usage",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("run_id", Integer, ForeignKey("research_runs.id", ondelete="CASCADE"), nullable=False),
    Column("provider", String(32), nullable=False),
    Column("model", String(100), nullable=True),
    Column("purpose", String(48), nullable=False),
    Column("status", String(24), nullable=False),
    Column("prompt_bytes", Integer, nullable=False),
    Column("output_bytes", Integer, nullable=True),
    Column("duration_ms", Integer, nullable=True),
    Column("error", String(300), nullable=True),
    Column("created_at", UTCDateTime, nullable=False),
)
"""LLM call metadata only (sizes, timing, outcome); prompts and outputs are not logged here."""

V5_TABLES = (
    wallet_features,
    wallet_labels,
    wallet_label_reviews,
    ml_models,
    ml_training_runs,
    ml_evaluation_results,
    wallet_classifications,
    research_runs,
    research_plans,
    research_tool_calls,
    research_claims,
    research_reports,
    research_model_usage,
)

# ------------------------------------------------- v6: cases <-> research (ADR-030)

investigation_research_runs = Table(
    "investigation_research_runs",
    metadata,
    Column("id", Integer, primary_key=True),
    Column(
        "investigation_id",
        Integer,
        ForeignKey("investigations.id", ondelete="CASCADE"),
        nullable=False,
    ),
    # research runs are never deleted; deleting a case removes only its links
    Column("research_run_id", Integer, ForeignKey("research_runs.id"), nullable=False),
    Column("note", String(500), nullable=True),
    Column("attached_at", UTCDateTime, nullable=False),
    UniqueConstraint("investigation_id", "research_run_id"),
)

V6_TABLES = (investigation_research_runs,)

# ------------------------------------------------- v7: signals, discovery runs, alerts

signals = Table(
    "signals",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("signal_key", String(160), nullable=False, unique=True),
    Column("detector_id", String(64), nullable=False),
    Column("detector_version", String(16), nullable=False),
    Column("family", String(40), nullable=False),
    Column("chain", String(32), nullable=False),
    Column("subject_kind", String(24), nullable=False),
    Column("subject_ref", String(100), nullable=False),
    Column("title", String(200), nullable=False),
    Column("severity", String(12), nullable=False),
    Column("confidence", Float(asdecimal=False), nullable=False),
    Column("score", Float(asdecimal=False), nullable=False),
    Column("status", String(16), nullable=False),
    Column("explanation_json", Text, nullable=False),
    Column("evidence_json", Text, nullable=False),
    Column("coverage_json", Text, nullable=False),
    Column("observed_at", UTCDateTime, nullable=False),
    Column("first_seen_at", UTCDateTime, nullable=False),
    Column("last_seen_at", UTCDateTime, nullable=False),
    Column("occurrences", Integer, nullable=False),
    Column("expires_at", UTCDateTime, nullable=True),
    Column("status_note", String(300), nullable=True),
    Column("promoted_to", String(60), nullable=True),
    Column("run_id", Integer, nullable=True),
    CheckConstraint(
        "status IN ('open', 'dismissed', 'promoted', 'invalidated', 'expired')",
        name="signal_status",
    ),
    CheckConstraint("severity IN ('low', 'medium', 'high')", name="signal_severity"),
    Index(None, "status", "score"),
    Index(None, "chain", "subject_ref"),
    Index(None, "detector_id", "chain", "subject_ref", "first_seen_at"),
)
"""One deduplicated, scored, explainable candidate. ``signal_key`` is the deduplication key."""

signal_evidence = Table(
    "signal_evidence",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("signal_id", Integer, ForeignKey("signals.id", ondelete="CASCADE"), nullable=False),
    Column("chain", String(32), nullable=False),
    Column("tx_id", String(100), nullable=False),
    UniqueConstraint("signal_id", "chain", "tx_id"),
    Index(None, "chain", "tx_id"),
)
"""Stored transactions a signal rests on, so a reorganisation can invalidate it."""

discovery_runs = Table(
    "discovery_runs",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("started_at", UTCDateTime, nullable=False),
    Column("finished_at", UTCDateTime, nullable=True),
    Column("chain", String(32), nullable=True),
    Column("status", String(16), nullable=False),
    Column("summary_json", Text, nullable=True),
)
"""Freshness and coverage record of each detector pass."""

alert_rules = Table(
    "alert_rules",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("name", String(120), nullable=False, unique=True),
    Column("enabled", Boolean, nullable=False),
    Column("min_severity", String(12), nullable=False),
    Column("min_score", Float(asdecimal=False), nullable=False),
    Column("families_json", Text, nullable=False),
    Column("chains_json", Text, nullable=False),
    Column("created_at", UTCDateTime, nullable=False),
    CheckConstraint("min_severity IN ('low', 'medium', 'high')", name="rule_severity"),
)

alerts = Table(
    "alerts",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("rule_id", Integer, ForeignKey("alert_rules.id", ondelete="CASCADE"), nullable=False),
    Column("signal_id", Integer, ForeignKey("signals.id", ondelete="CASCADE"), nullable=False),
    Column("severity", String(12), nullable=False),
    Column("title", String(200), nullable=False),
    Column("created_at", UTCDateTime, nullable=False),
    Column("read_at", UTCDateTime, nullable=True),
    Column("delivery", String(24), nullable=False),
    UniqueConstraint("rule_id", "signal_id"),
    Index(None, "read_at", "created_at"),
)
"""In-app alerts. One per (rule, signal), so a signal never alerts twice for the same rule."""

V7_TABLES = (signals, signal_evidence, discovery_runs, alert_rules, alerts)

# ------------------------------------------------- v8: users, sessions, audit log

users = Table(
    "users",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("username", String(64), nullable=False, unique=True),
    Column("password_hash", String(255), nullable=False),
    Column("role", String(12), nullable=False),
    Column("enabled", Boolean, nullable=False),
    Column("created_at", UTCDateTime, nullable=False),
    Column("last_login_at", UTCDateTime, nullable=True),
    Column("failed_logins", Integer, nullable=False),
    Column("locked_until", UTCDateTime, nullable=True),
    CheckConstraint("role IN ('viewer', 'analyst', 'admin')", name="user_role"),
)

sessions = Table(
    "sessions",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("token_hash", String(64), nullable=False, unique=True),
    Column("user_id", Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    Column("csrf_token", String(64), nullable=False),
    Column("created_at", UTCDateTime, nullable=False),
    Column("last_seen_at", UTCDateTime, nullable=False),
    Column("expires_at", UTCDateTime, nullable=False),
    Column("ip", String(64), nullable=True),
    Index(None, "user_id"),
)
"""Server-side sessions. Only a SHA-256 of the bearer token is stored, never the token."""

audit_log = Table(
    "audit_log",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("at", UTCDateTime, nullable=False),
    Column("actor", String(64), nullable=True),
    Column("action", String(80), nullable=False),
    Column("target", String(200), nullable=True),
    Column("outcome", String(16), nullable=False),
    Column("ip", String(64), nullable=True),
    Column("detail", String(300), nullable=True),
    Index(None, "at"),
    Index(None, "actor", "at"),
)
"""Security-relevant events and every mutating API call. Never holds request bodies or secrets."""

V8_TABLES = (users, sessions, audit_log)

# ------------------------------------------------- v9: background job history

job_runs = Table(
    "job_runs",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("job", String(40), nullable=False),
    Column("started_at", UTCDateTime, nullable=False),
    Column("finished_at", UTCDateTime, nullable=True),
    Column("status", String(12), nullable=False),
    Column("detail", String(300), nullable=True),
    CheckConstraint("status IN ('running', 'ok', 'error', 'skipped')", name="job_status"),
    Index(None, "job", "started_at"),
)
"""One row per scheduler job execution, so health survives a restart."""

V9_TABLES = (job_runs,)

# ------------------------------------------------- v10: relationships, investigation notes

entity_relationships = Table(
    "entity_relationships",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("chain", String(32), nullable=False),
    Column("kind", String(32), nullable=False),
    Column("source_kind", String(16), nullable=False),
    Column("source_ref", String(100), nullable=False),
    Column("target_kind", String(16), nullable=False),
    Column("target_ref", String(100), nullable=False),
    Column("basis", String(12), nullable=False),
    Column("confidence", Float(asdecimal=False), nullable=False),
    Column("weight", Integer, nullable=False),
    Column("status", String(12), nullable=False),
    Column("note", String(300), nullable=True),
    Column("first_seen_at", UTCDateTime, nullable=False),
    Column("last_seen_at", UTCDateTime, nullable=False),
    UniqueConstraint("chain", "kind", "source_ref", "target_ref"),
    CheckConstraint(
        "kind IN ('funded_by', 'deployed_by', 'transferred_to', 'interacted_with')",
        name="relationship_kind",
    ),
    CheckConstraint("basis IN ('observed', 'hypothesis')", name="relationship_basis"),
    CheckConstraint("status IN ('active', 'invalidated')", name="relationship_status"),
    Index(None, "chain", "source_ref"),
    Index(None, "chain", "target_ref"),
)
"""A typed relationship with its basis. ``basis`` is never 'verified': automatic builders only
observe, and a verified attribution has to come from a reviewed source, not from this table."""

relationship_evidence = Table(
    "relationship_evidence",
    metadata,
    Column("id", Integer, primary_key=True),
    Column(
        "relationship_id",
        Integer,
        ForeignKey("entity_relationships.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("chain", String(32), nullable=False),
    Column("tx_id", String(100), nullable=False),
    UniqueConstraint("relationship_id", "chain", "tx_id"),
    Index(None, "chain", "tx_id"),
)

investigation_notes = Table(
    "investigation_notes",
    metadata,
    Column("id", Integer, primary_key=True),
    Column(
        "investigation_id",
        Integer,
        ForeignKey("investigations.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("kind", String(12), nullable=False),
    Column("body", Text, nullable=False),
    Column("author", String(64), nullable=False),
    Column("created_at", UTCDateTime, nullable=False),
    CheckConstraint("kind IN ('note', 'hypothesis')", name="note_kind"),
    Index(None, "investigation_id", "created_at"),
)
"""Analyst notes. A hypothesis is a note about something not yet shown; it is stored and shown
separately from findings, which carry evidence."""

V10_TABLES = (entity_relationships, relationship_evidence, investigation_notes)


# ------------------------------------------------- v11: liquidity pool creation events

pool_events = Table(
    "pool_events",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("chain", String(32), nullable=False),
    Column("protocol", String(24), nullable=False),
    Column("factory", String(100), nullable=False),
    Column("pool", String(100), nullable=False),
    Column("token0", String(100), nullable=False),
    Column("token1", String(100), nullable=False),
    Column("fee", Integer, nullable=True),
    Column("tx_id", String(100), nullable=False),
    Column("log_index", Integer, nullable=False),
    Column("block_number", Integer, nullable=False),
    Column("block_hash", String(100), nullable=False),
    Column("block_time", UTCDateTime, nullable=False),
    Column("finality", String(12), nullable=False),
    Column("stored_at", UTCDateTime, nullable=False),
    UniqueConstraint("chain", "tx_id", "log_index"),
    CheckConstraint("protocol IN ('v2_like', 'v3_like')", name="pool_protocol"),
    Index(None, "chain", "pool"),
    Index(None, "chain", "block_time"),
)
"""Pool-creation events seen in finalized blocks. ``protocol`` names the event layout that matched,
not a verified DEX: any contract can emit it, so a pool is an observation about an event."""

V11_TABLES = (pool_events,)


# ------------------------------------------------- v12: token statistics, pool reserves

token_stats = Table(
    "token_stats",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("chain", String(32), nullable=False),
    Column("token", String(100), nullable=False),
    Column("first_seen_block", Integer, nullable=False),
    Column("first_seen_at", UTCDateTime, nullable=False),
    Column("first_tx_id", String(100), nullable=False),
    Column("transfers_seen", Integer, nullable=False),
    Column("last_seen_block", Integer, nullable=False),
    UniqueConstraint("chain", "token"),
    Index(None, "chain", "first_seen_at"),
)
"""Per-token counters from the collector's ERC-20 Transfer scan. ``first_seen_*`` is the first
time the *collector* saw the token, never the token's creation."""

pool_reserves = Table(
    "pool_reserves",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("chain", String(32), nullable=False),
    Column("pool", String(100), nullable=False),
    Column("tx_id", String(100), nullable=False),
    Column("log_index", Integer, nullable=False),
    Column("block_number", Integer, nullable=False),
    Column("block_hash", String(100), nullable=False),
    Column("block_time", UTCDateTime, nullable=False),
    Column("reserve0", String(80), nullable=False),
    Column("reserve1", String(80), nullable=False),
    Column("finality", String(12), nullable=False),
    Column("stored_at", UTCDateTime, nullable=False),
    UniqueConstraint("chain", "tx_id", "log_index"),
    Index(None, "chain", "pool", "block_number"),
)
"""Reserves announced by v2-style ``Sync`` events of pools the collector knows. Reserves are what
the event states, not a price and not total value locked."""

V12_TABLES = (token_stats, pool_reserves)


# ------------------------------------------------- v13: Solana discoveries

solana_discoveries = Table(
    "solana_discoveries",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("kind", String(12), nullable=False),
    Column("ref", String(64), nullable=False),
    Column("slot", Integer, nullable=False),
    Column("blockhash", String(64), nullable=False),
    Column("signature", String(100), nullable=False),
    Column("block_time", UTCDateTime, nullable=True),
    Column("detail_json", Text, nullable=False),
    Column("finality", String(12), nullable=False),
    Column("stored_at", UTCDateTime, nullable=False),
    UniqueConstraint("kind", "ref"),
    CheckConstraint("kind IN ('mint', 'program', 'pool')", name="solana_discovery_kind"),
    Index(None, "kind", "slot"),
)
"""New mints, programs and pools announced by instructions in finalized slots. ``ref`` is the mint,
program or pool account; the row records the first announcement the collector saw, not a verified
launch. Pools come only from the two AMM layouts in ``bip.chains.solana.programs``."""

V13_TABLES = (solana_discoveries,)


# ------------------------------------------------- v14: reviewed entity labels

entity_labels = Table(
    "entity_labels",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("chain", String(32), nullable=False),
    Column("ref", String(100), nullable=False),
    Column("entity_kind", String(12), nullable=False),
    Column("category", String(16), nullable=False),
    Column("name", String(80), nullable=False),
    Column("status", String(10), nullable=False),
    Column("source", String(10), nullable=False),
    Column("proposed_by", String(80), nullable=False),
    Column("requested_by", String(80), nullable=True),
    Column("evidence_json", Text, nullable=False),
    Column("note", String(500), nullable=True),
    Column("reviewed_by", String(80), nullable=True),
    Column("review_note", String(500), nullable=True),
    Column("created_at", UTCDateTime, nullable=False),
    Column("reviewed_at", UTCDateTime, nullable=True),
    UniqueConstraint("chain", "ref", "category", "name"),
    CheckConstraint("status IN ('proposed', 'approved', 'rejected')", name="entity_label_status"),
    CheckConstraint("source IN ('analyst', 'ai', 'signal')", name="entity_label_source"),
    CheckConstraint(
        "entity_kind IN ('wallet', 'contract', 'token', 'pool', 'program')",
        name="entity_label_kind",
    ),
    CheckConstraint(
        "category IN ('exchange', 'protocol', 'bridge', 'market_maker', 'treasury', 'team',"
        " 'other')",
        name="entity_label_category",
    ),
    Index(None, "chain", "ref"),
    Index(None, "status"),
)
"""Attribution of an address to an exchange, protocol or similar *organisation*, never to a person.
A label is ``proposed`` until a human approves it with traceable evidence; only approved labels are
ever shown as attribution. AI and signal proposals stay proposals."""

V14_TABLES = (entity_labels,)


# ------------------------------------------------- v16: BIP-owned checkpoints and coverage

ingestion_checkpoints = Table(
    "ingestion_checkpoints",
    metadata,
    Column("chain", String(32), primary_key=True),
    Column("network", String(32), primary_key=True),
    Column("stream", String(40), primary_key=True),
    Column("direction", String(12), primary_key=True),
    Column("position_kind", String(8), nullable=False),
    Column("cursor", Integer, nullable=True),
    Column("cursor_hash", String(100), nullable=True),
    Column("boundary", Integer, nullable=True),
    Column("head_seen", Integer, nullable=True),
    Column("head_seen_at", UTCDateTime, nullable=True),
    Column("last_batch_from", Integer, nullable=True),
    Column("last_batch_to", Integer, nullable=True),
    Column("last_committed_at", UTCDateTime, nullable=True),
    Column("status", String(16), nullable=False),
    Column("last_error_category", String(32), nullable=True),
    Column("last_error_at", UTCDateTime, nullable=True),
    Column("last_providers_json", Text, nullable=False, server_default="[]"),
    Column("decoder_version", String(16), nullable=False),
    Column("config_version", String(64), nullable=True),
    Column("recovery_json", Text, nullable=False, server_default="{}"),
    Column("updated_at", UTCDateTime, nullable=False),
    CheckConstraint("direction IN ('live', 'historical')", name="checkpoint_direction"),
    CheckConstraint("position_kind IN ('block', 'slot')", name="checkpoint_position_kind"),
    CheckConstraint(
        "status IN ('idle', 'running', 'stalled', 'blocked', 'complete', 'paused')",
        name="checkpoint_status",
    ),
)
"""BIP's own ingestion progress per chain, network, stream and direction. ``cursor`` is the last
block (Ethereum) or slot (Solana) whose batch was committed; it never moves on a provider failure.
``live`` moves forward toward the head, ``historical`` moves backward toward ``boundary``; the two
are independent rows. Providers are provenance (``last_providers_json``), never part of the key.
``cursor_hash`` always belongs to ``cursor`` (``NULL`` when that position has no known hash), and
``head_seen`` is the chain head the last run observed, so lag can be read without a provider."""

coverage_ranges = Table(
    "coverage_ranges",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("chain", String(32), nullable=False),
    Column("network", String(32), nullable=False),
    Column("stream", String(40), nullable=False),
    Column("position_kind", String(8), nullable=False),
    Column("from_pos", Integer, nullable=False),
    Column("to_pos", Integer, nullable=False),
    Column("status", String(24), nullable=False),
    Column("provider_id", String(64), nullable=True),
    Column("decoder_version", String(16), nullable=False),
    Column("attempts", Integer, nullable=False, server_default="0"),
    Column("reason", String(300), nullable=True),
    Column("first_recorded_at", UTCDateTime, nullable=False),
    Column("last_recorded_at", UTCDateTime, nullable=False),
    Column("resolved_at", UTCDateTime, nullable=True),
    CheckConstraint("to_pos >= from_pos", name="coverage_range_order"),
    CheckConstraint("position_kind IN ('block', 'slot')", name="coverage_position_kind"),
    CheckConstraint(
        "status IN ('processed', 'confirmed_empty', 'incomplete', 'failed', 'skipped',"
        " 'provider_unavailable')",
        name="coverage_status",
    ),
    Index(None, "chain", "network", "stream", "from_pos"),
    Index(None, "chain", "network", "stream", "status"),
)
"""What BIP knows about each block or slot range of a stream. ``processed`` means read and handled
under the stream's rules (it can hold zero matches); ``confirmed_empty`` means the chain itself has
no block there (a skipped Solana slot); ``incomplete`` means read but not everything was stored;
``failed`` means given up after repeated reads; ``skipped`` means deliberately not read;
``provider_unavailable`` means no provider served it. A range with no row is *not observed*, and a
range beyond the live cursor is *not yet processed*: neither is ever shown as empty. A gap row
(``failed``, ``skipped``, ``provider_unavailable``) gets ``resolved_at`` when a later read processes
its whole range; it is kept as history. ``incomplete`` is never resolved that way, because it
qualifies a processed read of the same positions rather than replacing one."""

V16_TABLES = (ingestion_checkpoints, coverage_ranges)


# ------------------------------------------------- v17: per-provider daily request usage

provider_usage_daily = Table(
    "provider_usage_daily",
    metadata,
    Column("provider_id", String(64), primary_key=True),
    Column("day", String(10), primary_key=True),
    Column("requests", Integer, nullable=False, server_default="0"),
    Column("failures", Integer, nullable=False, server_default="0"),
    Column("updated_at", UTCDateTime, nullable=False),
)
"""Requests BIP itself sent to each provider per UTC day (``YYYY-MM-DD``), counted by the router
for every attempt. It is BIP's own count, not the provider's billing: credit-weighted plans
(compute units, credits) cost more per request than one."""

V17_TABLES = (provider_usage_daily,)


# ------------------------------------------------- v18: intelligence memory, review, expansion

entities = Table(
    "entities",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("chain", String(32), nullable=False),
    Column("ref", String(100), nullable=False),
    Column("kind", String(16), nullable=False),
    Column("first_seen_at", UTCDateTime, nullable=True),
    Column("last_seen_at", UTCDateTime, nullable=True),
    Column("created_at", UTCDateTime, nullable=False),
    Column("updated_at", UTCDateTime, nullable=False),
    UniqueConstraint("chain", "ref"),
    CheckConstraint(
        "kind IN ('wallet', 'contract', 'token', 'pool', 'program')", name="entity_kind"
    ),
    Index(None, "chain", "kind"),
    Index(None, "last_seen_at"),
)
"""One persistent identity per chain address. Identity is the address only: two addresses are
never merged because they behave alike. What BIP knows about an entity lives in ``entity_facts``;
``kind`` is the kind the evidence supports (``contract`` once a deployment is observed)."""

entity_facts = Table(
    "entity_facts",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("entity_id", Integer, ForeignKey("entities.id", ondelete="CASCADE"), nullable=False),
    Column("fact_key", String(64), nullable=False),
    Column("value_json", Text, nullable=False),
    Column("evidence_class", String(12), nullable=False),
    Column("change", String(14), nullable=False),
    Column("source", String(80), nullable=False),
    Column("source_chain", String(32), nullable=True),
    Column("source_tx", String(100), nullable=True),
    Column("observed_at", UTCDateTime, nullable=True),
    Column("recorded_at", UTCDateTime, nullable=False),
    Column("confirmed_at", UTCDateTime, nullable=False),
    Column("confirmations", Integer, nullable=False, server_default="1"),
    Column("supersedes_id", Integer, nullable=True),
    Column("status", String(12), nullable=False),
    CheckConstraint(
        "evidence_class IN ('observed', 'statistical', 'heuristic', 'hypothesis', 'reviewed')",
        name="fact_evidence_class",
    ),
    CheckConstraint(
        "change IN ('new', 'changed', 'contradiction', 'invalidated')", name="fact_change"
    ),
    CheckConstraint(
        "status IN ('current', 'superseded', 'invalidated', 'outdated')", name="fact_status"
    ),
    Index(None, "entity_id", "fact_key", "status"),
    Index(None, "source_chain", "source_tx"),
)
"""Append-only knowledge about an entity. A fact is never overwritten: a different value for the
same key appends a ``changed`` row that supersedes the previous one; seeing the same value again
only raises ``confirmations``; conflicting reviewed sources append a ``contradiction`` and both
stay visible; a fact resting on an orphaned transaction becomes ``invalidated``. ``evidence_class``
separates observed facts, statistical signals, heuristics, hypotheses and human-reviewed labels."""

signal_decisions = Table(
    "signal_decisions",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("signal_id", Integer, ForeignKey("signals.id", ondelete="CASCADE"), nullable=False),
    Column("from_state", String(24), nullable=False),
    Column("to_state", String(24), nullable=False),
    Column("reason_code", String(32), nullable=False),
    Column("note", String(500), nullable=True),
    Column("actor", String(80), nullable=False),
    Column("decided_at", UTCDateTime, nullable=False),
    # v19 (table rebuilt): duplicate link, correction, wallet label, label-definition version
    Column("duplicate_of", Integer, ForeignKey("signals.id", ondelete="SET NULL"), nullable=True),
    Column("correction", String(500), nullable=True),
    Column("wallet_label", String(40), nullable=True),
    Column("definitions_version", String(8), nullable=True),
    CheckConstraint(
        "to_state IN ('new', 'pending_review', 'investigating', 'monitoring', 'confirmed',"
        " 'rejected', 'duplicate', 'insufficient_evidence', 'archived', 'accepted')",
        name="decision_state",
    ),
    Index(None, "signal_id", "decided_at"),
)
"""Human review of a candidate: every state change with its required reason, actor and time. The
review state of a signal is its latest decision (``new`` when there is none). Review is separate
from the machine status; confirming a candidate never makes it a verified fact. ``accepted`` is
the pre-v19 name of ``confirmed``: kept only so historical rows stay valid, never written now."""

discovery_examined = Table(
    "discovery_examined",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("policy", String(40), nullable=False),
    Column("chain", String(32), nullable=False),
    Column("ref", String(100), nullable=False),
    Column("depth", Integer, nullable=False),
    Column("via_ref", String(100), nullable=True),
    Column("run_id", Integer, nullable=True),
    Column("outcome", String(16), nullable=False),
    Column("examined_at", UTCDateTime, nullable=False),
    UniqueConstraint("policy", "chain", "ref"),
    CheckConstraint(
        "outcome IN ('examined', 'candidate', 'skipped_budget', 'skipped_depth')",
        name="examined_outcome",
    ),
    Index(None, "policy", "examined_at"),
)
"""What a bounded expansion policy looked at, so it never re-examines an entity within its
cooldown and an interrupted run resumes from its frontier."""

V18_TABLES = (entities, entity_facts, signal_decisions, discovery_examined)

entity_label_events = Table(
    "entity_label_events",
    metadata,
    Column("id", Integer, primary_key=True),
    Column(
        "label_id",
        Integer,
        ForeignKey("entity_labels.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("event", String(12), nullable=False),
    Column("actor", String(80), nullable=False),
    Column("note", String(500), nullable=True),
    Column("evidence_count", Integer, nullable=False),
    Column("at", UTCDateTime, nullable=False),
    CheckConstraint(
        "event IN ('proposed', 'reproposed', 'approved', 'rejected')", name="label_event_kind"
    ),
    Index(None, "label_id", "id"),
)
"""Append-only history of an entity label: every proposal, re-proposal and review decision, so a
re-proposed label still shows who rejected it earlier and why (v19)."""

signal_feature_snapshots = Table(
    "signal_feature_snapshots",
    metadata,
    Column(
        "signal_id",
        Integer,
        ForeignKey("signals.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("feature_version", String(16), nullable=False),
    Column("chain", String(32), nullable=False),
    Column("family", String(40), nullable=False),
    Column("detector_id", String(64), nullable=False),
    Column("subject_ref", String(100), nullable=False),
    Column("observed_at", UTCDateTime, nullable=False),
    Column("rule_score", Float(asdecimal=False), nullable=False),
    Column("features_json", Text, nullable=False),
    Column("created_at", UTCDateTime, nullable=False),
    Index(None, "chain", "observed_at"),
)
"""Point-in-time features of a candidate, written once when the signal is created and never
updated: the signal row itself is refreshed by later runs (score, explanation, merged events), so
only this snapshot shows what was known at creation. Features read only data at or before
``observed_at`` (v19)."""

signal_ranking_runs = Table(
    "signal_ranking_runs",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("created_at", UTCDateTime, nullable=False),
    Column("actor", String(80), nullable=False),
    Column("status", String(24), nullable=False),
    Column("feature_version", String(16), nullable=False),
    Column("ranker_version", String(16), nullable=False),
    Column("dataset_hash", String(64), nullable=False),
    Column("window_from", UTCDateTime, nullable=True),
    Column("window_to", UTCDateTime, nullable=True),
    Column("summary_json", Text, nullable=False),
    CheckConstraint(
        "status IN ('completed', 'not_ready')",
        name="ranking_run_status",
    ),
)
"""One evaluation of candidate ranking against human ground truth: label counts, splits, data
windows, versions, per-scorer metrics, model parameters and drift (v19). Only real labels are
ever stored here; tests that exercise the supervised path with synthetic labels do not persist."""

V19_TABLES: list[Table] = [entity_label_events, signal_feature_snapshots, signal_ranking_runs]
"""Tables added in v19; later sections of this migration append to it."""

# ---------------------------------------------------------------------------------------------
# v20: investigation cases
# ---------------------------------------------------------------------------------------------

CASE_TYPES: tuple[str, ...] = (
    "rugpull",
    "hack_tracking",
    "cluster",
    "insider",
    "ecosystem",
    "sanctions_aml",
    "mev_sandwich",
    "flash_loan",
    "nft_wash_trading",
    "pump_dump",
    "phishing_tracking",
)
CASE_STATUSES: tuple[str, ...] = ("open", "in_review", "closed", "archived")
EVIDENCE_KINDS: tuple[str, ...] = ("verified_observation", "statistical_signal", "hypothesis")
HYPOTHESIS_STATUSES: tuple[str, ...] = ("open", "supported", "refuted", "inconclusive")
LEAD_STATUSES: tuple[str, ...] = ("new", "investigating", "resolved", "dismissed")

cases = Table(
    "cases",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("title", String(200), nullable=False),
    Column("case_type", String(24), nullable=False),
    Column("status", String(16), nullable=False),
    Column("chain", String(32), nullable=True),
    Column("summary", String(2000), nullable=True),
    Column("template_version", String(16), nullable=False),
    Column("created_by", String(80), nullable=False),
    Column("created_at", UTCDateTime, nullable=False),
    Column("updated_at", UTCDateTime, nullable=False),
    Column("closed_at", UTCDateTime, nullable=True),
    CheckConstraint(_in("case_type", CASE_TYPES), name="case_type"),
    CheckConstraint(_in("status", CASE_STATUSES), name="status"),
    Index(None, "case_type", "status"),
)

case_evidence = Table(
    "case_evidence",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("case_id", Integer, ForeignKey("cases.id", ondelete="CASCADE"), nullable=False),
    Column("kind", String(24), nullable=False),
    Column("chain", String(32), nullable=True),
    Column("subject_type", String(24), nullable=False),
    Column("subject_ref", String(200), nullable=False),
    Column("description", String(1000), nullable=False),
    Column("payload_json", Text, nullable=True),
    Column("source_kind", String(24), nullable=False),
    Column("provider_id", String(64), nullable=True),
    Column("source_ref", String(300), nullable=True),
    Column("raw_ref", String(100), nullable=True),
    Column("collected_at", UTCDateTime, nullable=False),
    Column("created_at", UTCDateTime, nullable=False),
    CheckConstraint(_in("kind", EVIDENCE_KINDS), name="kind"),
    Index(None, "case_id", "kind"),
)
"""Evidence attached to a case; provenance (source, provider, raw ref, collection time) required."""

case_hypotheses = Table(
    "case_hypotheses",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("case_id", Integer, ForeignKey("cases.id", ondelete="CASCADE"), nullable=False),
    Column("statement", String(1000), nullable=False),
    Column("status", String(16), nullable=False),
    Column("confidence", Float(asdecimal=False), nullable=True),
    Column("evidence_ids_json", Text, nullable=False),
    Column("created_by", String(80), nullable=False),
    Column("created_at", UTCDateTime, nullable=False),
    Column("updated_at", UTCDateTime, nullable=False),
    CheckConstraint(_in("status", HYPOTHESIS_STATUSES), name="status"),
    CheckConstraint("confidence IS NULL OR (confidence >= 0 AND confidence <= 1)", name="conf"),
    Index(None, "case_id", "status"),
)
"""Hypotheses are labelled as such; ``evidence_ids_json`` lists supporting case_evidence ids."""

case_leads = Table(
    "case_leads",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("case_id", Integer, ForeignKey("cases.id", ondelete="CASCADE"), nullable=False),
    Column("title", String(200), nullable=False),
    Column("status", String(16), nullable=False),
    Column("priority", Integer, nullable=False),
    Column("subject_type", String(24), nullable=True),
    Column("subject_ref", String(200), nullable=True),
    Column("rationale", String(1000), nullable=True),
    Column("source_evidence_id", Integer, ForeignKey("case_evidence.id"), nullable=True),
    Column("created_at", UTCDateTime, nullable=False),
    Column("updated_at", UTCDateTime, nullable=False),
    CheckConstraint(_in("status", LEAD_STATUSES), name="status"),
    CheckConstraint("priority BETWEEN 1 AND 5", name="priority"),
    Index(None, "case_id", "status"),
)

V20_TABLES = (cases, case_evidence, case_hypotheses, case_leads)


# ---------------------------------------------------------------------------------------------
# v21: human-in-the-loop curation feedback
# ---------------------------------------------------------------------------------------------

CURATION_TARGETS: tuple[str, ...] = ("classification_label", "pattern_match")
CURATION_DECISIONS: tuple[str, ...] = ("accepted", "rejected", "needs_evidence")

curation_feedback = Table(
    "curation_feedback",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("target_type", String(24), nullable=False),
    Column("target_key", String(64), nullable=False),
    Column("label", String(64), nullable=False),
    Column("chain", String(32), nullable=True),
    Column("address", String(100), nullable=True),
    Column("decision", String(16), nullable=False),
    Column("reviewer", String(80), nullable=False),
    Column("note", String(500), nullable=True),
    Column("model_ref", String(120), nullable=True),
    Column("model_confidence", Float(asdecimal=False), nullable=True),
    Column("snapshot_json", Text, nullable=False),
    Column("training_label_id", Integer, ForeignKey("wallet_labels.id"), nullable=True),
    Column("created_at", UTCDateTime, nullable=False),
    CheckConstraint(_in("target_type", CURATION_TARGETS), name="target_type"),
    CheckConstraint(_in("decision", CURATION_DECISIONS), name="decision"),
    Index(None, "target_type", "target_key", "label"),
)
"""Append-only analyst verdicts on model classifications and pattern matches. ``snapshot_json``
freezes what the analyst saw (prediction, confidence, evidence refs) so the signal keeps its
provenance. ``training_label_id`` links the ``wallet_labels`` row written for accept/reject of a
classification (human labels only; predictions are never written as labels)."""

V21_TABLES = (curation_feedback,)

# ------------------------------------------------- v23: alert delivery outbox

ALERT_DELIVERY_STATUSES = ("pending", "delivered", "failed")

alert_deliveries = Table(
    "alert_deliveries",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("alert_id", Integer, ForeignKey("alerts.id", ondelete="CASCADE"), nullable=False),
    Column("channel", String(24), nullable=False),
    Column("status", String(12), nullable=False),
    Column("attempts", Integer, nullable=False, default=0),
    Column("next_attempt_at", UTCDateTime, nullable=False),
    Column("last_error", String(200), nullable=True),
    Column("delivered_at", UTCDateTime, nullable=True),
    CheckConstraint(_in("status", ALERT_DELIVERY_STATUSES), name="delivery_status"),
    UniqueConstraint("alert_id", "channel"),
    Index(None, "status", "next_attempt_at"),
)
"""Outbox of alerts waiting for an external channel. Discovery writes ``pending`` rows in the
same transaction as the alert, with no network I/O; the alert dispatcher sends them later.
Delivery is at-least-once: a crash between a send and the status update can resend once.
``last_error`` is redacted and never holds a secret."""

V23_TABLES = (alert_deliveries,)


# ------------------------------------------------- v24: web feeds (roadmap Stage 14, part)

web_feed_state = Table(
    "web_feed_state",
    metadata,
    Column("url", String(500), primary_key=True),
    Column("etag", String(200), nullable=True),
    Column("last_modified", String(100), nullable=True),
    Column("last_fetch_at", UTCDateTime, nullable=True),
    Column("last_outcome", String(24), nullable=True),
    Column("last_error", String(200), nullable=True),
    Column("last_request_id", String(40), nullable=True),
    Column("items_stored", Integer, nullable=False, default=0),
)
"""Per-feed fetch state: conditional-GET validators and the last outcome. Small; kept."""

web_feed_items = Table(
    "web_feed_items",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("feed_url", String(500), nullable=False),
    Column("item_key", String(64), nullable=False),
    Column("guid", String(500), nullable=True),
    Column("title", String(500), nullable=True),
    Column("link", String(1000), nullable=True),
    Column("published", String(64), nullable=True),
    Column("author", String(200), nullable=True),
    Column("request_id", String(40), nullable=False),
    Column("content_sha256", String(64), nullable=False),
    Column("fetched_at", UTCDateTime, nullable=False),
    UniqueConstraint("feed_url", "item_key"),
    Index(None, "fetched_at"),
)
"""Items as a feed published them. ``item_key`` is a hash of the guid (else link, else title) so
an item is stored once. ``content_sha256`` and ``request_id`` identify the fetched document. An
item is an observation of a publication, not a verified fact about its content."""

V24_TABLES = (web_feed_state, web_feed_items)


# ------------------------------------------------- v25: keyed REST integrations

source_records = Table(
    "source_records",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("provider_id", String(64), nullable=False),
    Column("kind", String(40), nullable=False),
    Column("subject", String(200), nullable=False),
    Column("payload_json", Text, nullable=False),
    Column("content_sha256", String(64), nullable=False),
    Column("request_id", String(40), nullable=False),
    Column("fetched_at", UTCDateTime, nullable=False),
    UniqueConstraint("provider_id", "kind", "subject"),
)
"""The latest answer of a keyed integration per subject (an Etherscan contract, a Dune query).
An observed provider response, not independently verified; ``request_id`` and the response hash
identify the fetch. Bounded by the integration's own row and size caps."""

token_prices = Table(
    "token_prices",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("chain", String(32), nullable=False),
    Column("asset", String(100), nullable=False),
    Column("currency", String(8), nullable=False),
    Column("provider_id", String(64), nullable=False),
    Column("price", String(64), nullable=False),
    Column("provider_updated_at", UTCDateTime, nullable=True),
    Column("fetched_at", UTCDateTime, nullable=False),
    Column("request_id", String(40), nullable=False),
    UniqueConstraint("chain", "asset", "currency", "provider_id"),
)
"""Latest provider-reported price per asset. ``price`` is a decimal string as the provider gave
it; a missing price is no row, never zero. Market context, never evidence of on-chain facts."""

V25_TABLES = (source_records, token_prices)


bigquery_usage = Table(
    "bigquery_usage",
    metadata,
    Column("month", String(7), primary_key=True),
    Column("bytes_processed", BigInteger, nullable=False),
    Column("queries", Integer, nullable=False),
    Column("updated_at", UTCDateTime, nullable=False),
)
"""BigQuery bytes BIP scanned per UTC month (``YYYY-MM``), by its own count. Enforces the
owner's monthly scan budget across restarts; Google's own bill is the authority."""

V26_TABLES = (bigquery_usage,)


# ----------------------------------------- v27: free non-RPC intel & unseen ML

external_intel_snapshots = Table(
    "external_intel_snapshots",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("provider", String(64), nullable=False),
    Column("kind", String(64), nullable=False),
    Column("chain", String(32), nullable=False),
    Column("subject", String(200), nullable=False),
    Column("features_json", Text, nullable=False),
    Column("payload_json", Text, nullable=False),
    Column("content_sha256", String(64), nullable=False),
    Column("fetched_at", UTCDateTime, nullable=False),
    UniqueConstraint("provider", "kind", "chain", "subject"),
    Index("ix_ext_intel_chain_subject", "chain", "subject"),
    Index("ix_ext_intel_fetched_at", "fetched_at"),
)
"""Deduplicated snapshots from free non-RPC blockchain data providers (Ethplorer, Sourcify,
GoPlusLabs, Blockscout, DefiLlama, GeckoTerminal, DexScreener, RugCheck, CoinGecko, BigQuery)."""

ml_training_samples = Table(
    "ml_training_samples",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("entity_key", String(240), nullable=False),
    Column("chain", String(32), nullable=False),
    Column("address", String(200), nullable=False),
    Column("entity_kind", String(32), nullable=False),
    Column("as_of", UTCDateTime, nullable=False),
    Column("label_name", String(64), nullable=False),
    Column("label_value", Integer, nullable=True),
    Column("label_class", String(64), nullable=True),
    Column("label_source", String(100), nullable=False),
    Column("features_json", Text, nullable=False),
    Column("data_sources_json", Text, nullable=False),
    Column("created_at", UTCDateTime, nullable=False),
    UniqueConstraint("entity_key", "label_name", "as_of"),
    Index("ix_ml_samples_chain_kind_label", "chain", "entity_kind", "label_name"),
    Index("ix_ml_samples_as_of", "as_of"),
)
"""Entity-scoped, timestamped feature+label training samples persisted for unseen-entity ML."""

ml_model_evaluations = Table(
    "ml_model_evaluations",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("model_name", String(100), nullable=False),
    Column("model_version", String(40), nullable=False),
    Column("chain", String(32), nullable=False),
    Column("eval_kind", String(64), nullable=False),
    Column("train_entities", Integer, nullable=False),
    Column("test_entities", Integer, nullable=False),
    Column("metrics_json", Text, nullable=False),
    Column("top_unseen_json", Text, nullable=False),
    Column("notes", Text, nullable=True),
    Column("evaluated_at", UTCDateTime, nullable=False),
    Index("ix_ml_evals_model_chain", "model_name", "chain"),
    Index("ix_ml_evals_evaluated_at", "evaluated_at"),
)
"""Strict unseen-entity & temporal holdout evaluation reports for BIP ML models."""

V27_TABLES = (external_intel_snapshots, ml_training_samples, ml_model_evaluations)


# ----------------------------------------- v28: Web Intelligence Scraper subsystem

web_intel_sources = Table(
    "web_intel_sources",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("source_key", String(100), nullable=False, unique=True),
    Column("name", String(200), nullable=False),
    Column("category", String(40), nullable=False),
    Column("base_url", String(1000), nullable=False),
    Column("seed_urls_json", Text, nullable=False),
    Column("feed_urls_json", Text, nullable=False),
    Column("sitemap_urls_json", Text, nullable=False),
    Column("allowed_domains_json", Text, nullable=False),
    Column("allow_patterns_json", Text, nullable=False),
    Column("deny_patterns_json", Text, nullable=False),
    Column("selectors_json", Text, nullable=False),
    Column("render_mode", String(24), nullable=False),
    Column("respect_robots_txt", Boolean, nullable=False),
    Column("rate_limit_rps", Float, nullable=False),
    Column("max_depth", Integer, nullable=False),
    Column("request_budget", Integer, nullable=False),
    Column("schedule_minutes", Integer, nullable=False),
    Column("enabled", Boolean, nullable=False),
    Column("last_crawled_at", UTCDateTime, nullable=True),
    Column("created_at", UTCDateTime, nullable=False),
    Column("updated_at", UTCDateTime, nullable=False),
    CheckConstraint(
        "category IN ('docs', 'security_advisory', 'incident_report', 'feed', 'general')",
        name="web_intel_source_category",
    ),
    CheckConstraint(
        "render_mode IN ('scrapy', 'http', 'playwright')",
        name="web_intel_source_render_mode",
    ),
    Index("ix_web_intel_sources_enabled", "enabled"),
    Index("ix_web_intel_sources_category", "category"),
)
"""Configurable source registry for BIP's Web Intelligence Scraper subsystem."""

web_intel_crawl_runs = Table(
    "web_intel_crawl_runs",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("source_id", Integer, ForeignKey("web_intel_sources.id", ondelete="CASCADE"), nullable=False),
    Column("engine", String(24), nullable=False),
    Column("status", String(24), nullable=False),
    Column("pages_fetched", Integer, nullable=False),
    Column("pages_unchanged", Integer, nullable=False),
    Column("pages_changed", Integer, nullable=False),
    Column("pages_blocked", Integer, nullable=False),
    Column("entities_extracted", Integer, nullable=False),
    Column("error_summary", Text, nullable=True),
    Column("failure_logs_json", Text, nullable=True),
    Column("started_at", UTCDateTime, nullable=False),
    Column("finished_at", UTCDateTime, nullable=True),
    CheckConstraint("engine IN ('scrapy', 'http', 'playwright')", name="web_intel_run_engine"),
    CheckConstraint("status IN ('running', 'completed', 'partial', 'blocked', 'failed')", name="web_intel_run_status"),
    Index("ix_web_intel_runs_source_started", "source_id", "started_at"),
)
"""Per-run audit, compliance, and request-budget tracking for web intelligence crawls."""

web_intel_documents = Table(
    "web_intel_documents",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("source_id", Integer, ForeignKey("web_intel_sources.id", ondelete="CASCADE"), nullable=False),
    Column("url", String(2000), nullable=False),
    Column("canonical_url", String(2000), nullable=False, unique=True),
    Column("content_type", String(120), nullable=True),
    Column("http_status", Integer, nullable=True),
    Column("access_status", String(32), nullable=False),
    Column("title", String(500), nullable=True),
    Column("description", Text, nullable=True),
    Column("author", String(200), nullable=True),
    Column("published_at", String(80), nullable=True),
    Column("text_content", Text, nullable=False),
    Column("metadata_json", Text, nullable=False),
    Column("links_json", Text, nullable=False),
    Column("tables_json", Text, nullable=False),
    Column("raw_evidence_excerpt", Text, nullable=False),
    Column("content_hash", String(64), nullable=False),
    Column("version_count", Integer, nullable=False),
    Column("ai_summary", Text, nullable=True),
    Column("ai_provider", String(80), nullable=True),
    Column("first_seen_at", UTCDateTime, nullable=False),
    Column("last_fetched_at", UTCDateTime, nullable=False),
    Column("last_changed_at", UTCDateTime, nullable=False),
    CheckConstraint(
        "access_status IN ('ok', 'access_restricted', 'robots_disallowed', 'captcha_blocked', 'error')",
        name="web_intel_doc_access_status",
    ),
    Index("ix_web_intel_docs_source_id", "source_id"),
    Index("ix_web_intel_docs_content_hash", "content_hash"),
    Index("ix_web_intel_docs_last_fetched", "last_fetched_at"),
)
"""Canonical current document records with provenance, bounded raw evidence, and change hashes."""

web_intel_document_versions = Table(
    "web_intel_document_versions",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("document_id", Integer, ForeignKey("web_intel_documents.id", ondelete="CASCADE"), nullable=False),
    Column("crawl_run_id", Integer, ForeignKey("web_intel_crawl_runs.id", ondelete="SET NULL"), nullable=True),
    Column("version_number", Integer, nullable=False),
    Column("content_hash", String(64), nullable=False),
    Column("title", String(500), nullable=True),
    Column("text_excerpt", Text, nullable=False),
    Column("diff_summary", Text, nullable=True),
    Column("captured_at", UTCDateTime, nullable=False),
    UniqueConstraint("document_id", "version_number"),
    Index("ix_web_intel_versions_doc", "document_id", "captured_at"),
)
"""Historical document snapshots and diff summaries for content change monitoring."""

web_intel_entities = Table(
    "web_intel_entities",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("document_id", Integer, ForeignKey("web_intel_documents.id", ondelete="CASCADE"), nullable=False),
    Column("entity_type", String(32), nullable=False),
    Column("chain", String(24), nullable=False),
    Column("value", String(200), nullable=False),
    Column("normalized_value", String(200), nullable=False),
    Column("context_snippet", Text, nullable=False),
    Column("extraction_method", String(24), nullable=False),
    Column("confidence", Float, nullable=False),
    Column("verification_status", String(24), nullable=False),
    Column("correlated_wallet_id", Integer, nullable=True),
    Column("correlated_entity_id", Integer, nullable=True),
    Column("on_watchlist", Boolean, nullable=False),
    Column("corroboration_notes", Text, nullable=True),
    Column("created_at", UTCDateTime, nullable=False),
    CheckConstraint(
        "entity_type IN ('eth_address', 'sol_address', 'eth_tx_hash', 'sol_tx_sig', 'contract_address', 'protocol_name')",
        name="web_intel_entity_type",
    ),
    CheckConstraint("chain IN ('ethereum', 'solana', 'multi', 'unknown')", name="web_intel_entity_chain"),
    CheckConstraint("extraction_method IN ('regex', 'selector', 'ai')", name="web_intel_entity_method"),
    CheckConstraint("verification_status IN ('unverified', 'corroborated', 'disputed')", name="web_intel_entity_verification"),
    UniqueConstraint("document_id", "entity_type", "normalized_value"),
    Index("ix_web_intel_entities_norm", "chain", "normalized_value"),
    Index("ix_web_intel_entities_type", "entity_type"),
    Index("ix_web_intel_entities_watchlist", "on_watchlist"),
)
"""Extracted crypto addresses, tx hashes, contracts, and protocol names (unverified by default)."""

V28_TABLES = (
    web_intel_sources,
    web_intel_crawl_runs,
    web_intel_documents,
    web_intel_document_versions,
    web_intel_entities,
)


# ============================================================================ v29 tables
# Storage-efficient genesis-to-present intelligence: bounded streaming, compact aggregates,
# canonical content-hashed evidence deduplication, TTL raw buffer, reprocessing, and hard
# protection guards.

historical_stream_runs = Table(
    "historical_stream_runs",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("chain", String(32), nullable=False),
    Column("stream", String(40), nullable=False),
    Column("mode", String(24), nullable=False),
    Column("ruleset_hash", String(64), nullable=False),
    Column("from_pos", Integer, nullable=True),
    Column("to_pos", Integer, nullable=True),
    Column("status", String(24), nullable=False),
    Column("started_at", UTCDateTime, nullable=False),
    Column("finished_at", UTCDateTime, nullable=True),
    Column("blocks_processed", Integer, nullable=False, server_default="0"),
    Column("transactions_examined", Integer, nullable=False, server_default="0"),
    Column("relevant_retained", Integer, nullable=False, server_default="0"),
    Column("raw_discarded", Integer, nullable=False, server_default="0"),
    Column("storage_bytes_delta", Integer, nullable=False, server_default="0"),
    Column("gaps_recorded", Integer, nullable=False, server_default="0"),
    Column("provider_failures", Integer, nullable=False, server_default="0"),
    Column("provider_failures_json", Text, nullable=False, server_default="[]"),
    Column("providers_json", Text, nullable=False, server_default="[]"),
    Column("message", String(500), nullable=True),
    CheckConstraint(
        "mode IN ('gap_fill', 'backward', 'reprocess', 'bigquery_solana', 'live_window')",
        name="hist_stream_mode",
    ),
    CheckConstraint(
        "status IN ('running', 'succeeded', 'partial', 'paused_budget', 'blocked', 'failed')",
        name="hist_stream_status",
    ),
    Index("ix_hist_runs_chain_started", "chain", "started_at"),
)
"""Per-run telemetry for bounded genesis-to-present historical streaming."""

historical_window_aggregates = Table(
    "historical_window_aggregates",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("chain", String(32), nullable=False),
    Column("stream", String(40), nullable=False),
    Column("from_pos", Integer, nullable=False),
    Column("to_pos", Integer, nullable=False),
    Column("blocks_processed", Integer, nullable=False, server_default="0"),
    Column("empty_positions", Integer, nullable=False, server_default="0"),
    Column("tx_examined", Integer, nullable=False, server_default="0"),
    Column("tx_succeeded", Integer, nullable=False, server_default="0"),
    Column("tx_failed", Integer, nullable=False, server_default="0"),
    Column("native_volume_raw", String(100), nullable=False, server_default="0"),
    Column("unique_addresses_est", Integer, nullable=False, server_default="0"),
    Column("token_transfers_seen", Integer, nullable=False, server_default="0"),
    Column("relevant_retained", Integer, nullable=False, server_default="0"),
    Column("raw_discarded", Integer, nullable=False, server_default="0"),
    Column("ruleset_hash", String(64), nullable=False),
    Column("computed_at", UTCDateTime, nullable=False),
    Column("protected", Boolean, nullable=False, server_default="0"),
    CheckConstraint("to_pos >= from_pos", name="hist_agg_pos_order"),
    UniqueConstraint("chain", "stream", "from_pos", "to_pos", "ruleset_hash"),
    Index("ix_hist_agg_chain_pos", "chain", "stream", "from_pos"),
)
"""Compact per-window aggregates for unrelated historical activity (~150 bytes/window)."""

evidence_blobs = Table(
    "evidence_blobs",
    metadata,
    Column("sha256", String(64), primary_key=True),
    Column("chain", String(32), nullable=False),
    Column("kind", String(40), nullable=False),
    Column("ref_count", Integer, nullable=False, server_default="1"),
    Column("size_bytes", Integer, nullable=False),
    Column("compressed_bytes", Integer, nullable=False),
    Column("body_zlib", LargeBinary, nullable=False),
    Column("protected", Boolean, nullable=False, server_default="0"),
    Column("protection_reason", String(120), nullable=True),
    Column("first_seen_at", UTCDateTime, nullable=False),
    Column("last_accessed_at", UTCDateTime, nullable=False),
    Column("expires_at", UTCDateTime, nullable=True),
    Index("ix_evidence_blobs_chain_kind", "chain", "kind"),
    Index("ix_evidence_blobs_expires", "expires_at"),
)
"""Canonicalized, SHA-256 content-hashed deduplicated evidence payloads."""

raw_response_buffer = Table(
    "raw_response_buffer",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("sha256", String(64), nullable=False),
    Column("chain", String(32), nullable=False),
    Column("provider_id", String(64), nullable=False),
    Column("method", String(64), nullable=False),
    Column("position", Integer, nullable=True),
    Column("item_ref", String(120), nullable=True),
    Column("category", String(24), nullable=False),
    Column("size_bytes", Integer, nullable=False),
    Column("compressed_bytes", Integer, nullable=False),
    Column("body_zlib", LargeBinary, nullable=False),
    Column("fetched_at", UTCDateTime, nullable=False),
    Column("expires_at", UTCDateTime, nullable=False),
    Column("promoted_to_sha256", String(64), nullable=True),
    CheckConstraint(
        "category IN ('raw_buffer', 'on_demand_cache')",
        name="raw_buf_category",
    ),
    Index("ix_raw_buf_lookup", "chain", "method", "item_ref"),
    Index("ix_raw_buf_expires", "expires_at"),
    Index("ix_raw_buf_sha", "sha256"),
)
"""Ephemeral TTL raw provider responses & on-demand cache; promoted to evidence_blobs if relevant."""

historical_reprocess_runs = Table(
    "historical_reprocess_runs",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("chain", String(32), nullable=False),
    Column("stream", String(40), nullable=False),
    Column("old_ruleset_hash", String(64), nullable=True),
    Column("new_ruleset_hash", String(64), nullable=False),
    Column("from_pos", Integer, nullable=False),
    Column("to_pos", Integer, nullable=False),
    Column("status", String(20), nullable=False),
    Column("windows_total", Integer, nullable=False, server_default="0"),
    Column("windows_done", Integer, nullable=False, server_default="0"),
    Column("findings_added", Integer, nullable=False, server_default="0"),
    Column("findings_superseded", Integer, nullable=False, server_default="0"),
    Column("created_at", UTCDateTime, nullable=False),
    Column("started_at", UTCDateTime, nullable=True),
    Column("finished_at", UTCDateTime, nullable=True),
    Column("detail", String(500), nullable=True),
    CheckConstraint("to_pos >= from_pos", name="reproc_pos_order"),
    CheckConstraint(
        "status IN ('queued', 'running', 'completed', 'partial', 'failed')",
        name="reproc_status",
    ),
    Index("ix_reproc_chain_status", "chain", "status"),
)
"""Queued and completed historical reprocessing runs triggered by detection/relevance rule changes."""

storage_protection = Table(
    "storage_protection",
    metadata,
    Column("id", Integer, primary_key=True),
    Column("table_name", String(64), nullable=False),
    Column("row_key", String(160), nullable=False),
    Column("reason", String(40), nullable=False),
    Column("detail", String(300), nullable=True),
    Column("created_at", UTCDateTime, nullable=False),
    CheckConstraint(
        "reason IN ('watched_entity', 'confirmed_finding', 'audit_record', 'raw_ref_referenced', 'manual_hold')",
        name="storage_prot_reason",
    ),
    UniqueConstraint("table_name", "row_key", "reason"),
    Index("ix_storage_prot_table", "table_name", "row_key"),
)
"""Hard protection markers preventing silent eviction of watched, confirmed, or audit records."""

V29_TABLES = (
    historical_stream_runs,
    historical_window_aggregates,
    evidence_blobs,
    raw_response_buffer,
    historical_reprocess_runs,
    storage_protection,
)

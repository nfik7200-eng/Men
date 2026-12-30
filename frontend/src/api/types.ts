// Response types mirroring bip/api/schemas.py and bip/db/records.py.
// Timestamps are ISO-8601 UTC strings. Raw on-chain amounts are decimal strings.

export type Health = {
  status: "ok" | "degraded";
  version: string;
  environment: string;
  database: "ok" | "unavailable";
  storage_writes: "allowed" | "refused" | "unknown";
  timestamp: string;
};

export type NetworkObservation = {
  chain: string;
  network: string;
  provider_id: string;
  observed_at: string;
  identity: string;
  head_block: number | null;
  head_slot: number | null;
  head_hash: string | null;
  head_time: string | null;
  finalized_block: number | null;
  commitment: string | null;
};

export type ChainStatus = {
  chain: string;
  family: string;
  network: string;
  position_kind: "block" | "slot";
  configured: boolean;
  adapter_implemented: boolean;
  connected: boolean;
  data_available: boolean;
  transactions_stored: number;
  latest_stored_block: number | null;
  latest_stored_slot: number | null;
  last_successful_retrieval: string | null;
  latest_observation: NetworkObservation | null;
  usable_providers: string[];
  status_note: string;
};

export type Lifecycle =
  | "disabled"
  | "registered"
  | "configured"
  | "adapter_available"
  | "untested"
  | "healthy"
  | "degraded"
  | "unavailable";

export type Provider = {
  id: string;
  name: string;
  operator: string;
  kind: string;
  protocol: string;
  chains: string[];
  network: string | null;
  access: "public" | "credentials";
  lifecycle: Lifecycle;
  enabled: boolean;
  adapter_available: boolean;
  configuration_status: string;
  configuration_note: string;
  endpoint_host: string | null;
  methods: string[];
  archive: string;
  max_log_block_range: number | null;
  rate_limit: string;
  client_rps: number | null;
  limitations: string[];
  docs_url: string;
  terms_url: string;
  sources: string[];
  notes: string | null;
  last_check_at: string | null;
  last_success_at: string | null;
  last_failure_at: string | null;
  consecutive_failures: number;
  last_latency_ms: number | null;
  last_outcome: string | null;
};

export type HealthCheck = {
  provider_id: string;
  checked_at: string;
  ok: boolean;
  latency_ms: number | null;
  outcome: string;
  detail: string | null;
  observed_network: string | null;
  head_block: number | null;
  head_slot: number | null;
};

export type ProviderDetail = Provider & { recent_checks: HealthCheck[] };

export type IngestionJob = {
  id: number;
  chain: string;
  address: string;
  status: "running" | "succeeded" | "partial" | "failed";
  requested_limit: number;
  started_at: string;
  finished_at: string | null;
  providers: string[];
  rpc_calls: number;
  transactions_seen: number;
  transactions_stored: number;
  transfers_stored: number;
  balance_changes_stored: number;
  error_count: number;
  coverage: Record<string, unknown> | null;
  message: string | null;
  mode: string;
  errors: { occurred_at: string; stage: string; item_ref: string | null; error_code: string; detail: string }[];
};

export type ObservationRow = Record<string, unknown>;
export type ObservationPage = { total: number; limit: number; offset: number; items: ObservationRow[] };

export type FindingSummary = {
  finding_id: string;
  finding_type: string;
  status: string;
  detected_at: string;
  investigation_id: number | null;
  claim_count: number;
  evidence_count: number;
};

export type ActivityEvent = { event_type: string; summary: string; created_at: string };

export type DashboardSummary = {
  generated_at: string;
  chains: ChainStatus[];
  wallets_stored: number;
  watchlisted_addresses: number;
  transactions_stored: number;
  transfers_stored: number;
  watchlists: number;
  open_investigations: number;
  findings_stored: number;
  recent_findings: FindingSummary[];
  recent_activity: ActivityEvent[];
  providers: {
    total: number;
    rpc_providers: number;
    configured: number;
    adapters_available: number;
    healthy: number;
    degraded: number;
    unavailable: number;
    untested: number;
    disabled: number;
  };
  ingestion: {
    runs_total: number;
    runs_by_status: Record<string, number>;
    balance_changes_stored: number;
    blocks_stored: number;
  };
};

export type WalletSummary = {
  chain: string;
  address: string;
  first_observed_at: string | null;
  last_observed_at: string | null;
  transaction_count: number;
  transfer_count: number;
};

export type TransactionRecord = {
  chain: string;
  tx_id: string;
  block_number: number | null;
  slot: number | null;
  block_time: string | null;
  from_address: string | null;
  to_address: string | null;
  status: string | null;
  source_provider: string;
  verification_status: string;
  finality: string;
};

export type TransferRecord = {
  chain: string;
  tx_id: string;
  event_key: string;
  block_number: number | null;
  slot: number | null;
  standard: string;
  token: string | null;
  from_address: string | null;
  to_address: string | null;
  amount_raw: string;
  decimals: number | null;
  classification: string;
  source_provider: string;
  verification_status: string;
};

export type WalletProfile = WalletSummary & {
  first_seen_source: string;
  first_seen_ingestion: string;
  first_seen_verification: string;
  recent_transactions: TransactionRecord[];
  recent_transfers: TransferRecord[];
};

export type WalletList = { total: number; limit: number; offset: number; items: WalletSummary[] };

export type WatchlistEntry = {
  id: number;
  chain: string;
  address: string;
  note: string | null;
  added_at: string;
};

export type WatchlistSummary = {
  id: number;
  name: string;
  description: string | null;
  entry_count: number;
  created_at: string;
  updated_at: string;
};

export type Watchlist = WatchlistSummary & { entries: WatchlistEntry[] };

export type InvestigationStatus = "open" | "in_progress" | "closed";

export type InvestigationSummary = {
  id: number;
  title: string;
  description: string | null;
  status: InvestigationStatus;
  subject_chain: string | null;
  subject_address: string | null;
  finding_count: number;
  created_at: string;
  updated_at: string;
};

export type Investigation = InvestigationSummary & { findings: FindingSummary[] };

export type PublicSettings = {
  version: string;
  environment: string;
  log_level: string;
  enabled_chains: string[];
  live_requests_enabled: boolean;
  cross_verification_sample_rate: number;
  max_request_bytes: number;
  cors_origins: string[];
  database_engine: "sqlite";
  database_schema_version: number;
  storage: {
    bip_used_bytes: number;
    max_data_bytes: number;
    writes_allowed: boolean;
    reasons: string[];
  } | null;
  authentication: "disabled" | "required";
  ingest_default_limit: number;
  ingest_max_limit: number;
  ethereum_lookback_blocks: number;
  solana_commitment: string;
  rpc_timeout_s: number;
  rpc_max_attempts: number;
};

// ---------------------------------------------------------------- Stage 3: intelligence

/** Where the analysed records came from. "offline_fixture" = deterministic test data. */
export type DataOrigin = "offline_fixture" | "stored_observations";

export type IntelEnvelope = { data_origin: DataOrigin; analyzer_version: string };

export type VerificationSummary = {
  overall: string;
  total: number;
  counts: Record<string, number>;
  corroborated_share: number | null;
};

export type Confidence = {
  value: number;
  label: "low" | "medium" | "high";
  sample_size: number;
  sample_factor: number;
  verification_factor: number;
  method: string;
};

export type Scope = {
  kind: string;
  statement: string;
  first_observed: string | null;
  last_observed: string | null;
  transactions: number;
  transfers: number;
  balance_changes: number;
  truncated: boolean;
  ingestion_runs: number;
  last_ingestion_at: string | null;
};

export type Metric = { id: string; value: number; unit: string | null; label: string };

export type TxEvidence = {
  tx_id: string;
  block_number?: number | null;
  slot?: number | null;
  position?: number | null;
  block_time: string | null;
  provider: string;
  verification: string;
  asset?: string;
  amount_raw?: string;
  event_key?: string;
};

export type Counterparty = {
  address: string;
  transfers: number;
  in: number;
  out: number;
  assets: string[];
  transactions: number;
  first_seen: string | null;
  last_seen: string | null;
  resolved_from_token_account: boolean;
  verification: VerificationSummary;
  relationship: string;
};

export type Interaction = { target: string; kind: string; count: number; tx: string[]; name: string | null };

export type AnalysisRun = {
  run_id: number;
  chain: string;
  address: string;
  analyzer_version: string;
  input_hash: string;
  started_at: string;
  finished_at: string | null;
  status: string;
  reused?: boolean;
  result: { findings?: string[]; anomalies?: { detector_id: string; status: string; severity: string | null }[] } | null;
};

export type FindingClaim = { statement: string; claim_type: string; confidence: number | null; method: string | null };

export type FindingPayload = {
  finding_id: string;
  finding_type: string;
  status: string;
  explanation: string;
  confidence: number | null;
  limitations: string[];
  produced_by: string;
  detected_at: string;
  observation_start: string | null;
  observation_end: string | null;
  claims: FindingClaim[];
  investigation_id?: number | null;
};

export type IntelProfile = IntelEnvelope & {
  chain: string;
  address: string;
  scope: Scope;
  metrics: Metric[];
  volumes: { asset: string; standard: string; in_raw: string; out_raw: string; net_raw: string; in: string | null; out: string | null; net: string | null; in_count: number; out_count: number; unit_note: string | null }[];
  counterparties: { total: number; items: Counterparty[]; truncated: boolean };
  interactions: { total: number; items: Interaction[]; note: string };
  deployments: (TxEvidence & { created_contract: string })[];
  activity: { date: string; transactions: number; transfers_in: number; transfers_out: number }[];
  coverage: Record<string, unknown>;
  verification: VerificationSummary;
  limitations: string[];
  evidence_sample: TxEvidence[];
  latest_analysis: AnalysisRun | null;
  findings: FindingPayload[];
};

export type BehaviourRule = {
  rule_id: string;
  rule_version: string;
  name: string;
  status: "detected" | "not_detected" | "not_enough_data";
  claim_type: string;
  inputs: Record<string, unknown>;
  magnitude: Record<string, unknown> | null;
  supporting_count: number;
  confidence: Confidence | null;
  verification: VerificationSummary;
  explanation: string;
};

export type Behaviour = IntelEnvelope & { items: BehaviourRule[]; note: string; scope: Scope };

export type Anomaly = {
  detector_id: string;
  version: string;
  title: string;
  status: "anomaly" | "no_anomaly" | "insufficient_data" | "could_not_run";
  severity: "low" | "medium" | "high" | null;
  confidence: Confidence | null;
  window: string;
  minimum_data: string;
  baseline: string;
  thresholds: string;
  limitations: string[];
  explanation: string;
  window_start: string | null;
  window_end: string | null;
  observation_id: string;
  finding_id: string | null;
  chain: string;
  address: string;
  verification: VerificationSummary;
  evidence: { total: number; transactions: TxEvidence[]; transfers: TxEvidence[] };
};

export type AnomalyPage = IntelEnvelope & { total: number; limit: number; offset: number; items: Anomaly[] };

export type FlowAsset = {
  asset: string; standard: string; decimals: number | null;
  in_raw: string; out_raw: string; net_raw: string; in: string | null; out: string | null; net: string | null;
  in_count: number; out_count: number; self_count: number;
};

export type Flows = IntelEnvelope & {
  chain: string;
  address: string;
  canonical_source: string;
  window: { since: string | null; until: string | null; first_transfer: string | null; last_transfer: string | null };
  transfers_considered: number;
  assets: FlowAsset[];
  counterparties: { counterparty: string; asset: string; count: number; in_raw: string; out_raw: string; net_raw: string; in: string | null; out: string | null }[];
  time_buckets: { date: string; asset: string; count: number; in_raw: string; out_raw: string; in: string | null; out: string | null }[];
  largest_transfers: Record<string, (TxEvidence & { direction: string; counterparty: string | null; amount: string | null })[]>;
  repeated_paths: { from: string; to: string; asset: string; count: number }[];
  verification: VerificationSummary;
  limitations: string[];
  scope: Scope;
};

export type GraphNode = { id: string; kind: "address" | "contract" | "token" | "program"; depth: number; degree: number; center?: boolean };
export type GraphEdge = {
  id: string; source: string; target: string; kind: string; asset: string | null; count: number;
  amount_raw: string | null; first_seen: string | null; last_seen: string | null;
  evidence: TxEvidence[]; verification: VerificationSummary;
};
export type Graph = IntelEnvelope & {
  chain: string; center: string; depth: number; nodes: GraphNode[]; edges: GraphEdge[];
  limits: { max_depth: number; max_nodes: number; max_edges: number; timeout_s: number };
  truncation: { truncated: boolean; node_limit_reached: boolean; edge_limit_reached: boolean; timed_out: boolean; unexpanded_frontier: number };
  verification: VerificationSummary;
  statement: string;
};

export type ExplorerEvidenceClass = "verified" | "single_source" | "hypothesis";
export type ProviderResponseRef = {
  provider: string; endpoint_id: string | null; method: string | null; request_id: string | null;
  collected_at: string; raw_ref: string | null; raw_row: number | null; content_hash: string | null;
};
export type ExplorerEvidence = TxEvidence & { verification_status: string; provider_response: ProviderResponseRef | null };
export type ExplorerEdge = Omit<GraphEdge, "evidence"> & {
  evidence: ExplorerEvidence[]; evidence_complete: boolean; classes: Partial<Record<ExplorerEvidenceClass, number>>;
  unfiltered?: { count: number; amount_raw: string | null; first_seen: string | null; last_seen: string | null };
};
export type ExplorerTimeline = { start: string | null; end: string | null; undated: number; buckets: { start: string; end: string; count: number }[] };
export type ExplorerGraph = Omit<Graph, "edges"> & {
  edges: ExplorerEdge[]; explorer_version: string; timeline: ExplorerTimeline;
  filters: { since: string | null; until: string | null; statuses: ExplorerEvidenceClass[] };
  filtered_out: { total: number; by_status: number; outside_time_window: number; undated: number; nodes_hidden: number; edges_hidden: number };
  statuses_legend: Record<ExplorerEvidenceClass, string>;
};
export type NodeTrail = IntelEnvelope & {
  chain: string; center: string; node: GraphNode; edge_count: number; transaction_count: number;
  transactions: { tx_id: string; position: number | null; block_time: string | null; verification_status: string; evidence_class: ExplorerEvidenceClass;
    provider_response: ProviderResponseRef | null; edges: { edge_id: string; kind: string; asset: string | null }[] }[];
  block_range: { min: number; max: number } | null; providers: Record<string, number>; classes: Partial<Record<ExplorerEvidenceClass, number>>;
  incomplete_edges: string[]; statement: string;
};

export type Opportunity = {
  candidate_key: string; kind: string; chain: string; subject: string; subject_kind: string;
  label: string; score: number; current: boolean;
  features: Record<string, number>; feature_scores: Record<string, number>; weights: Record<string, number>;
  contributions: Record<string, number>;
  observation_period: { recent_start: string; anchor: string; prior_start: string };
  evidence: { tx_ids: string[]; total: number };
  verification: VerificationSummary;
  coverage: { ingested_wallets: number; events_considered: number };
  uncertainty: string[]; disclaimer: string;
  rule: Record<string, unknown>;
  first_detected_at: string; last_detected_at: string;
};
export type OpportunityPage = IntelEnvelope & { total: number; limit: number; offset: number; items: Opportunity[]; disclaimer: string };
export type OpportunityRefresh = IntelEnvelope & { chain: string; status: string; reason: string | null; candidates: Opportunity[]; ingested_wallets: number; events_considered: number };

export type VerifyResult = IntelEnvelope & {
  tx_id: string; status: "checked" | "could_not_run"; outcome: string | null; label?: string;
  note?: string; reason?: string; independent_providers?: number;
};
export type WalletVerify = IntelEnvelope & { requested: number; checked: number; summary: Record<string, number>; items: VerifyResult[] };

export type IntelStatus = IntelEnvelope & {
  verification: { stored_transactions: number; checked: number; corroborated: number; conflicted: number; invalidated: number; unverified: number; provider_observations: number };
  analysis_runs: number; analysed_wallets: number; anomalies: number; findings: number; opportunity_candidates: number;
};

// ---------------------------------------------------------------- Stage 4: provider intelligence

export type CapabilityStatus = "supported" | "unsupported" | "inconclusive" | "not_tested";
export type Connectivity =
  | "reachable" | "network_blocked" | "authentication_required" | "unauthorized" | "rate_limited"
  | "timeout" | "tls_error" | "provider_error" | "invalid_response" | "wrong_network" | "not_tested";

export type CapabilityObservation = {
  provider_id: string; chain: string; capability: string; method: string | null;
  status: CapabilityStatus; connectivity: Connectivity; explanation: string; validation: string;
  failure_kind: string | null; environment_restricted: boolean; http_status: number | null;
  rpc_error_code: number | null; latency_ms: number | null; response_bytes: number | null;
  reference: Record<string, unknown> | null; observed_at: string; run_id?: number;
};

export type CapabilityDef = {
  id: string; label: string; method: string | null; description: string;
  requires: string | null; derived_from: string | null;
};

export type Reliability = {
  provider_id: string; method: string;
  state: "unknown" | "insufficient_data" | "observed_reliable" | "observed_degraded" | "observed_unreliable";
  sample_size: number; environment_blocked: number; runs: number; successes: number; failures: number;
  success_rate: number | null; rate_limit_events: number; timeouts: number; invalid_responses: number;
  provider_errors: number; unauthorized: number;
  latency: { samples: number; median_ms: number | null; p95_ms: number | null };
  last_success_at: string | null; last_failure_at: string | null;
  window: { start: string | null; end: string | null; first_observation: string | null; last_observation: string | null };
  rules: Record<string, number>; limitations: string[];
};

export type HistoricalCoverage = {
  label: string; archive: string; note: string; sample: Record<string, unknown> | null; observed_at: string | null;
};

export type ConsistencyCheck = {
  chain: string; comparison: string; provider_a: string; provider_b: string;
  infrastructure_a: string | null; infrastructure_b: string | null; independent: boolean;
  reference: string | null; value_a: string | null; value_b: string | null;
  outcome: "consistent" | "conflict" | "inconclusive"; note: string; checked_at: string;
};

export type ProviderProfile = {
  id: string; name: string; operator: string; kind: string; chain: string; network: string | null;
  infrastructure: string | null; access: string; authentication_required: boolean;
  endpoint_reference: string | null; enabled: boolean; configured: boolean; configuration_note: string;
  adapter_available: boolean; lifecycle: string; probe_eligible: boolean; probe_ineligible_reason: string | null;
  connectivity: Connectivity; environment_restricted: boolean; environment_note: string | null;
  last_run: { run_id: string; finished_at: string | null; connectivity: string; requests_used: number; stop_reason: string | null } | null;
  last_probe_at: string | null; last_successful_probe_at: string | null;
  last_error: { capability: string; connectivity: string; failure_kind: string | null; explanation: string; observed_at: string } | null;
  coverage: Record<CapabilityStatus | "total", number> | null;
  historical_coverage: HistoricalCoverage | null;
  reliability_state: Reliability["state"] | null;
  advertised_methods: string[];
  documented: { rate_limit: string; archive: string; max_log_block_range: number | null; client_rps: number | null;
    client_rps_note: string; basis: string; checked: string | null; sources: string[]; docs_url: string; note: string };
};

export type ProviderProfileDetail = ProviderProfile & IntelEnvelopeLite & {
  capabilities: (CapabilityDef & { observation: CapabilityObservation | null })[];
  reliability: Reliability | null;
  consistency_checks: ConsistencyCheck[];
};

export type IntelEnvelopeLite = { data_origin: string };

export type ProviderProfiles = IntelEnvelopeLite & {
  items: ProviderProfile[]; generated_at: string;
  last_environment_block: { provider_id: string; failure_kind: string | null; observed_at: string } | null;
};

export type ProbeBudget = {
  max_calls_per_provider: number; max_calls_per_run: number; max_run_seconds: number;
  max_concurrent_providers: number; request_timeout_s: number; retries: number;
  max_response_bytes: number; min_interval_s: number;
};

export type ProbePreview = IntelEnvelopeLite & {
  budget: ProbeBudget; max_requests: number; max_duration_s: number;
  providers: { provider_id: string; chain: string; infrastructure: string | null; authentication_required: boolean;
    planned: { capability: string; method: string | null; derived: string[] }[]; over_budget: string[]; max_requests: number }[];
  ineligible: { provider_id: string; reason: string }[];
  known_network_restriction: { provider_id: string; failure_kind: string | null; observed_at: string } | null;
  network_note: string | null; notes: string[];
};

export type ProbeRun = IntelEnvelopeLite & {
  run_id: string; started_at: string; finished_at: string | null; mode: string;
  providers: string[]; capabilities: string[] | null; budget: ProbeBudget;
  requests_used: number; requests_skipped: number; duration_ms: number | null;
  status: "running" | "completed" | "partial" | "failed";
  summary: { providers: Record<string, { chain: string; connectivity: string; requests_used: number; stop_reason: string | null;
    statuses: Record<string, number>; environment_restricted: boolean }>; rate_limit_events: number; statuses: Record<string, number> } | null;
  failure_summary: string | null;
  observations?: CapabilityObservation[];
  consistency_checks?: ConsistencyCheck[];
};

export type ProbeRunPage = IntelEnvelopeLite & { total: number; limit: number; offset: number; items: ProbeRun[] };

// ---------------------------------------------------------------- Stage 5: ML classification + AI research

export type LabelStatusML = "high_confidence" | "moderate_confidence" | "low_confidence" | "rule_based" | "insufficient_evidence";

export type LabelResult = {
  label: string; status: LabelStatusML; confidence: number | null; source: string;
  model_status: string | null; calibrated: boolean | null; explanation: string;
  evidence: { type: string; ref: string; note?: string }[];
  supporting_features: { feature: string; importance: number; value: number | null; availability: string }[];
  caveat: string | null;
};

export type ModelRef = { name: string; version: string; feature_version: string; status: string; data_kind: string; dataset_version?: string | null };

export type Classification = {
  classification_id: string; wallet_address: string; chain: string; classification_timestamp: string; as_of: string;
  status: "classified" | "classified_with_limitations" | "insufficient_evidence";
  taxonomy_version: string; feature_version: string; feature_digest: string;
  rules: ModelRef; model: ModelRef | null; account_type: LabelResult; behavioural_roles: LabelResult[];
  not_assigned: { label: string; score: number }[];
  contradictions: { between: string[]; note: string }[];
  anomaly: { status: string; score?: number; training_percentile?: number | null; outlier?: boolean; note?: string; reason?: string };
  coverage: Record<string, unknown>; supporting_evidence_refs: string[]; limitations: string[]; data_origin: string;
};

export type MLModel = {
  name: string; version: string; kind: string; chain: string; status: string; feature_version: string;
  taxonomy_version: string; dataset_version: string | null; data_kind: string; artifact_sha256: string | null;
  params: Record<string, unknown>;
  labels: { modelled: string[]; skipped: Record<string, string>; summary?: Record<string, { macro_f1: number | null; weighted_f1: number | null; labels_evaluated: number }> };
  thresholds: Record<string, { high: number | null; moderate: number | null; basis: string }>;
  training_run_id: number | null; created_at: string; note: string | null;
  evaluation?: { split: string; label: string; data_kind: string; metrics: { precision: number | null; recall: number | null; f1: number | null; support: number; n: number; brier: number | null;
    at_high_threshold: { threshold: number | null; predicted: number; precision: number | null } } }[];
};

export type TrainingRun = { training_run_id: number; model_name: string; chain: string; started_at: string; status: string; data_kind: string; message: string | null };

export type ResearchClaim = {
  claim_key: string; specialist: string; kind: string; status: string; statement: string;
  confidence: string | null; evidence: { type: string; ref: string }[]; contradicts: string[];
};

export type ResearchRun = {
  run_id: string; parent_run_id: string | null; chain: string; address: string; question: string;
  request: { focus: string[]; use_llm: boolean }; state: string;
  progress: { step: number; of: number; tool: string } | null;
  budget: Record<string, number>; usage: { tool_calls: number; model_calls: number } | null;
  data_origin: string; cancel_requested: boolean; created_at: string; finished_at: string | null;
  error: string | null; limitations: string[];
  plan?: { focus: string[]; steps: { seq: number; specialist: string; tool: string }[]; skipped_over_budget: unknown[] } | null;
  tool_calls?: { seq: number; specialist: string; tool: string; status: string; output_bytes: number | null; truncated: boolean; duration_ms: number | null }[];
  claims?: ResearchClaim[];
  model_usage?: { provider: string; model: string | null; status: string; prompt_bytes: number; output_bytes: number | null; error: string | null }[];
};

export type ResearchPreview = {
  request: { chain: string; address: string; question: string; focus: string[] };
  plan: { focus: string[]; steps: { seq: number; specialist: string; tool: string }[]; skipped_over_budget: unknown[]; synthesis: string };
  budget: Record<string, number>;
  llm: { provider: string; model: string | null; available: boolean; reason: string };
};

export type ResearchReport = {
  report: {
    executive_summary: string; summary_source: string; question: string;
    subject: { chain: string; address: string };
    classification: {
      account_type: LabelResult | null; behavioural_roles: LabelResult[]; model: ModelRef | null; status: string | null;
      // report_version >= 1.1.0 only; absent on older reports (shown as "not recorded")
      rules?: ModelRef | null; classification_id?: string | null; feature_version?: string | null;
      feature_digest?: string | null; taxonomy_version?: string | null; as_of?: string | null;
    };
    report_version?: string; plan?: { focus: string[]; steps: number } | null;
    llm?: { provider?: string; model?: string | null } | null;
    sections: Record<string, ResearchClaim[]>; contradictions: ResearchClaim[];
    claim_status_counts: Record<string, number>; next_steps: string[]; limitations: string[];
    legend: Record<string, string>; disclaimer: string; evidence_references: string[]; truncated?: boolean;
  };
  markdown: string; bytes: number;
};

export type ResearchConfig = {
  provider: { name: string; model: string | null; available: boolean; reason: string };
  configured: Record<string, string | null>; how_to_configure: string; budget: Record<string, number>;
  focus_areas: string[]; tools: { name: string; description: string; specialists: string[] }[];
};

/** GET /wallets/{chain}/{address}/status (ADR-031). null = not stored, never 0. */
export type WalletStatus = {
  chain: string;
  address: string;
  stored: boolean;
  transaction_count: number | null;
  transfer_count: number | null;
  first_observed_at: string | null;
  last_observed_at: string | null;
  last_ingested_at: string | null;
  data_origin: "live" | "offline_fixture";
  classifications: number;
  research_runs: number;
  watchlists: { id: number; name: string }[];
  investigations: { id: number; title: string; status: string }[];
};

export type LabelStatus = "verified" | "corroborated" | "analyst_reviewed" | "inferred" | "weak" | "unknown";
export type LabelInput = {
  chain: string;
  address: string;
  label: string;
  value: boolean;
  status: LabelStatus;
  source: string;
  source_ref: string | null;
  observed_at: string;
  note: string | null;
};
export type LabelRow = LabelInput & { id: number; data_kind: string; created_at: string; dimension: string; latest_review: string | null };
export type LabelPage = {
  items: LabelRow[];
  total: number;
  limit: number;
  offset: number;
  counts: {
    total: number;
    by_kind_and_status: Record<string, number>;
    /** distinct real wallets per chain whose labels can train a model */
    trainable_wallets: Record<string, number>;
    min_labelled_wallets: number;
  };
};
export type ReviewInput = { decision: "accepted" | "rejected" | "needs_evidence"; reviewer: string; note: string | null };
export type JsonObject = Record<string, unknown>;

export type CaseResearchLink = {
  run_id: string; state: string; question: string; chain: string; address: string;
  created_at: string; note: string | null; attached_at: string;
};

export type TaxonomyLabel = { id: string; dimension: string; chains: string[]; description: string; rule_detectable: boolean; sensitive: boolean };

// ---- authentication (bip/api/routes/auth.py)
export type AuthUserPublic = {
  id: number;
  username: string;
  role: "viewer" | "analyst" | "admin";
  enabled: boolean;
  created_at: string;
  last_login_at: string | null;
};
export type AuthStatus = {
  mode: "disabled" | "required";
  setup_required?: boolean;
  authenticated?: boolean;
  user: AuthUserPublic | null;
  /** Not sent by the current backend; read from /auth/me when missing. */
  csrf_token?: string | null;
};
export type AuthMe = { mode: "disabled" | "required"; user: AuthUserPublic | null; csrf_token: string | null };
export type LoginResult = { user: AuthUserPublic; csrf_token: string; expires_at: string };

// ---- discovery, signals, alerts, collectors, attribution and system health
// Shapes follow bip/discovery/service.py (_signal_core), bip/entities/labels.py,
// bip/ingest/collector.py, bip/ingest/solana_collector.py and bip/ops/health.py. The backend
// returns plain dicts, so everything the UI cannot rely on is typed loosely and read defensively.

/** Added by every discovery envelope. */
export type DiscoveryEnvelope = { data_origin: DataOrigin; discovery_version: string };

export type Severity = "low" | "medium" | "high";
export type SignalStatus = "open" | "dismissed" | "promoted" | "invalidated" | "expired";

export type ScoreComponent = { name: string; value: number; weight: number; contribution: number; note: string };

export type SignalExplanation = {
  statement?: string;
  /** values may be numbers, strings or nested objects */
  observed?: Record<string, unknown>;
  baseline?: Record<string, unknown>;
  method?: string;
  caveat?: string;
  not_claimed?: string;
  score_components?: ScoreComponent[];
  scoring?: string;
  [extra: string]: unknown;
};

export type SignalEvidenceRef = { kind: string; chain: string; ref: string };

export type SignalCoverage = {
  detector?: string;
  version?: string;
  coverage?: string;
  limitations?: string;
  refresh?: string;
  cost?: string;
  rows_scanned?: number;
  row_cap_reached?: boolean;
  baseline_window_days?: number;
  lookback_hours?: number;
  evidence_finality?: { finalized: number; total: number };
  provisional_evidence?: boolean;
  [extra: string]: unknown;
};

export type LabelEvidence = {
  kind: "url" | "transaction" | "signal" | "note";
  ref: string;
  description?: string;
  added_by?: string;
  verified_stored?: boolean;
};

export type ApprovedLabel = {
  name: string;
  category: string;
  label_id: number;
  reviewed_by: string | null;
  reviewed_at: string | null;
  evidence: LabelEvidence[];
};

export type SignalAttribution = {
  /** keyed by reference (address); empty means unattributed, not "not an exchange" */
  labels: Record<string, ApprovedLabel[]>;
  note: string;
};

export type Signal = {
  id: number;
  key: string;
  detector: { id: string; version: string };
  family: string;
  chain: string;
  subject: { kind: string; ref: string };
  title: string;
  severity: Severity;
  confidence: number;
  score: number;
  status: SignalStatus;
  explanation: SignalExplanation;
  evidence: SignalEvidenceRef[];
  coverage: SignalCoverage;
  observed_at: string | null;
  first_seen_at: string | null;
  last_seen_at: string | null;
  occurrences: number;
  expires_at: string | null;
  status_note: string | null;
  /** "watchlist:<id>" or "investigation:<id>" */
  promoted_to: string | null;
  attribution: SignalAttribution;
  /** analyst review state, independent of the system status */
  review_state: ReviewState;
};

export type ReviewState =
  | "new"
  | "pending_review"
  | "investigating"
  | "monitoring"
  | "confirmed"
  | "rejected"
  | "duplicate"
  | "insufficient_evidence"
  | "archived";
export type ReviewTarget = Exclude<ReviewState, "new">;
export type ReasonCode =
  | "evidence_sufficient"
  | "evidence_insufficient"
  | "evidence_contradicted"
  | "needs_more_data"
  | "false_positive"
  | "duplicate"
  | "known_entity"
  | "out_of_scope"
  | "dismissed"
  | "promoted_to_watchlist"
  | "promoted_to_investigation"
  | "reopened"
  | "dispute_resolved"
  | "state_renamed"
  | "other";

export type ReviewDecision = {
  id: number;
  from_state: ReviewState;
  to_state: ReviewState;
  reason_code: ReasonCode;
  note: string | null;
  actor: string;
  decided_at: string;
  duplicate_of?: number | null;
  correction?: string | null;
  wallet_label?: string | null;
  definitions_version?: string | null;
};

/** Whether a candidate's human review is a usable training label (never a verified fact). */
export type GroundTruth = {
  label: 0 | 1 | null;
  quality: "unlabelled" | "human_review" | "human_consensus" | "dispute_resolved" | "disputed";
  eligible: boolean;
  excluded_because: string | null;
  reviewers: string[];
  definitions_version: string;
};

export type SignalReviewInput = {
  state: ReviewTarget;
  reason_code: ReasonCode;
  note?: string;
  duplicate_of?: number;
  correction?: string;
  wallet_label?: string;
};
export type ReviewResult = { signal_id: number; review_state: ReviewState; history: ReviewDecision[]; ground_truth?: GroundTruth };
export type DecisionList = { signal_id: number; review_state: ReviewState; items: ReviewDecision[]; ground_truth?: GroundTruth };

export type RankingFeatureNote = { feature: string; robust_z?: number; contribution?: number };
export type RankingExplanation = {
  signal_id: number;
  available: boolean;
  /** a ranking is a statistical signal, never an observation or a verdict */
  evidence_class?: "statistical_signal";
  reason?: string;
  feature_version?: string;
  observed_at?: string;
  features?: Record<string, number>;
  graph_features?: Record<string, number | null>;
  rule_score?: { value: number; kind: string };
  anomaly?: { value: number | null; kind: string; most_unusual: RankingFeatureNote[]; note: string | null };
  supervised?: { status: "not_ready" | "available"; probability?: number; largest_contributions?: RankingFeatureNote[]; model_run?: number };
  authority?: string;
};
export type RankingGateChain = { positive: number; negative: number; needed_per_class: number; supervised_ready: boolean };
export type RankingScorer = {
  kind: string;
  status: string;
  reason?: string;
  n?: number;
  positives?: number;
  threshold?: number;
  precision?: number | null;
  recall?: number | null;
  f1?: number | null;
  pr_auc?: number | null;
  precision_at_10?: number | null;
  precision_at_25?: number | null;
  brier?: number | null;
  false_positives?: number;
  per_chain?: Record<string, { n: number; precision: number | null; recall: number | null; f1: number | null; pr_auc: number | null; false_positives: number }>;
};
export type RankingRunSummary = {
  id: number;
  created_at: string;
  actor: string;
  status: "completed" | "not_ready";
  feature_version: string;
  ranker_version: string;
  dataset_hash: string;
  window_from: string | null;
  window_to: string | null;
  labelled: number | null;
  label_counts: Record<string, { positive: number; negative: number }> | null;
};
export type RankingRun = RankingRunSummary & {
  reason?: string;
  scorers?: Record<string, RankingScorer>;
  split?: Record<string, unknown>;
  limitations?: string[];
  drift?: Record<string, unknown>;
  experimental?: boolean;
};
export type RankingStatus = {
  feature_version: string;
  ranker_version: string;
  snapshots: number;
  labels: Record<string, { positive: number; negative: number }>;
  labels_excluded_because: string | null;
  gate: { needed_per_class: number; chains: Record<string, RankingGateChain> };
  supervised: "ready" | "not_ready";
  scorers: string[];
  last_run: RankingRunSummary | null;
  authority: string;
};

export type SignalDetail = Signal & DiscoveryEnvelope & { decisions?: ReviewDecision[]; ground_truth?: GroundTruth };

export type SignalPage = DiscoveryEnvelope & { total: number; limit: number; offset: number; items: Signal[] };

export type Freshness = {
  /** live detector passes only; historical (as-of) and expansion runs never refresh it */
  basis?: string;
  last_run_at: string | null;
  last_run_status: string | null;
  age_seconds: number | null;
  stale: boolean;
  last_historical_run_at?: string | null;
  last_historical_as_of?: string | null;
  last_expansion_run_at?: string | null;
};

export type DiscoveryFeed = SignalPage & { freshness: Freshness; scope: string };

export type SignalQuery = {
  status?: SignalStatus;
  review_state?: ReviewState;
  family?: string;
  chain?: string;
  severity?: Severity;
  detector?: string;
  subject?: string;
  min_score?: number;
  sort?: "score" | "recent";
  limit?: number;
  offset?: number;
};

export type PromoteInput =
  | { target: "watchlist"; watchlist_id: number; note?: string | null }
  | { target: "investigation"; investigation_id: number; note?: string | null };

export type Detector = {
  id: string;
  version: string;
  family: string;
  title: string;
  method: string;
  data_required: string;
  coverage: string;
  limitations: string;
  refresh: string;
  cost: string;
  confidence_cap: number;
  chains: string[];
};

export type DetectorCatalogue = DiscoveryEnvelope & { detectors: Detector[] };

export type Alert = {
  id: number;
  rule_id: number;
  signal_id: number;
  severity: Severity;
  title: string;
  created_at: string | null;
  read_at: string | null;
  delivery: string;
};

export type AlertPage = DiscoveryEnvelope & { total: number; unread: number; limit: number; offset: number; items: Alert[] };

export type AlertRule = {
  id: number;
  name: string;
  enabled: boolean;
  min_severity: Severity;
  min_score: number;
  families: string[];
  chains: string[];
  created_at: string | null;
};

export type AlertRuleInput = {
  name: string;
  min_severity: Severity;
  min_score: number;
  families: string[];
  chains: string[];
  enabled: boolean;
};

export type AlertChannels = DiscoveryEnvelope & { available: string[]; unavailable: Record<string, string> };

/** Ethereum and Solana manifests share these keys; every other counter is chain specific. */
export type CollectorManifest = {
  status: "succeeded" | "partial" | "blocked" | "failed" | string;
  message: string;
  started_at?: string;
  finished_at?: string;
  rpc_calls?: number;
  providers?: string[];
  finalized_head?: number | null;
  lag_slots?: number | null;
  first_block?: number | null;
  last_block?: number | null;
  first_slot?: number | null;
  last_slot?: number | null;
  not_covered?: string[];
  gap_recorded?: CoverageGapRange | null;
  [counter: string]: unknown;
};

/** A range the collector did not read. Solana reports slots; Ethereum may report blocks. */
export type CoverageGapRange = {
  from_slot?: number;
  to_slot?: number;
  from_block?: number;
  to_block?: number;
  reason: string;
  at?: string;
};

export type CollectorStatus = DiscoveryEnvelope & {
  version: string;
  chain: "ethereum" | "solana";
  last_run: CollectorManifest | null;
  /** limits differ per chain (Ethereum has no run_deadline_s) */
  limits: Record<string, number>;
  not_covered: string[];
  last_block_scanned?: number | null;
  last_slot_scanned?: number | null;
  coverage_gaps?: CoverageGapRange[];
  recognised_programs?: { program_id: string; name: string; source_url: string; verified_at: string }[];
};

export type EntityKind = "wallet" | "contract" | "token" | "pool" | "program";
export type LabelCategory = "exchange" | "protocol" | "bridge" | "market_maker" | "treasury" | "team" | "other";
export type EntityLabelStatus = "proposed" | "approved" | "rejected";

export type EntityLabel = {
  id: number;
  chain: string;
  ref: string;
  entity_kind: EntityKind;
  category: LabelCategory;
  name: string;
  status: EntityLabelStatus;
  /** "analyst" or "ai" */
  source: string;
  proposed_by: string;
  evidence: LabelEvidence[];
  note: string | null;
  reviewed_by: string | null;
  review_note: string | null;
  created_at: string | null;
  reviewed_at: string | null;
};

/** No limit/offset and no data_origin in this response. */
export type DiscoveryRunResult = {
  data_origin?: DataOrigin;
  run_id: number;
  status: string;
  chains: string[];
  detectors: Record<string, { created: number; merged: number; refreshed?: number; suppressed?: number }>;
  errors: string[];
  expired: number;
  alerts_created: number;
};

export type EntityLabelPage = {
  total: number;
  items: EntityLabel[];
  scope: string;
  data_origin?: DataOrigin;
};

export type EvidenceInput = { kind: LabelEvidence["kind"]; ref: string; description?: string };

export type LabelProposal = {
  chain: string;
  ref: string;
  entity_kind: EntityKind;
  category: LabelCategory;
  name: string;
  evidence: EvidenceInput[];
  note?: string | null;
};

export type LabelReviewInput = { decision: "approve" | "reject"; note: string; evidence: EvidenceInput[] };

export type SystemWarning = { code: string; message: string };

export type SystemJob = {
  job: string;
  description: string;
  interval_seconds: number;
  contacts_providers: boolean;
  running: boolean;
  consecutive_failures: number;
  next_due: string;
  last_run: { status: string; started_at: string; finished_at: string | null; detail: string | null } | null;
};

export type SystemBackup = { name: string; size_bytes: number; created_at: string };

export type SystemHealth = {
  data_origin?: DataOrigin;
  status: "ok" | "degraded" | "critical";
  version: string;
  environment: string;
  time: string;
  uptime_seconds: number;
  warnings: SystemWarning[];
  database: {
    status: "ok" | "unavailable";
    schema_version: number | null;
    size_bytes: number;
    wal_bytes: number;
    journal_mode: string;
    busy_timeout_ms: number;
  };
  /** either the measured figures or { writes: "unknown", error } when the disk cannot be measured */
  disk: {
    writes: "allowed" | "refused" | "unknown";
    reasons?: string[];
    error?: string;
    total_bytes?: number;
    free_bytes?: number;
    free_ratio?: number;
    bip_used_bytes?: number;
    max_data_bytes?: number;
    min_free_bytes?: number;
  };
  process: { rss_bytes: number | null; threads: number; open_files: number | null };
  ingestion: {
    recent_runs: { id: number; chain: string; status: string; started_at: string | null; rpc_calls: number; error_count: number }[];
    failed_runs_24h: number;
    errors_24h: { code: string; count: number }[];
  };
  discovery: {
    last_run: { id: number; status: string; started_at: string | null; finished_at: string | null } | null;
    open_signals: number;
    unread_alerts: number;
  };
  providers: {
    total: number;
    rpc_providers: number;
    configured: number;
    adapters_available: number;
    healthy: number;
    degraded: number;
    unavailable: number;
    untested: number;
    disabled: number;
  };
  workers: { enabled: boolean; running: boolean; jobs: SystemJob[] };
  backups: { enabled: boolean; count: number; latest: SystemBackup | null };
};

export type BackupCreated = SystemBackup & { pruned: unknown };


// ---- intelligence memory, review decisions and expansion (Stage 3). Loosely typed where the API returns plain dicts.

export type EvidenceClass = "observed" | "statistical" | "heuristic" | "hypothesis" | "reviewed";
export type Fact = {
  id: number;
  key: string;
  value: Record<string, unknown>;
  evidence_class: EvidenceClass;
  change: "new" | "changed" | "contradiction" | "invalidated";
  status: "current" | "superseded" | "invalidated" | "outdated";
  source: string | null;
  source_tx: string | null;
  observed_at: string | null;
  recorded_at: string | null;
  confirmed_at: string | null;
  confirmations: number;
  supersedes_id: number | null;
};

export type MemoryEntity = {
  chain: string;
  ref: string;
  kind: "wallet" | "contract" | "token" | "pool" | "program";
  first_seen_at: string | null;
  last_seen_at: string | null;
  updated_at: string | null;
  current_facts: Fact[];
  contradictions: Fact[];
  history: Fact[];
};

export type MemoryCounterparty = { ref: string; out: number; in: number; first_at: string | null; last_at: string | null };

export type RelationshipItem = {
  id?: number;
  kind?: string;
  /** the API nests the endpoints; flat source_ref/target_ref are accepted too */
  source?: { kind?: string; ref?: string };
  target?: { kind?: string; ref?: string };
  source_ref?: string;
  target_ref?: string;
  basis?: string;
  confidence?: number;
  status?: string;
  /** supporting transactions: [{kind: "transaction", chain, ref}] */
  evidence?: unknown;
  [extra: string]: unknown;
};

export type MemoryCandidate = {
  id: number;
  title: string;
  detector_id: string;
  score: number;
  status: SignalStatus;
  review_state: ReviewState;
};

export type MemoryProfile = {
  chain: string;
  ref: string;
  in_memory: boolean;
  entity: MemoryEntity | null;
  counterparties: MemoryCounterparty[];
  relationships: { items: RelationshipItem[]; total?: number; scope?: string; [extra: string]: unknown };
  candidates: MemoryCandidate[];
  data_origin: DataOrigin;
  note: string;
};

export type MemoryRefresh = {
  chain: string;
  rows_read: Record<string, number>;
  entities_touched: number;
  facts_new: number;
  facts_changed: number;
  facts_confirmed: number;
  contradictions: number;
  facts_outdated: number;
  truncated_sources: string[];
  source: string;
  finished_at: string;
};

export type ExpansionPolicyId = "shared_neighbourhood" | "deployer_network";
export type ExpansionPolicy = { id: string; objective: string; seeds: string; stopping: string };
export type ExpansionBudgets = {
  max_depth: number;
  max_entities: number;
  max_relationship_rows: number;
  max_seeds: number;
  cooldown_days: number;
};

export type DiscoveryRunSummary = {
  policy?: { id: string; objective?: string; seeds?: string };
  seeds_used?: number;
  entities_examined?: number;
  relationship_rows_read?: number;
  truncated?: string[];
  detectors?: Record<string, { created?: number; merged?: number; [extra: string]: unknown }>;
  [extra: string]: unknown;
};
export type DiscoveryRunRecord = {
  id: number;
  chain: string | null;
  status: string;
  started_at: string | null;
  finished_at: string | null;
  summary: DiscoveryRunSummary | null;
};
export type DiscoveryRunList = DiscoveryEnvelope & { items: DiscoveryRunRecord[] };
export type ExpansionOverview = DiscoveryEnvelope & {
  policies: ExpansionPolicy[];
  budgets: ExpansionBudgets;
  scheduled: boolean;
  source: string;
  runs: DiscoveryRunRecord[];
};
export type ExpansionResult = DiscoveryRunSummary & { run_id?: number; status?: string };
export type MemorySearch = {
  items: { chain: string; ref: string; kind: string; first_seen_at: string | null; last_seen_at: string | null }[];
  last_refresh: Record<string, unknown> | null;
  data_origin: DataOrigin;
};

// Strategies: heuristics over the retrieved dataset, always hypotheses (CLAUDE.md §2.12)
type StrategyEvidence = { provenance: string; evidence_class: "hypothesis"; limitations: string[] };

export type WalletClassification = StrategyEvidence & {
  address: string;
  primary_strategy: string;
  confidence: number;
  strategies: Record<string, number>;
  metrics: {
    transactions_observed: number;
    transfers_observed: number;
    unique_assets: number;
  };
  reason?: string;
};

export type CopyTraderSignal = StrategyEvidence & {
  target_address: string;
  score: number;
  signals: { type: string; value: number; description: string }[];
  lead: "no_activity" | "low_activity" | "research_lead";
};

export type MemeMomentum = StrategyEvidence & {
  momentum_score: number;
  first_transfers: { asset: string | null; time: string | null; direction: string }[];
  tokens_involved: string[];
};

export type DevTracker = StrategyEvidence & {
  deployer_address: string;
  deployments_count: number;
  deployments: string[];
  unconfirmed_creations: number;
  funder: string | null;
  funder_basis: string | null;
  /** Not checked by BIP: always null, and named in not_checked. */
  github_linked: boolean | null;
  upgrade_authority_held: boolean | null;
  not_checked: string[];
};

// Investigation workbench (cases)
export type CaseType =
  | "rugpull" | "hack_tracking" | "cluster" | "insider" | "ecosystem" | "sanctions_aml"
  | "mev_sandwich" | "flash_loan" | "nft_wash_trading" | "pump_dump" | "phishing_tracking";
export type CaseStatus = "open" | "in_review" | "closed" | "archived";
export type EvidenceKind = "verified_observation" | "statistical_signal" | "hypothesis";
export type HypothesisStatus = "open" | "supported" | "refuted" | "inconclusive";
export type LeadStatus = "new" | "investigating" | "resolved" | "dismissed";

export type Case = {
  id: number; title: string; case_type: CaseType; status: CaseStatus; chain: string | null;
  summary: string | null; template_version: string; created_by: string;
  created_at: string; updated_at: string; closed_at: string | null;
};
export type CaseEvidence = {
  id: number; case_id: number; kind: EvidenceKind; chain: string | null; subject_type: string;
  subject_ref: string; description: string; payload_json: string | null; source_kind: string;
  provider_id: string | null; source_ref: string | null; raw_ref: string | null;
  collected_at: string; created_at: string;
};
export type CaseHypothesis = {
  id: number; case_id: number; statement: string; status: HypothesisStatus;
  confidence: number | null; evidence_ids: number[]; created_by: string;
  created_at: string; updated_at: string;
};
export type CaseLead = {
  id: number; case_id: number; title: string; status: LeadStatus; priority: number;
  subject_type: string | null; subject_ref: string | null; rationale: string | null;
  source_evidence_id: number | null; created_at: string; updated_at: string;
};
export type CaseTemplate = {
  case_type: CaseType; name: string; description: string; version: string;
  required_evidence: string[]; suggested_hypotheses: string[]; initial_leads: string[];
  analysis_steps: string[];
};
export type CaseDetail = {
  case: Case; evidence: CaseEvidence[]; hypotheses: CaseHypothesis[]; leads: CaseLead[];
};
export type CaseCreateBody = {
  title: string; case_type: CaseType; chain?: string | null; summary?: string | null;
};
export type CaseRunRequest = {
  case_type: CaseType; chain: string; target_type: "address" | "tx"; target: string; title?: string | null;
};
export type CaseRunResult = {
  case: Case; template: CaseTemplate; target_type: string; target: string;
  analysis_run_id: number | null; evidence: CaseEvidence[]; hypotheses: CaseHypothesis[];
  leads: CaseLead[]; coverage_gaps: string[]; required_evidence_unconfirmed: string[]; note: string;
};
export type EvidenceCreateBody = {
  kind: EvidenceKind; chain?: string | null; subject_type: string; subject_ref: string;
  description: string; source_kind: string; source_ref?: string | null; collected_at: string;
};

// ---- Human-in-the-loop curation
export type CurationDecision = "accepted" | "rejected" | "needs_evidence";
export type CurationQueueItem = {
  classification_id: string;
  chain: string;
  address: string;
  label: string;
  status: string;
  confidence: number;
  source: string;
  model_status: string | null;
  uncertainty: number;
  contradicted: boolean;
  reason: string;
  explanation: string;
  as_of: string;
};
export type CurationQueue = { items: CurationQueueItem[]; total: number; note: string };
export type CurationFeedback = {
  id: number;
  target_type: "classification_label" | "pattern_match";
  target_key: string;
  label: string;
  chain: string | null;
  address: string | null;
  decision: CurationDecision;
  reviewer: string;
  note: string | null;
  model_ref: string | null;
  model_confidence: number | null;
  training_label_id: number | null;
  created_at: string;
  snapshot: Record<string, unknown>;
};
export type CurationStats = {
  total: number;
  by_decision: Partial<Record<CurationDecision, number>>;
  per_label: {
    target_type: string; label: string; accepted: number; rejected: number;
    needs_evidence: number; judged: number; agreement_rate: number | null;
  }[];
  note: string;
};
export type CurationFeedbackBody = {
  target_type: "classification_label" | "pattern_match";
  target_key: string;
  label?: string;
  decision: CurationDecision;
  reviewer: string;
  note?: string;
};

// Setup (ADR-056): secrets are write-only; the server never returns their values.
export type SetupSecret = {
  name: string;
  group: string;
  label: string;
  help: string;
  applies: "immediately" | "after_restart";
  provider_id: string | null;
  chains: string[];
  access: string | null;
  docs_url: string | null;
  terms_url: string | null;
  checkable: boolean;
  check_path: string | null;
  requires_subscription: boolean;
  set: boolean;
  source: "environment" | "setup" | null;
  updated_at: string | null;
  updated_by: string | null;
};
export type SetupValue = boolean | number | string | string[] | null;
export type SetupSetting = {
  key: string;
  group: string;
  label: string;
  help: string;
  kind: "bool" | "int" | "text" | "choice" | "list";
  choices: string[];
  contacts_providers: boolean;
  /** The value the running API uses now. */
  value: SetupValue;
  /** The value saved on the setup page (applies after a restart), or null. */
  stored: SetupValue;
  source: "environment" | "setup" | "default";
  updated_at: string | null;
  updated_by: string | null;
};
export type SetupOverview = {
  secrets: SetupSecret[];
  settings: SetupSetting[];
  restart: { available: boolean; pending: string[] };
  startup: { overrides_error: string | null; ignored_keys: string[]; overridden_by_environment: string[] };
};

// Continuous retraining (read-only status)
export type ContinuousMetrics = { macro_pr_auc: number | null; brier: number | null; labels: string[]; n: number };
export type ContinuousDecision = {
  decision: "promoted" | "rejected" | "skipped" | "evaluated" | string;
  reason?: string | null;
  time?: string;
  challenger?: ContinuousMetrics | null;
  champion?: ContinuousMetrics | null;
};
export type ContinuousStatus = {
  enabled: boolean;
  interval_hours: number;
  min_new_examples: number;
  promotion_brier_tolerance: number;
  evidence_class: "statistical_signal";
  items: { kind: string; chain: string; last_decision: ContinuousDecision | null; examples_at_last_decision: number | null; error: string | null }[];
};

// Web feeds (roadmap Stage 14, part)
export type WebFeedState = { url: string; last_fetch_at: string | null; last_outcome: string | null; last_error: string | null; items_stored: number };
export type WebFeeds = { items: WebFeedState[]; contact_set: boolean };
export type WebFeedItem = {
  id: number; feed_url: string; guid: string | null; title: string | null; link: string | null; published: string | null;
  author: string | null; request_id: string; content_sha256: string; fetched_at: string; evidence_class: "verified_observation";
};
export type WebItems = { items: WebFeedItem[]; total: number; limit: number; offset: number };
export type WebRefresh = { feeds: { url: string; outcome: string; new_items: number; error: string | null }[] };

// Silver lake (exported from the database)
export type LakeTable = { table: string; files: number; rows: number; bytes: number; bytes_per_row: number | null; verified: boolean; problems: number; leftovers: number };
export type LakeStatus = { available: boolean; missing: string[]; export_enabled: boolean; cursors: Record<string, number>; data_origin: string; tables: LakeTable[] };
export type LakeExport = { datasets: { dataset: string; rows: number; files: number; files_created: number; more: boolean }[] };

// Keyed REST integrations (CoinGecko, Etherscan, Dune)
type ProviderReported = { evidence_class: "verified_observation"; basis: "provider_reported" };
export type SourceStatus = {
  provider_id: string; name: string; key_set: boolean; configured: boolean; requires_subscription: boolean;
  attribution: string | null; docs_url: string; terms_url: string; rate_limit: string | null;
  requests_today: number; daily_cap: number; last_outcome: string | null; last_check_at: string | null;
};
export type SourceTest = { ok: boolean; code: string; message: string };
export type PriceRow = ProviderReported & {
  chain: string; asset: string; currency: string; price: string; provider_id: string;
  provider_updated_at: string | null; fetched_at: string; request_id: string;
};
export type Prices = { items: PriceRow[]; attribution: string | null };
export type ContractInfo = ProviderReported & {
  address: string; verified: boolean; name: string | null; compiler: string | null; license: string | null; proxy: boolean;
  implementation: string | null; creator: string | null; creation_tx: string | null; creation_block: number | null; attribution: string | null;
};
export type ExplorerTx = { tx_id: string | null; block_number: number | null; timestamp: number | null; from: string | null; to: string | null; value_wei: string | null; failed: boolean; type: string | null };
export type ExplorerTxs = ProviderReported & { items: ExplorerTx[]; kind: string; address: string; attribution: string | null };
export type SourceRecord = ProviderReported & {
  provider_id: string; kind: string; subject: string; payload: unknown; content_sha256: string; request_id: string; fetched_at: string; attribution: string | null;
};

export type BigQueryTemplate = { name: string; title: string; dataset: string };
export type BigQueryUsage = {
  month: string; bytes_processed: number; queries: number; monthly_max_bytes: number; per_query_max_bytes: number;
  bytes_left: number; max_days: number; templates: BigQueryTemplate[]; basis: string;
};
export type BigQueryEstimate = { template: string; subject: string; estimated_bytes: number; allowed: boolean; reason: string | null; bytes_left: number };
export type BigQueryResult = ProviderReported & {
  template: string; dataset: string; address: string; start: string; end: string; job_id: string | null; cache_hit: boolean | null;
  bytes_processed: number | null; bytes_billed: number | null; total_rows: number | null; complete: boolean;
  columns: string[]; rows: Record<string, unknown>[]; estimated_bytes: number; counted_bytes: number;
};

export type ClusterLink = {
  rule: string; rule_version: string; strength: "strong" | "medium" | "weak"; a: string; b: string; evidence: string[]; detail: Record<string, unknown>;
};
export type ClusterFlow = {
  source: string; target: string; source_is_cluster: boolean; target_is_cluster: boolean; asset: string | null; count: number;
  amount_raw: string | null; amount: string | null; missing_amounts: number; first_seen: string | null; last_seen: string | null;
  classes: Record<string, number>; evidence: string[]; intra_cluster: boolean;
};
export type ClusterCoverage = { transfers_scanned: number; max_rows: number; truncated: boolean; oldest: string | null; newest: string | null; wallets_ingested: number };
export type ClusterSummary = {
  id: string; size: number; basis: "statistical_signal" | "hypothesis"; rules: Record<string, number>; members_preview: string[];
  members_truncated: boolean; ingested_members: number;
};
export type ClustersOverview = {
  data_origin: DataOrigin; chain: string; version: string; movements_version: string; level: "probable" | "strong"; statement: string;
  clusters: ClusterSummary[]; clusters_total: number; clusters_truncated: boolean; flows: ClusterFlow[]; flows_truncated: boolean;
  class_totals: Record<string, number>; links_by_rule: Record<string, number>; deposit_addresses: number; deposit_hubs: number;
  excluded_addresses: number; refused_merges: { link: ClusterLink; would_be_size: number; note: string }[]; coverage: ClusterCoverage; limitations: string[];
};
export type ClusterDetail = {
  data_origin: DataOrigin; chain: string; id: string; basis: string; rules: Record<string, number>; statement: string;
  members: { address: string; account_type: string | null; ingested: boolean; counterparties: number }[];
  links: ClusterLink[]; weak_links: ClusterLink[]; flows: ClusterFlow[]; coverage: ClusterCoverage; limitations: string[];
};
export type ClusterExpand = {
  chain: string; seed: string; rpc_calls: number; candidates_skipped_already_ingested: number;
  runs: { address: string; role: string; status?: string | null; rpc_calls?: number | null; message?: string | null }[];
};

export interface WorthyWalletItem {
  chain: string;
  address: string;
  score: number;
  tier: "ELITE" | "WORTHY" | "WATCH" | "NOISE";
  qualified: boolean;
  excluded: boolean;
  exclusion_reasons: string[];
  score_breakdown: {
    early_entry_edge: number;
    win_rate_profit_factor: number;
    hold_discipline: number;
    smart_money_cooccurrence: number;
    clean_forensics_diversity: number;
  };
  metrics: {
    distinct_tokens: number;
    trade_count: number;
    total_tx_count: number;
    distinct_counterparties: number;
    win_rate: number | null;
    profit_factor: number | null;
    median_hold_seconds: number | null;
    wash_trade_ratio: number;
    max_rug_risk_score: number;
    sybil_cluster_id: number | null;
    cooccurrence_peers?: number;
    tokens: string[];
  };
  evidence: string[];
  sources: string[];
}

export interface WorthyWalletsReport {
  generated_at: string;
  chain: string;
  wallets: WorthyWalletItem[];
  excluded_wallets: WorthyWalletItem[];
  excluded_summary: Record<string, number>;
  tier_counts: Record<string, number>;
  stats: {
    total_evaluated: number;
    qualified_count: number;
    returned_count: number;
    excluded_count: number;
    sybil_wallets_detected: number;
  };
  free_feeds?: {
    enabled: boolean;
    pools_scanned: number;
    trades_seen: number;
    errors: string[];
  };
}
// Visual Connections Graph (GET /graph/connections)
export type ConnectionNode = {
  id: string; address: string; short_label: string; chain: string;
  kind: "wallet" | "entity" | "exchange" | "bot" | "token" | "contract" | string;
  entity_kind: string | null; labels: string[]; watched: boolean; tx_count: number; volume: number;
  risk_or_role: string | null; degree: number; depth: number; focus: boolean;
};
export type ConnectionEdge = {
  id: string; source: string; target: string; chain: string;
  kind: "transfer" | "funding_source" | "cluster" | "entity_member" | "token_interaction" | "co_spent" | string;
  edge_type: string; directed: boolean; weight: number; tx_count: number; total_value: number;
  evidence_count: number; confidence: number | null; basis: string | null; assets: string[]; notes: string[];
};
export type ConnectionsGraph = IntelEnvelope & {
  mode: "overview" | "focus" | "unresolved";
  focus: { id: string; chain: string; address: string } | null;
  focus_found: boolean | null;
  matches: { chain: string; address: string; matched: string }[];
  chain: string; depth: number; edge_types: string[]; min_weight: number;
  limits: { max_nodes: number; max_edges: number };
  truncation: { nodes_truncated: boolean; edges_truncated: boolean };
  counts: { nodes: number; edges: number; candidate_edges: number; watched_nodes: number; by_node_kind: Record<string, number>; by_edge_kind: Record<string, number> };
  nodes: ConnectionNode[]; edges: ConnectionEdge[]; statement: string; elapsed_ms: number;
};
export type ConnectionsQuery = {
  chain?: string; address?: string; q?: string; entity_id?: number; depth?: number;
  edge_types?: string; min_weight?: number; limit?: number; max_edges?: number;
};

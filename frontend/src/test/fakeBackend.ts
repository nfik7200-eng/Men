// In-memory stand-in for the BIP API, used only by frontend tests. Mirrors response shapes and
// key behaviours (validation errors, duplicates, 204 deletes). Never shipped to the app.
import { vi } from "vitest";

type Json = Record<string, unknown>;
const now = "2026-11-03T12:00:00.000000Z";

export function chain(id: "ethereum" | "solana", observed = false): Json {
  return {
    chain: id, family: id === "ethereum" ? "evm" : "solana", network: id === "ethereum" ? "mainnet" : "mainnet-beta",
    position_kind: id === "ethereum" ? "block" : "slot", configured: true, adapter_implemented: true,
    connected: observed, data_available: false, transactions_stored: 0, latest_stored_block: null,
    latest_stored_slot: null, last_successful_retrieval: observed ? now : null,
    latest_observation: observed
      ? { chain: id, network: "mainnet", provider_id: id === "ethereum" ? "publicnode-eth" : "solana-public", observed_at: now,
          identity: "chain id 1 (Ethereum mainnet)", head_block: id === "ethereum" ? 20000000 : null,
          head_slot: id === "solana" ? 300000000 : null, head_hash: null, head_time: null, finalized_block: null, commitment: null }
      : null,
    usable_providers: [id === "ethereum" ? "publicnode-eth" : "solana-public"],
    status_note: "Adapter and endpoint available.",
  };
}

export function provider(id: string, lifecycle = "untested"): Json {
  return {
    id, name: id, operator: "op", kind: "rpc", protocol: "evm-jsonrpc", chains: ["ethereum"], network: "mainnet",
    access: "public", lifecycle, enabled: true, adapter_available: true, configuration_status: "not_required",
    configuration_note: "Public endpoint; no credentials needed.", endpoint_host: "ethereum-rpc.publicnode.com",
    methods: ["eth_chainId", "eth_blockNumber"], archive: "unknown", max_log_block_range: null, rate_limit: "unknown",
    client_rps: 4, limitations: ["Archive depth: unknown"], docs_url: "https://example.org/docs", terms_url: "https://example.org/terms",
    sources: [], notes: null, last_check_at: null, last_success_at: lifecycle === "healthy" ? now : null,
    last_failure_at: null, consecutive_failures: 0, last_latency_ms: lifecycle === "healthy" ? 120 : null, last_outcome: null,
  };
}

export const SOL_WALLET = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA";

export const ETH_WALLET = "0x" + "aa".repeat(20);
const OTHER = "0x" + "bb".repeat(20);
const TOKEN = "0x" + "70".repeat(20);
const TX = "0x" + "b2".repeat(32);
const scope = { kind: "retrieved_dataset", statement: "Computed only from records BIP retrieved for this wallet in 1 ingestion run(s). This is not the wallet's lifetime history.",
  first_observed: now, last_observed: now, transactions: 2, transfers: 3, balance_changes: 0, truncated: false, ingestion_runs: 1, last_ingestion_at: now };
const verif = { overall: "unverified", total: 2, counts: { unverified: 2 }, corroborated_share: 0 };
const ev = { tx_id: TX, block_number: 19999995, block_time: now, provider: "publicnode-eth", verification: "unverified" };

export type IntelOptions = {
  origin?: "offline_fixture" | "stored_observations";
  finding?: boolean;
  leads?: boolean;
  /** Provider probe behaviour: "ok" (fake nodes answer) or "blocked" (environment DNS failure). */
  probe?: "ok" | "blocked";
};

const ENV_NOTE = "Live verification could not be completed because of an environment network restriction. Provider availability remains unknown.";

export function providerIntelResponse(path: string, method: string, opts: IntelOptions, state: { probed: boolean }): Json | null {
  const origin = opts.origin ?? "stored_observations";
  const blocked = opts.probe === "blocked";
  const probedOk = state.probed && !blocked;
  const obs = (cap: string, status: string, connectivity: string, explanation: string, envRestricted = false) => ({
    provider_id: "publicnode-eth", chain: "ethereum", capability: cap, method: cap === "erc721_transfer_logs" ? null : "eth_x",
    status, connectivity, explanation, validation: status === "supported" ? "passed" : "not_applicable",
    failure_kind: envRestricted ? "dns_failure" : null, environment_restricted: envRestricted, http_status: null,
    rpc_error_code: null, latency_ms: status === "supported" ? 120 : null, response_bytes: null, reference: null, observed_at: now,
  });
  const runObs = blocked
    ? [obs("chain_id", "inconclusive", "network_blocked", `DNS resolution failed. ${ENV_NOTE}`, true),
       obs("latest_block", "not_tested", "not_tested", "Not tested: the provider could not be reached from this environment.")]
    : [obs("chain_id", "supported", "reachable", "Returned chain id 1 (Ethereum mainnet)."),
       obs("historical_block", "inconclusive", "reachable", "The provider returned null for block 19900000; support is not established."),
       obs("contract_code", "not_tested", "not_tested", "Not tested: per-provider request cap of 8 reached.")];
  const profile = (id: string, chain: string, configured: boolean, auth: boolean) => ({
    id, name: id, operator: "op", kind: "rpc", chain, network: chain === "ethereum" ? "mainnet" : "mainnet-beta",
    infrastructure: id.startsWith("publicnode") ? "allnodes" : id === "infura-eth" ? "consensys" : "solana-labs",
    access: auth ? "credentials" : "public", authentication_required: auth, endpoint_reference: auth ? "BIP_PROVIDER_INFURA_ETH_URL" : "built-in public endpoint",
    enabled: true, configured, configuration_note: configured ? "Public endpoint; no credentials needed." : "Set BIP_PROVIDER_INFURA_ETH_URL to enable this provider.",
    adapter_available: true, lifecycle: "untested", probe_eligible: configured, probe_ineligible_reason: configured ? null : "requires configuration",
    connectivity: !configured ? "authentication_required" : state.probed && id === "publicnode-eth" ? (blocked ? "network_blocked" : "reachable") : "not_tested",
    environment_restricted: state.probed && blocked && id === "publicnode-eth", environment_note: state.probed && blocked && id === "publicnode-eth" ? ENV_NOTE : null,
    last_run: null, last_probe_at: state.probed && id === "publicnode-eth" ? now : null,
    last_successful_probe_at: probedOk && id === "publicnode-eth" ? now : null, last_error: null,
    coverage: { supported: probedOk && id === "publicnode-eth" ? 1 : 0, unsupported: 0, inconclusive: probedOk && id === "publicnode-eth" ? 1 : 0, not_tested: 10, total: 12 },
    historical_coverage: { label: probedOk && id === "publicnode-eth" ? "historical_access_failed" : "insufficient_evidence", archive: "archive_capability_unverified",
      note: "No historical sample has been tested.", sample: null, observed_at: null },
    reliability_state: !(state.probed && id === "publicnode-eth") ? null : blocked ? "unknown" : "insufficient_data",
    advertised_methods: ["eth_chainId"],
    documented: { rate_limit: "unknown", archive: "unknown", max_log_block_range: null, client_rps: 4, client_rps_note: "BIP policy",
      basis: "search_derived", checked: "2026-11-03", sources: [], docs_url: "https://example.org", note: "Documented facts are not verified operational capabilities." },
  });
  const profiles = [profile("publicnode-eth", "ethereum", true, false), profile("solana-public", "solana", true, false), profile("infura-eth", "ethereum", false, true)];
  const run = () => ({
    data_origin: origin, run_id: "11111111-1111-1111-1111-111111111111", started_at: now, finished_at: now, mode: "manual",
    providers: ["publicnode-eth"], capabilities: null, budget: budget(), requests_used: blocked ? 1 : 2, requests_skipped: blocked ? 7 : 0,
    duration_ms: 1200, status: blocked ? "partial" : "completed", failure_summary: blocked ? "the provider could not be reached from this environment" : null,
    summary: { providers: { "publicnode-eth": { chain: "ethereum", connectivity: blocked ? "network_blocked" : "reachable", requests_used: blocked ? 1 : 2,
      stop_reason: blocked ? "the provider could not be reached from this environment" : null, statuses: {}, environment_restricted: blocked } },
      rate_limit_events: 0, statuses: {} },
    observations: runObs, consistency_checks: [],
  });
  const budget = () => ({ max_calls_per_provider: 8, max_calls_per_run: 48, max_run_seconds: 90, max_concurrent_providers: 2,
    request_timeout_s: 5, retries: 0, max_response_bytes: 1048576, min_interval_s: 1 });
  if (path === "/providers/profiles")
    return { data_origin: origin, items: profiles, generated_at: now,
      last_environment_block: state.probed && blocked ? { provider_id: "publicnode-eth", failure_kind: "dns_failure", observed_at: now } : null };
  const m = /^\/providers\/([a-z0-9-]+)\/profile$/.exec(path);
  if (m) {
    const p = profiles.find((x) => x.id === m[1]);
    if (!p) return null;
    return { ...p, data_origin: origin,
      capabilities: [
        { id: "chain_id", label: "Chain identification", method: "eth_chainId", description: "", requires: null, derived_from: null,
          observation: state.probed ? runObs[0] : null },
        { id: "historical_block", label: "Historical block sample", method: "eth_getBlockByNumber", description: "", requires: null, derived_from: null,
          observation: probedOk ? runObs[1] : null },
        { id: "contract_code", label: "Contract bytecode", method: "eth_getCode", description: "", requires: null, derived_from: null, observation: null },
      ],
      reliability: { provider_id: p.id, method: "reliability@1.0.0", state: p.reliability_state ?? "insufficient_data", sample_size: probedOk ? 2 : 0,
        environment_blocked: state.probed && blocked ? 1 : 0, runs: state.probed ? 1 : 0, successes: probedOk ? 2 : 0, failures: 0,
        success_rate: null, rate_limit_events: 0, timeouts: 0, invalid_responses: 0, provider_errors: 0, unauthorized: 0,
        latency: { samples: probedOk ? 1 : 0, median_ms: null, p95_ms: null }, last_success_at: null, last_failure_at: null,
        window: { start: now, end: now, first_observation: null, last_observation: null },
        rules: { min_attempts: 20, min_runs: 3 }, limitations: ["Needs at least 20 attempts across 3 runs."] },
      consistency_checks: [] };
  }
  if (path.startsWith("/providers/probe/preview"))
    return { data_origin: origin, budget: budget(), max_requests: 16, max_duration_s: 90,
      providers: [{ provider_id: "publicnode-eth", chain: "ethereum", infrastructure: "allnodes", authentication_required: false,
        planned: [{ capability: "chain_id", method: "eth_chainId", derived: [] }, { capability: "latest_block", method: "eth_getBlockByNumber", derived: [] }],
        over_budget: ["block_number", "contract_code"], max_requests: 8 }],
      ineligible: [{ provider_id: "infura-eth", reason: "requires configuration: Set BIP_PROVIDER_INFURA_ETH_URL to enable this provider." }],
      known_network_restriction: null, network_note: null, notes: [] };
  if (path === "/providers/probe-runs" && method === "POST") {
    state.probed = true;
    return run();
  }
  if (path.startsWith("/providers/probe-runs"))
    return { data_origin: origin, total: state.probed ? 1 : 0, limit: 10, offset: 0, items: state.probed ? [run()] : [] };
  return null;
}

export function intelResponse(path: string, method: string, opts: IntelOptions): Json | null {
  const env = { data_origin: opts.origin ?? "stored_observations", analyzer_version: "3.0.0" };
  if (path === "/intelligence/status")
    return { ...env, verification: { stored_transactions: 2, checked: 1, corroborated: 1, conflicted: 0, invalidated: 0, unverified: 1, provider_observations: 1 },
      analysis_runs: 1, analysed_wallets: 1, anomalies: 0, findings: 0, opportunity_candidates: opts.leads ? 1 : 0 };
  if (path.endsWith("/profile"))
    return { ...env, chain: "ethereum", address: ETH_WALLET, scope,
      metrics: [{ id: "transactions", value: 2, unit: null, label: "2 transactions observed in retrieved dataset" }],
      volumes: [{ asset: "native", standard: "native", in_raw: "2000000000000000000", out_raw: "0", net_raw: "2000000000000000000", in: "2", out: "0", net: "2", in_count: 1, out_count: 0, unit_note: null }],
      counterparties: { total: 1, truncated: false, items: [{ address: OTHER, transfers: 2, in: 2, out: 0, assets: ["native"], transactions: 1, first_seen: now, last_seen: now,
        resolved_from_token_account: false, verification: verif, relationship: "observed transfer counterparty (no ownership or identity implied)" }] },
      interactions: { total: 1, items: [{ target: TOKEN, kind: "token contract", count: 1, tx: [TX], name: null }], note: "Unknown programs and contracts are left unnamed." },
      deployments: [], activity: [{ date: "2026-11-03", transactions: 2, transfers_in: 2, transfers_out: 1 }], coverage: {}, verification: verif,
      limitations: ["Metrics describe only the retrieved dataset, not lifetime activity."], evidence_sample: [ev], latest_analysis: null, findings: [] };
  if (path.endsWith("/behaviour"))
    return { ...env, scope, note: "Descriptive rules only.", items: [{ rule_id: "high_frequency", rule_version: "1.0.0", name: "High transaction frequency", status: "not_enough_data",
      claim_type: "statistical_observation", inputs: {}, magnitude: null, supporting_count: 0, confidence: null, verification: verif, explanation: "Only 2 timestamped transactions retrieved; at least 10 are needed." }] };
  if (path.startsWith("/intelligence/anomalies"))
    return { ...env, total: 1, limit: 50, offset: 0, items: [{ detector_id: "tx_frequency_spike", version: "1.0.0", title: "Transaction frequency spike", status: opts.finding ? "anomaly" : "insufficient_data",
      severity: null, confidence: null, window: "", minimum_data: "", baseline: "", thresholds: "", limitations: [], explanation: "2 transactions over 1 days; needs 10 over at least 8 days.",
      window_start: null, window_end: null, observation_id: "obs-1", finding_id: opts.finding ? "fnd-1" : null, chain: "ethereum", address: ETH_WALLET, verification: verif, evidence: { total: 0, transactions: [], transfers: [] } }] };
  if (path.startsWith("/intelligence/analyze/") && method === "POST")
    return { ...env, run_id: 1, chain: "ethereum", address: ETH_WALLET, analyzer_version: "3.0.0", input_hash: "f".repeat(64), started_at: now, finished_at: now, status: "succeeded", reused: false, result: null };
  if (path.startsWith("/intelligence/verification/ethereum/wallet/") && method === "POST")
    return { ...env, requested: 2, checked: 1, summary: { could_not_run: 1 }, items: [] };
  if (path.startsWith("/intelligence/verification/") && method === "POST")
    return { ...env, tx_id: TX, status: "could_not_run", outcome: null, reason: "No provider on independent infrastructure is eligible." };
  if (path.startsWith("/intelligence/flows/"))
    return { ...env, chain: "ethereum", address: ETH_WALLET, canonical_source: "transfers", window: { since: null, until: null, first_transfer: now, last_transfer: now },
      transfers_considered: 3, transfers_without_time: 0, scope, verification: verif, usd_values: null,
      assets: [{ asset: "native", standard: "native", decimals: 18, in_raw: "2000000000000000000", out_raw: "0", net_raw: "2000000000000000000", in: "2", out: "0", net: "2", in_count: 1, out_count: 0, self_count: 0 },
        { asset: TOKEN, standard: "erc20", decimals: null, in_raw: "3000000", out_raw: "1500000", net_raw: "1500000", in: null, out: null, net: null, in_count: 1, out_count: 1, self_count: 0 }],
      counterparties: [{ counterparty: OTHER, asset: "native", standard: "native", decimals: 18, count: 1, in_raw: "2000000000000000000", out_raw: "0", net_raw: "2000000000000000000", in: "2", out: "0" }],
      time_buckets: [{ date: "2026-11-03", asset: "native", count: 1, in_raw: "2000000000000000000", out_raw: "0", in: "2", out: "0" }],
      largest_transfers: { native: [{ ...ev, asset: "native", amount_raw: "2000000000000000000", direction: "in", counterparty: OTHER, amount: "2" }] },
      repeated_paths: [], limitations: ["No USD values: no verified price source is configured."] };
  if (path.startsWith("/intelligence/graph-explorer/") && path.includes("/nodes/"))
    return { ...env, chain: "ethereum", center: ETH_WALLET, node: { id: ETH_WALLET, kind: "address", depth: 0, degree: 2, center: true }, edge_count: 2, transaction_count: 1,
      transactions: [{ tx_id: TX, position: 19999995, block_time: now, verification_status: "single_source", evidence_class: "single_source", edges: [{ edge_id: "e0", kind: "native_transfer", asset: "native" }],
        provider_response: { provider: "publicnode-eth", endpoint_id: null, method: "eth_getTransactionByHash", request_id: "req-42", collected_at: now, raw_ref: "bronze/eth/0001.parquet", raw_row: 7, content_hash: "a".repeat(64) } }],
      block_range: { min: 19999995, max: 19999995 }, providers: { "publicnode-eth": 1 }, classes: { single_source: 1 }, incomplete_edges: [], statement: "Transactions listed are observed interactions involving this node. They do not establish ownership, control or identity." };
  if (path.startsWith("/intelligence/graph-explorer/")) {
    const onlyVerified = path.includes("status=verified") && !path.includes("status=single_source");
    const windowed = path.includes("since=");
    const pr = { provider: "publicnode-eth", endpoint_id: null, method: "eth_getTransactionByHash", request_id: "req-42", collected_at: now, raw_ref: null, raw_row: null, content_hash: null };
    const xev = { ...ev, position: 19999995, verification_status: "single_source", provider_response: pr };
    const edges = onlyVerified || windowed ? [] : [
      { id: "e0", source: OTHER, target: ETH_WALLET, kind: "native_transfer", asset: "native", count: 1, amount_raw: "2000000000000000000", first_seen: now, last_seen: now, evidence: [xev], evidence_complete: true, classes: { single_source: 1 }, verification: verif },
      { id: "e1", source: ETH_WALLET, target: TOKEN, kind: "token_activity", asset: TOKEN, count: 1, amount_raw: "1500000", first_seen: now, last_seen: now, evidence: [xev], evidence_complete: true, classes: { single_source: 1 }, verification: verif }];
    const all = [{ id: ETH_WALLET, kind: "address", depth: 0, degree: 2, center: true }, { id: OTHER, kind: "address", depth: 1, degree: 1 }, { id: TOKEN, kind: "token", depth: 1, degree: 1 }];
    const t0 = "2026-11-01T00:00:00+00:00";
    return { ...env, chain: "ethereum", center: ETH_WALLET, graph_version: "1.0.0", explorer_version: "1.0.0", depth: 1,
      nodes: edges.length ? all : all.slice(0, 1), edges,
      limits: { max_depth: 1, max_nodes: 200, max_edges: 500, timeout_s: 5 }, truncation: { truncated: false, node_limit_reached: false, edge_limit_reached: false, timed_out: false, unexpanded_frontier: 0 },
      verification: edges.length ? verif : { overall: "no evidence", total: 0, counts: {}, corroborated_share: null },
      filters: { since: null, until: null, statuses: ["verified", "single_source", "hypothesis"] },
      filtered_out: { total: edges.length ? 0 : 2, by_status: onlyVerified ? 2 : 0, outside_time_window: windowed ? 2 : 0, undated: 0, nodes_hidden: edges.length ? 0 : 2, edges_hidden: edges.length ? 0 : 2 },
      timeline: { start: t0, end: "2026-11-05T00:00:00+00:00", undated: 0, buckets: [0, 1, 2, 3].map((i) => ({ start: `2026-11-0${i + 1}T00:00:00+00:00`, end: `2026-11-0${i + 2}T00:00:00+00:00`, count: i === 2 ? 2 : 0 })) },
      statuses_legend: { verified: "cross-verified by independent providers", single_source: "observed through one provider; not independently corroborated", hypothesis: "conflicted or invalidated evidence; not established" },
      statement: "Edges are observed on-chain interactions from BIP's stored data. They do not establish common ownership, control or identity." };
  }
  if (path.startsWith("/intelligence/graph/"))
    return { ...env, chain: "ethereum", center: ETH_WALLET, graph_version: "1.0.0", depth: 1,
      nodes: [{ id: ETH_WALLET, kind: "address", depth: 0, degree: 2, center: true }, { id: OTHER, kind: "address", depth: 1, degree: 1 }, { id: TOKEN, kind: "token", depth: 1, degree: 1 }],
      edges: [{ id: "e0", source: OTHER, target: ETH_WALLET, kind: "native_transfer", asset: "native", count: 1, amount_raw: "2000000000000000000", first_seen: now, last_seen: now, evidence: [{ ...ev, position: 19999995 }], verification: verif },
        { id: "e1", source: ETH_WALLET, target: TOKEN, kind: "token_activity", asset: TOKEN, count: 1, amount_raw: "1500000", first_seen: now, last_seen: now, evidence: [{ ...ev, position: 19999995 }], verification: verif }],
      limits: { max_depth: 1, max_nodes: 200, max_edges: 500, timeout_s: 5 }, truncation: { truncated: false, node_limit_reached: false, edge_limit_reached: false, timed_out: false, unexpanded_frontier: 1 },
      verification: verif, statement: "Edges are observed on-chain interactions from BIP's stored data. They do not establish common ownership, control or identity." };
  const lead = { candidate_key: "a".repeat(64), kind: "rising_token_participation", chain: "ethereum", subject: TOKEN, subject_kind: "token", label: "unverified research lead", score: 0.51, current: true,
    features: { recent_participants: 6, prior_participants: 2, growth_ratio: 3, recent_events: 12, corroborated_share: 0 },
    feature_scores: { participant_growth: 0.53, breadth: 0.6, activity: 0.24, corroboration: 0 }, weights: { participant_growth: 0.4, breadth: 0.3, activity: 0.2, corroboration: 0.1 },
    contributions: { participant_growth: 0.21, breadth: 0.18, activity: 0.05, corroboration: 0 }, observation_period: { recent_start: now, anchor: now, prior_start: now },
    evidence: { tx_ids: [TX], total: 12 }, verification: verif, coverage: { ingested_wallets: 3, events_considered: 25 },
    uncertainty: ["Participation is measured only over wallets someone chose to ingest into BIP (selection bias)."], disclaimer: "Research lead only. Not investment advice; no buy or sell recommendation.",
    rule: { id: "rising_participation", version: "1.0.0" }, first_detected_at: now, last_detected_at: now };
  if (path.startsWith("/intelligence/opportunities/refresh/"))
    return { ...env, chain: path.split("/").pop() ?? "", status: "insufficient_data", reason: "Needs stored events and at least 3 ingested wallets.", candidates: [], ingested_wallets: 1, events_considered: 0 };
  if (path.startsWith("/intelligence/opportunities"))
    return { ...env, total: opts.leads ? 1 : 0, limit: 50, offset: 0, items: opts.leads ? [lead] : [], disclaimer: "Research leads only. Not investment advice." };
  return null;
}

export type ResearchOptions = { llm?: boolean; models?: boolean; seeded?: boolean; traced?: boolean; fixtureRuns?: boolean; noClassification?: boolean };

const lr = (label: string, status: string, confidence: number | null, source: string, extra: Json = {}) => ({
  label, status, confidence, source, model_status: source.startsWith("wallet-classifier") ? "experimental_synthetic" : null,
  calibrated: source.startsWith("wallet-classifier") ? true : null, explanation: `${label} explanation`,
  evidence: [{ type: "transaction", ref: TX, note: "stored" }], supporting_features: [], caveat: null, ...extra,
});

export function classificationFixture(): Json {
  return {
    classification_id: "c1c1c1c1-0000-0000-0000-000000000001", wallet_address: ETH_WALLET, chain: "ethereum",
    classification_timestamp: now, as_of: now, status: "classified_with_limitations", taxonomy_version: "1.0.0",
    feature_version: "1.0.0", feature_digest: "d".repeat(64),
    rules: { name: "bip-rules", version: "1.0.0", feature_version: "1.0.0", status: "rule_based", data_kind: "stored_observations" },
    model: { name: "wallet-classifier-ethereum", version: "1.0.0", feature_version: "1.0.0", status: "experimental_synthetic", data_kind: "synthetic" },
    account_type: lr("externally_owned_account", "rule_based", null, "bip-rules@1.0.0"),
    behavioural_roles: [lr("high_frequency_activity", "low_confidence", 0.93, "wallet-classifier-ethereum@1.0.0"),
      lr("automated_bot", "low_confidence", 0.55, "wallet-classifier-ethereum@1.0.0")],
    not_assigned: [], contradictions: [{ between: ["bip-rules:low_activity_or_new", "wallet-classifier-ethereum@1.0.0:high_frequency_activity"], note: "both are kept and neither is preferred automatically." }],
    anomaly: { status: "not_available", reason: "no trained anomaly model" },
    coverage: { transactions_observed: 12, counterparties_observed: 3, observation_period_days: 2, data_completeness: "partial" },
    supporting_evidence_refs: [TX],
    limitations: ["The active model was trained on SYNTHETIC data. Its predictions demonstrate the pipeline only and are not evidence about this wallet."],
    data_origin: "stored_observations",
  };
}

export function researchResponse(path: string, method: string, opts: ResearchOptions, state: { started: boolean; polls: number; cancelled: boolean }): Json | null {
  const llm = opts.llm ?? false;
  if (path.startsWith("/ml/classify/") && method === "POST") return classificationFixture();
  if (path.startsWith("/ml/classifications/")) return { items: [classificationFixture()], total: 1 };
  const model = { name: "wallet-classifier-ethereum", version: "1.0.0", kind: "multilabel_random_forest", chain: "ethereum", status: "experimental_synthetic",
    feature_version: "1.0.0", taxonomy_version: "1.0.0", dataset_version: "e".repeat(64), data_kind: "synthetic", artifact_sha256: "f".repeat(64), params: {},
    labels: { modelled: ["automated_bot"], skipped: {}, summary: { test: { macro_f1: 0.91, weighted_f1: 0.9, labels_evaluated: 1 } } },
    thresholds: { automated_bot: { high: 0.7, moderate: 0.6, basis: "validation split" } }, training_run_id: 1, created_at: now,
    note: "Trained on SYNTHETIC data: demonstrates the pipeline only; metrics are not real-world performance." };
  if (path === "/ml/models") return { items: opts.models ? [model] : [], active: { ethereum: opts.models ? model : null, solana: null } };
  if (path.startsWith("/ml/models/")) return { ...model, evaluation: [{ split: "test", label: "automated_bot", data_kind: "synthetic",
    metrics: { precision: 0.95, recall: 0.9, f1: 0.92, support: 10, n: 48, brier: 0.04, at_high_threshold: { threshold: 0.7, predicted: 9, precision: 1 } } }] };
  if (path.startsWith("/ml/training-runs") && method === "POST") return { status: "insufficient_data", message: "0 labelled wallet snapshot(s) with trainable labels; at least 30 are needed. No model was trained." };
  if (path.startsWith("/ml/training-runs")) return { items: [] };
  if (path === "/research/config")
    return { provider: { name: llm ? "ollama" : "none", model: llm ? "llama3:8b" : null, available: llm, reason: llm ? "Local Ollama model available." : "No AI provider is configured (BIP_AI__PROVIDER=none). Deterministic analysis and wallet classification still run." },
      configured: {}, how_to_configure: "Set BIP_AI__PROVIDER=ollama", budget: { max_tool_calls: 20 }, focus_areas: [], tools: [] };
  const budget = { max_seconds: 120, max_tool_calls: 20, max_model_calls: 8, max_tool_output_bytes: 102400, max_report_bytes: 30720, max_concurrent: 2 };
  if (path === "/research/preview")
    return { request: {}, plan: { focus: ["classification", "evidence"], steps: [{ seq: 1, specialist: "classification_analyst", tool: "wallet_classification" },
      { seq: 2, specialist: "evidence_reviewer", tool: "transaction_evidence" }], skipped_over_budget: [], synthesis: "x" }, budget,
      llm: { provider: llm ? "ollama" : "none", model: llm ? "llama3:8b" : null, available: llm, reason: llm ? "ok" : "No AI provider is configured." } };
  const RUN1 = "aaaaaaaa-0000-0000-0000-000000000001";
  const RUN2 = "aaaaaaaa-0000-0000-0000-000000000002";
  const run = (st: string, id = RUN1) => ({ run_id: id, parent_run_id: id === RUN2 ? RUN1 : null, chain: "ethereum", address: ETH_WALLET, question: "q",
    request: { focus: ["classification"], use_llm: true }, state: st, progress: st === "collecting_evidence" ? { step: 1, of: 2, tool: "wallet_classification" } : null,
    budget, usage: st.startsWith("completed") ? { tool_calls: 2, model_calls: llm ? 1 : 0 } : null, data_origin: opts.fixtureRuns ? "offline_fixture" : "stored_observations",
    cancel_requested: state.cancelled, created_at: now, finished_at: null, error: null, limitations: [] });
  if (path === "/research/runs" && method === "POST") { state.started = true; state.polls = 0; return run("queued"); }
  if (path.endsWith("/cancel")) { state.cancelled = true; return { cancel_requested: true }; }
  if (path.includes("/missing")) return null;
  if (path.endsWith("/rerun") && method === "POST") return run("queued", RUN2);
  if (path.endsWith("/report"))
    return { bytes: 1200, markdown: "# report", report: {
      executive_summary: "Deterministic summary: model predictions are inferences.", summary_source: "deterministic", question: "q",
      subject: { chain: "ethereum", address: ETH_WALLET }, classification: opts.traced
        ? { account_type: null, behavioural_roles: [], status: "classified", classification_id: "cls-1", feature_version: "1.0.0", feature_digest: "d".repeat(64), taxonomy_version: "1.0.0", as_of: now,
            rules: { name: "bip-rules", version: "1.0.0", feature_version: "1.0.0", status: "rule_based", data_kind: "stored_observations", dataset_version: null },
            model: { name: "wallet-classifier-ethereum", version: "1.0.1", feature_version: "1.0.0", status: "experimental_synthetic", data_kind: "synthetic", dataset_version: "e".repeat(64) } }
        : { account_type: null, behavioural_roles: [], model: null, status: null },
      ...(opts.traced || opts.noClassification ? { report_version: "1.1.0", plan: { focus: ["classification"], steps: 2 }, llm: null } : {}),
      sections: {
        observations: [{ claim_key: "c-1", specialist: "flow_analyst", kind: "blockchain_observation", status: "unverified", statement: "Asset native: in 2, out 0.", confidence: null, evidence: [{ type: "transaction", ref: TX }], contradicts: [] }],
        classification: [{ claim_key: "c-2", specialist: "classification_analyst", kind: "model_prediction", status: "inferred", statement: "Behavioural role 'automated_bot' — model prediction, not a verified fact.", confidence: "low", evidence: [{ type: "classification", ref: "c1" }], contradicts: [] }],
        ai_interpretations: [], hypotheses: [{ claim_key: "c-3", specialist: "behaviour_analyst", kind: "hypothesis", status: "insufficient_evidence", statement: "Possible service-like pattern.", confidence: null, evidence: [{ type: "rule", ref: "x" }], contradicts: [] }],
        missing_information: [], signals: [] },
      contradictions: [], claim_status_counts: { unverified: 1, inferred: 1, insufficient_evidence: 1 }, next_steps: ["Corroborate key transactions."],
      limitations: ["No AI model available (No AI provider is configured.). The report contains deterministic analysis and wallet classification only (see its rules and model provenance)."],
      legend: {}, disclaimer: "No identity attribution and no financial advice. Predictions and interpretations are not facts.", evidence_references: ["transaction:" + TX] } };
  if (path.startsWith("/research/runs?")) {
    const items = state.started || opts.seeded ? [run(state.cancelled ? "cancelled" : "completed_with_limitations")] : [];
    return { items, total: items.length, limit: 20, offset: 0 };
  }
  if (path.startsWith("/research/runs/")) {
    state.polls += 1;
    const id = path.includes(RUN2) ? RUN2 : RUN1;
    if (state.cancelled) return run("cancelled", id);
    return run(state.polls < 2 ? "collecting_evidence" : "completed_with_limitations", id);
  }
  return null;
}

export function installFakeBackend(intel: IntelOptions = {}, research: ResearchOptions = {}) {
  let nextId = 1;
  let ethObserved = false;
  let healthy = false;
  let ingested = false;
  const watchlists = new Map<number, { id: number; name: string; description: string | null; entries: Json[] }>();
  const cases: { id: number; title: string; description: string | null; status: string; subject_chain: string | null; subject_address: string | null; created_at: string; updated_at: string; findings: Json[] }[] = [];
  const caseLinks = new Map<number, Json[]>();
  const attached: Json[] = [];
  const labels: Json[] = [];
  const setupState = newSetupState();
  const sourcesState: { prices: Json[] } = { prices: [] };
  const webState: { feeds: Json[]; items: Json[] } = {
    feeds: [{ url: "https://blog.example.org/feed.xml", last_fetch_at: null, last_outcome: null, last_error: null, items_stored: 0 }],
    items: [],
  };
  const json = (status: number, body?: unknown) =>
    Promise.resolve(new Response(body === undefined ? null : JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } }));
  const err = (status: number, code: string, message: string) => json(status, { error: { code, message } });
  const summary = (w: { id: number; name: string; description: string | null; entries: Json[] }) => ({
    id: w.id, name: w.name, description: w.description, entry_count: w.entries.length, created_at: now, updated_at: now,
  });

  const probeState = { probed: false };
  const caseState = newCaseState();
  const curation: { queue: Json[]; feedback: Json[] } = {
    queue: [{ classification_id: "c1c1c1c1-0000-0000-0000-000000000001", chain: "ethereum", address: ETH_WALLET, label: "automated_bot", status: "low_confidence", confidence: 0.55, source: "wallet-classifier-ethereum@1.0.0", model_status: "experimental_synthetic", uncertainty: 0.9, contradicted: false, reason: "score near the decision boundary", explanation: "Model score 0.55. A prediction, not a fact.", as_of: now }],
    feedback: [],
  };
  const researchState = { started: false, polls: 0, cancelled: false };
  const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation((input, init) => {
    const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
    const path = url.replace(/^\/api\/v1/, "");
    const method = init?.method ?? "GET";
    const body = init?.body ? (JSON.parse(String(init.body)) as Json) : {};
    if (path.startsWith("/curation/")) {
      if (path.startsWith("/curation/queue")) {
        return json(200, { items: curation.queue, total: curation.queue.length, note: "Ordering prioritises review effort." });
      }
      if (path.startsWith("/curation/stats")) {
        const n = (d: string) => curation.feedback.filter((f) => f.decision === d).length;
        return json(200, { total: curation.feedback.length, by_decision: { accepted: n("accepted"), rejected: n("rejected"), needs_evidence: n("needs_evidence") }, per_label: [], note: "Agreement rate is a curation signal, not precision." });
      }
      if (method === "POST") {
        const fb = { id: curation.feedback.length + 1, chain: "ethereum", address: ETH_WALLET, note: null, model_ref: "m@1", model_confidence: 0.5, training_label_id: body.decision === "needs_evidence" ? null : 1, created_at: now, snapshot: {}, ...body };
        curation.feedback.unshift(fb);
        curation.queue = curation.queue.filter((q) => !(q.classification_id === body.target_key && q.label === body.label));
        return json(201, fb);
      }
      return json(200, { items: curation.feedback, total: curation.feedback.length });
    }
    if ((path.startsWith("/ml/") && !path.startsWith("/ml/labels") && !path.startsWith("/ml/signal-ranking") && path !== "/ml/taxonomy") || path.startsWith("/research/")) {
      const r = researchResponse(path, method, research, researchState);
      return r ? json(method === "POST" && (path.startsWith("/research/runs") && !path.includes("/cancel") || path.startsWith("/ml/classify")) ? (path === "/research/runs" ? 202 : 201) : 200, r) : err(404, "not_found", "Not Found");
    }
    if (path.startsWith("/providers/profiles") || path.startsWith("/providers/probe") || /^\/providers\/[a-z0-9-]+\/profile$/.test(path)) {
      const r = providerIntelResponse(path, method, intel, probeState);
      return r ? json(path === "/providers/probe-runs" && method === "POST" ? 201 : 200, r) : err(404, "not_found", "Not Found");
    }
    const wa = /^\/intelligence\/watchlists\/(\d+)\/analyze$/.exec(path);
    if (wa && method === "POST") {
      const w = watchlists.get(Number(wa[1]));
      if (!w) return err(404, "not_found", "watchlist not found");
      // same shape as bip/api/routes/intelligence.py analyze_watchlist
      return json(201, { data_origin: "stored_observations", analyzer_version: "3.0.0", watchlist_id: w.id, analysed: w.entries.length, skipped: 0,
        items: w.entries.map((e, i) => ({ chain: e.chain, address: e.address, run_id: i + 1, status: i === 0 ? "succeeded" : "insufficient_data", reused: false, input_hash: "f".repeat(64) })) });
    }
    const att = /^\/intelligence\/findings\/([^/]+)\/attach$/.exec(path);
    if (att && method === "POST") {
      attached.push({ finding_id: att[1], investigation_id: body.investigation_id });
      return json(200, { data_origin: "stored_observations", analyzer_version: "3.0.0", finding_id: att[1], investigation_id: body.investigation_id });
    }
    if (path === "/ml/taxonomy")
      return json(200, { version: "1.0.0", labels: [
        { id: "defi_trader", dimension: "behavioural_role", chains: ["ethereum", "solana"], description: "Trades on DeFi protocols", rule_detectable: false, sensitive: false },
        { id: "exchange_hot_wallet", dimension: "behavioural_role", chains: ["ethereum", "solana"], description: "Exchange hot wallet", rule_detectable: false, sensitive: true },
      ], features: { version: "1.0.0", names: [] } });
    if (path.startsWith("/ml/labels") && !path.includes("/reviews") && method === "GET") {
      const trainable = labels.filter((l) => ["verified", "corroborated", "analyst_reviewed"].includes(String(l.status)) || l.latest_review === "accepted");
      const byChain: Record<string, number> = {};
      for (const c of new Set(trainable.map((l) => String(l.chain)))) byChain[c] = new Set(trainable.filter((l) => l.chain === c).map((l) => l.address)).size;
      return json(200, { items: labels, total: labels.length, limit: 50, offset: 0,
        counts: { total: labels.length, by_kind_and_status: {}, trainable_wallets: byChain, min_labelled_wallets: 30 } });
    }
    if (path === "/ml/labels" && method === "POST") {
      for (const l of body.labels as Json[]) labels.push({ ...l, id: nextId++, data_kind: "real", created_at: now, latest_review: null, dimension: "behavioural_role" });
      return json(201, { added: (body.labels as Json[]).length, duplicates_skipped: 0 });
    }
    const rv = /^\/ml\/labels\/(\d+)\/reviews$/.exec(path);
    if (rv && method === "POST") {
      const l = labels.find((x) => x.id === Number(rv[1]));
      if (!l) return err(404, "not_found", "label not found");
      l.latest_review = body.decision;
      return json(201, { label_id: l.id, decision: body.decision });
    }
    if (/^\/providers\/[a-z0-9-]+\/capabilities\/history/.test(path))
      return json(200, { provider_id: "publicnode-eth", total: 0, limit: 50, offset: 0, items: [] });
    if (path.startsWith("/intelligence/")) {
      const r = intelResponse(path, method, intel);
      return r ? json(method === "POST" && path.includes("/analyze/") ? 201 : 200, r) : err(404, "not_found", "Not Found");
    }
    if (path.startsWith("/cases") || path === "/investigations/run") {
      const r = caseResponse(path, method, body, caseState);
      return r ? json(r.status, r.body) : err(404, "not_found", "Not Found");
    }
    if (path === "/sources" && method === "GET")
      return json(200, { items: [
        { provider_id: "coingecko", name: "CoinGecko API", key_set: false, configured: true, requires_subscription: false, attribution: "Price data by CoinGecko",
          docs_url: "https://docs.coingecko.com/", terms_url: "https://www.coingecko.com/en/api_terms", rate_limit: null, requests_today: 0, daily_cap: 500, last_outcome: null, last_check_at: null },
        { provider_id: "dune", name: "Dune", key_set: false, configured: false, requires_subscription: true, attribution: null,
          docs_url: "https://docs.dune.com/", terms_url: "https://dune.com/terms", rate_limit: null, requests_today: 0, daily_cap: 500, last_outcome: null, last_check_at: null },
      ] });
    if (path === "/sources/coingecko/test" && method === "POST") return json(200, { ok: true, code: "ok", message: "Connected (120 ms)." });
    if (path === "/sources/prices" && method === "GET")
      return json(200, { attribution: "Price data by CoinGecko", items: sourcesState.prices });
    if (path === "/sources/prices/refresh" && method === "POST") {
      sourcesState.prices = [{ chain: "ethereum", asset: "native", currency: "usd", price: "3123.45", provider_id: "coingecko", provider_updated_at: now,
        fetched_at: now, request_id: "r1", evidence_class: "verified_observation", basis: "provider_reported" }];
      return json(200, { stored: 1, missing: 0, currency: "usd" });
    }
    if (path.startsWith("/sources/etherscan/contract/") && method === "POST")
      return json(409, { error: { code: "not_configured", message: "Etherscan API V2 needs a key: add it on the Setup page" } });
    if (path.startsWith("/sources/records")) return json(200, { items: [] });
    if (path.startsWith("/clusters/")) {
      const bare = decodeURIComponent(path.split("?")[0] ?? path);
      const cov = { transfers_scanned: 77, max_rows: 20000, truncated: false, oldest: now, newest: now, wallets_ingested: 3 };
      const lim = ["Built only from transfers BIP has stored."];
      const st = "Clusters group addresses that on-chain evidence suggests are controlled together.";
      if (bare === "/clusters/ethereum/expand" && method === "POST")
        return json(200, { chain: "ethereum", seed: "0xaa", rpc_calls: 12, candidates_skipped_already_ingested: 0,
          runs: [{ address: "0x00000000000000000000000000000000000000aa", role: "seed", status: "succeeded", rpc_calls: 12 }] });
      if (bare === "/clusters/ethereum" && method === "GET")
        return json(200, { data_origin: "stored_observations", chain: "ethereum", version: "clusters-1.0.0", movements_version: "movements-1.0.0",
          level: "probable", statement: st, clusters_total: 2, clusters_truncated: false, flows_truncated: false,
          clusters: [
            { id: "c:ethereum:aaaaaaaaaaaa", size: 4, basis: "hypothesis", rules: { shared_funder: 3 }, members_preview: ["0xf1"], members_truncated: false, ingested_members: 1 },
            { id: "c:ethereum:bbbbbbbbbbbb", size: 2, basis: "statistical_signal", rules: { deposit_reuse: 1 }, members_preview: ["0xa1"], members_truncated: false, ingested_members: 0 },
          ],
          flows: [{ source: "c:ethereum:aaaaaaaaaaaa", target: "c:ethereum:bbbbbbbbbbbb", source_is_cluster: true, target_is_cluster: true, asset: null,
            count: 2, amount_raw: "3000000000000000000", amount: "3", missing_amounts: 1, first_seen: now, last_seen: now, classes: { transfer: 2 },
            evidence: ["0xt1"], intra_cluster: false }],
          class_totals: { cex_deposit: 3, internal_move: 5, swap_buy: 0, swap_sell: 0, transfer: 10, mint: 0, burn: 0, unknown: 2 },
          links_by_rule: { shared_funder: 3, deposit_reuse: 1 }, deposit_addresses: 2, deposit_hubs: 1, excluded_addresses: 4,
          refused_merges: [], coverage: cov, limitations: lim });
      if (bare === "/clusters/ethereum/c:ethereum:bbbbbbbbbbbb")
        return json(200, { data_origin: "stored_observations", chain: "ethereum", id: "c:ethereum:bbbbbbbbbbbb", basis: "statistical_signal",
          rules: { deposit_reuse: 1 }, statement: st, coverage: cov, limitations: lim, weak_links: [],
          members: [{ address: "0xa1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1", account_type: null, ingested: false, counterparties: 1 },
                    { address: "0xa2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2", account_type: "externally_owned_account", ingested: true, counterparties: 2 }],
          links: [{ rule: "deposit_reuse", rule_version: "clusters-1.0.0", strength: "strong", a: "0xa1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1",
                    b: "0xa2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2a2", evidence: ["0xdep1", "0xdep2", "0xfwd1"], detail: {} }],
          flows: [] });
      return err(404, "not_found", "No such cluster in the current data.");
    }
    if (path === "/sources/bigquery/usage" && method === "GET")
      return json(200, { month: "2026-12", bytes_processed: 0, queries: 0, monthly_max_bytes: 549755813888, per_query_max_bytes: 10737418240,
        bytes_left: 549755813888, max_days: 31, basis: "bip_count",
        templates: [{ name: "eth_token_transfers", title: "ERC-20/721 transfers to or from an address", dataset: "bigquery-public-data.crypto_ethereum.token_transfers" }] });
    if (path.startsWith("/sources/bigquery/") && path.split("?")[0]?.endsWith("/estimate") && method === "POST")
      return json(200, { template: "eth_token_transfers", subject: "x", estimated_bytes: 2147483648, allowed: true, reason: null, bytes_left: 549755813888 });
    if (path.startsWith("/sources/bigquery/eth_token_transfers/") && method === "POST")
      return json(200, { template: "eth_token_transfers", dataset: "bigquery-public-data.crypto_ethereum.token_transfers", address: "0xaa", start: "2026-11-24",
        end: "2026-11-30", job_id: "job_1", cache_hit: false, bytes_processed: 2147483648, bytes_billed: 2147483648, total_rows: 1, complete: true,
        columns: ["token_address", "value"], rows: [{ token_address: "0xa0b8", value: null }], estimated_bytes: 2147483648, counted_bytes: 2147483648,
        evidence_class: "verified_observation", basis: "provider_reported" });
    if (path === "/web/feeds" && method === "GET") return json(200, { items: webState.feeds, contact_set: false });
    if (path.startsWith("/web/items")) return json(200, { items: webState.items, total: webState.items.length, limit: 100, offset: 0 });
    if (path === "/web/feeds/refresh" && method === "POST") {
      webState.feeds = webState.feeds.map((f) => ({ ...f, last_outcome: "ok", last_fetch_at: now, items_stored: 1 }));
      webState.items = [{ id: 1, feed_url: "https://blog.example.org/feed.xml", guid: "a1", title: "Upgrade scheduled", link: "https://blog.example.org/a1",
        published: "Mon, 23 Nov 2026 10:00:00 GMT", author: null, request_id: "r1", content_sha256: "0".repeat(64), fetched_at: now, evidence_class: "verified_observation" }];
      return json(200, { feeds: [{ url: "https://blog.example.org/feed.xml", outcome: "ok", new_items: 1, error: null }] });
    }
    if (path === "/setup" || path.startsWith("/setup/")) {
      const r = setupResponse(path, method, body, setupState);
      return json(r.status, r.body);
    }
    if (path.startsWith("/strategies/")) {
      if (path.includes("/classification/")) {
        return json(200, {
          address: "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
          primary_strategy: "meme_trader",
          confidence: 0.85,
          strategies: { meme_trader: 0.85, copy_target: 0.4, investor: 0.2, dev: 0.1 },
          metrics: { transactions_observed: 5, transfers_observed: 10, unique_assets: 3 },
          provenance: "Mock strategy classification fixture",
          evidence_class: "hypothesis",
          limitations: ["Scores are fixed rule weights over counts, not calibrated probabilities."],
        });
      }
      if (path.includes("/copy-trader/")) {
        return json(200, {
          target_address: "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
          score: 0.75,
          signals: [{ type: "activity_frequency", value: 5, description: "Observed 5 transactions in dataset" }],
          lead: "research_lead",
          provenance: "Mock copy trader fixture",
          evidence_class: "hypothesis",
          limitations: ["Activity only: no win rate, profit or trade timing is measured (no price source)."],
        });
      }
      if (path.includes("/meme-momentum/")) {
        return json(200, {
          momentum_score: 0.8,
          first_transfers: [{ asset: "MEME", time: now, direction: "in" }],
          tokens_involved: ["MEME", "SOL"],
          provenance: "Mock meme momentum fixture",
          evidence_class: "hypothesis",
          limitations: ["The score counts distinct assets only."],
        });
      }
      if (path.includes("/dev-tracker/")) {
        return json(200, {
          deployer_address: "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA",
          deployments_count: 1,
          deployments: ["Prog111111111111111111111111111111111111111"],
          unconfirmed_creations: 0,
          funder: "11111111111111111111111111111111",
          funder_basis: "hypothesis: the sender of the earliest inbound native transfer in the retrieved dataset",
          github_linked: null,
          upgrade_authority_held: null,
          not_checked: ["github_linked", "upgrade_authority_held"],
          provenance: "Mock developer tracker fixture",
          evidence_class: "hypothesis",
          limitations: ["GitHub links and upgrade authority are not checked."],
        });
      }
    }
    if (path === "/health") return json(200, { status: "ok", version: "0.1.0", environment: "test", database: "ok", storage_writes: "allowed", timestamp: now });
    if (path === "/chains") return json(200, [chain("ethereum", ethObserved), chain("solana")]);
    if (path === "/chains/ethereum/latest-block" && method === "POST") {
      ethObserved = true;
      return json(200, chain("ethereum", true).latest_observation);
    }
    if (path === "/providers") return json(200, [provider("publicnode-eth", healthy ? "healthy" : "untested"), provider("alchemy-eth", "adapter_available")]);
    if (path === "/providers/publicnode-eth/health-check" && method === "POST") {
      healthy = true;
      return json(200, { provider_id: "publicnode-eth", checked_at: now, ok: true, latency_ms: 140, outcome: "ok", detail: null,
        observed_network: "0x1", head_block: 20000000, head_slot: null });
    }
    if (path.startsWith("/ingestion/jobs?")) return json(200, ingested ? [job()] : []);
    if (path.startsWith("/ingestion/wallet/") && method === "POST") {
      ingested = true;
      return json(201, job());
    }
    if (path.startsWith("/wallets/solana/") && path.includes("/transactions"))
      return json(200, ingested ? { total: 1, limit: 50, offset: 0, items: [{ tx_id: "5".repeat(64), slot: 299999990, block_time: null,
        status: "success", fee_raw: "5000", parse_status: "partial", unknown_instruction_count: 1, source_provider: "solana-public",
        verification_status: "unverified", finality: "finalized" }] } : { total: 0, limit: 50, offset: 0, items: [] });
    if (path.includes("/transfers") || path.includes("/balance-changes") || path.includes("/transactions"))
      return json(200, { total: 0, limit: 50, offset: 0, items: [] });
    if (path === "/dashboard/summary")
      return json(200, {
        ingestion: { runs_total: ingested ? 1 : 0, runs_by_status: ingested ? { partial: 1 } : {}, balance_changes_stored: 0, blocks_stored: 0 },
        generated_at: now, chains: [chain("ethereum"), chain("solana")], wallets_stored: 0,
        watchlisted_addresses: 0, transactions_stored: 0, transfers_stored: 0, watchlists: watchlists.size,
        open_investigations: 0, findings_stored: 0, recent_findings: [], recent_activity: [],
        providers: { total: 16, rpc_providers: 10, configured: 2, adapters_available: 10, healthy: healthy ? 1 : 0,
          degraded: 0, unavailable: 0, untested: healthy ? 1 : 2, disabled: 0 },
      });
    if (path.startsWith("/wallets?")) return json(200, { total: 0, limit: 50, offset: 0, items: [] });
    const st = /^\/wallets\/(ethereum|solana)\/([^/]+)\/status$/.exec(path);
    if (st) {
      const [, c, a] = st as unknown as [string, string, string];
      const address = c === "ethereum" ? a.toLowerCase() : a;
      const stored = (c === "ethereum" && address === ETH_WALLET) || (c === "solana" && address === SOL_WALLET && ingested);
      const lists = [...watchlists.values()].filter((w) => w.entries.some((e) => e.chain === c && e.address === address.toLowerCase()));
      return json(200, {
        chain: c, address, stored, transaction_count: stored ? 2 : null, transfer_count: stored ? 3 : null,
        first_observed_at: stored ? now : null, last_observed_at: stored ? now : null, last_ingested_at: stored ? now : null,
        data_origin: intel.origin === "offline_fixture" ? "offline_fixture" : "live", classifications: 0, research_runs: 0,
        watchlists: lists.map((w) => ({ id: w.id, name: w.name })),
        investigations: cases.filter((i) => i.subject_chain === c && i.subject_address === address).map((i) => ({ id: i.id, title: i.title, status: i.status })),
      });
    }
    if (path === "/investigations" && method === "GET") return json(200, cases.map((i) => ({ ...i, finding_count: 0 })));
    if (path === "/investigations" && method === "POST") {
      const inv = { id: nextId++, title: String(body.title), description: (body.description as string | null) ?? null, status: "open",
        subject_chain: (body.subject_chain as string | null) ?? null, subject_address: (body.subject_address as string | null) ?? null,
        created_at: now, updated_at: now, findings: [] };
      cases.push(inv);
      return json(201, inv);
    }
    const ir = /^\/investigations\/(\d+)\/research-runs(?:\/(.+))?$/.exec(path);
    if (ir) {
      const id = Number(ir[1]);
      if (!cases.some((i) => i.id === id)) return err(404, "not_found", "investigation not found");
      const links = caseLinks.get(id) ?? [];
      if (method === "POST") {
        if (links.some((l) => l.run_id === body.run_id)) return err(409, "conflict", "already linked");
        links.push({ run_id: body.run_id, note: body.note ?? null, attached_at: now, state: "completed_with_limitations", question: "What kind of wallet is this?", chain: "solana", address: SOL_WALLET, created_at: now });
        caseLinks.set(id, links);
        return json(201, { investigation_id: id, run_id: body.run_id });
      }
      if (method === "DELETE") { caseLinks.set(id, links.filter((l) => l.run_id !== ir[2])); return json(204); }
      return json(200, { items: links });
    }
    const one = /^\/investigations\/(\d+)$/.exec(path);
    if (one) {
      const inv = cases.find((i) => i.id === Number(one[1]));
      return inv ? json(200, inv) : err(404, "not_found", "investigation not found");
    }
    if (path === `/wallets/ethereum/${ETH_WALLET}`)
      return json(200, { chain: "ethereum", address: ETH_WALLET, transaction_count: 2, transfer_count: 3, first_observed_at: now, last_observed_at: now,
        first_seen_source: "publicnode-eth", first_seen_ingestion: "on_demand", first_seen_verification: "unverified", recent_transactions: [], recent_transfers: [] });
    if (path.startsWith("/wallets/")) return err(404, "not_found", "no data is stored for this address");
    if (path === "/watchlists" && method === "GET") return json(200, [...watchlists.values()].map(summary));
    if (path === "/watchlists" && method === "POST") {
      const name = String(body.name);
      if ([...watchlists.values()].some((w) => w.name === name)) return err(409, "conflict", `a watchlist named '${name}' already exists`);
      const w = { id: nextId++, name, description: (body.description as string | null) ?? null, entries: [] };
      watchlists.set(w.id, w);
      return json(201, { ...summary(w), entries: [] });
    }
    const m = /^\/watchlists\/(\d+)(?:\/entries(?:\/(\d+))?)?$/.exec(path);
    if (m) {
      const w = watchlists.get(Number(m[1]));
      if (!w) return err(404, "not_found", "watchlist not found");
      if (path.endsWith("/entries") && method === "POST") {
        const address = String(body.address).toLowerCase();
        if (w.entries.some((e) => e.address === address && e.chain === body.chain))
          return err(409, "conflict", `${String(body.chain)} address ${address} is already on this watchlist`);
        const entry = { id: nextId++, chain: body.chain, address, note: body.note ?? null, added_at: now };
        w.entries.push(entry);
        return json(201, entry);
      }
      if (m[2] && method === "DELETE") {
        w.entries = w.entries.filter((e) => e.id !== Number(m[2]));
        return json(204);
      }
      if (method === "DELETE") {
        watchlists.delete(w.id);
        return json(204);
      }
      return json(200, { ...summary(w), entries: w.entries });
    }
    return err(404, "not_found", "Not Found");
  });
  return { fetchMock, watchlists, cases, caseLinks, attached, labels };
}

function job(): Json {
  return {
    id: 1, chain: "solana", address: SOL_WALLET, status: "partial", requested_limit: 20, started_at: now, finished_at: now,
    providers: ["solana-public"], rpc_calls: 7, transactions_seen: 2, transactions_stored: 1, transfers_stored: 0,
    balance_changes_stored: 0, error_count: 1, coverage: { not_covered: ["signatures older than the bounded window"] },
    message: "1 new transactions, 0 new transfers, 0 new balance changes from 2 seen.", mode: "synchronous",
    errors: [{ occurred_at: now, stage: "sol_tx", item_ref: null, error_code: "not_available", detail: "history not available" }],
  };
}

// ---- investigation workbench fake
type CaseState = { cases: Json[]; evidence: Json[]; hypotheses: Json[]; leads: Json[]; nextId: number };
export const newCaseState = (): CaseState => ({ cases: [], evidence: [], hypotheses: [], leads: [], nextId: 1 });
const CASE_TEMPLATE = {
  case_type: "rugpull", name: "Rug pull", description: "Liquidity removal.", version: "1",
  required_evidence: ["Liquidity removal transaction"], suggested_hypotheses: ["Deployer removed liquidity"],
  initial_leads: ["Trace deployer funding"], analysis_steps: ["Review deployer activity"],
};
function caseResponse(path: string, method: string, body: Json, st: CaseState): { status: number; body: unknown } | null {
  const ts = "2026-01-01T00:00:00Z";
  const make = (kind: keyof CaseState, extra: Json) => {
    const row = { id: st.nextId++, created_at: ts, updated_at: ts, ...extra };
    (st[kind] as Json[]).push(row);
    return row;
  };
  if (path === "/cases/templates") return { status: 200, body: [CASE_TEMPLATE] };
  if (path === "/cases" && method === "GET") return { status: 200, body: st.cases };
  if (path === "/cases" && method === "POST") {
    const c = make("cases", { status: "open", chain: null, summary: null, template_version: "1", created_by: "analyst", closed_at: null, ...body });
    return { status: 201, body: c };
  }
  if (path === "/investigations/run" && method === "POST") {
    const c = make("cases", { title: `Rug pull: ${String(body.target)}`, status: "open", chain: body.chain, summary: null, template_version: "1", created_by: "analyst", closed_at: null, case_type: body.case_type });
    return { status: 201, body: {
      case: c, template: CASE_TEMPLATE, target_type: body.target_type, target: body.target, analysis_run_id: null,
      evidence: [], hypotheses: [], leads: [],
      coverage_gaps: ["No transactions or transfers are stored for this address; ingest it first."],
      required_evidence_unconfirmed: CASE_TEMPLATE.required_evidence, note: "Template hypotheses are unsupported suggestions.",
    } };
  }
  const m = /^\/cases\/(\d+)(?:\/(evidence|hypotheses|leads)(?:\/(\d+))?)?$/.exec(path);
  if (!m) return null;
  const cid = Number(m[1]);
  const c = st.cases.find((x) => x.id === cid);
  if (!c) return { status: 404, body: { error: { code: "not_found", message: "Case not found" } } };
  if (!m[2]) {
    if (method === "PATCH") Object.assign(c, body);
    return { status: 200, body: method === "PATCH" ? c : {
      case: c, evidence: st.evidence.filter((x) => x.case_id === cid), hypotheses: st.hypotheses.filter((x) => x.case_id === cid), leads: st.leads.filter((x) => x.case_id === cid),
    } };
  }
  const kind = ({ evidence: "evidence", hypotheses: "hypotheses", leads: "leads" } as const)[m[2] as "evidence" | "hypotheses" | "leads"];
  if (method === "POST") {
    const defaults: Json = kind === "evidence" ? { payload_json: null, provider_id: null, raw_ref: null, collected_at: ts }
      : kind === "hypotheses" ? { status: "open", confidence: null, evidence_ids: [], created_by: "analyst" }
      : { status: "new", priority: 3, subject_type: null, subject_ref: null, rationale: null, source_evidence_id: null };
    return { status: 201, body: make(kind, { case_id: cid, ...defaults, ...body }) };
  }
  if (method === "PATCH") {
    const row = (st[kind] as Json[]).find((x) => x.id === Number(m[3]));
    if (!row) return null;
    if (kind === "hypotheses" && body.status === "supported" && !((body.evidence_ids ?? row.evidence_ids) as unknown[]).length)
      return { status: 422, body: { error: { code: "invalid_record", message: "a supported hypothesis must cite evidence ids" } } };
    Object.assign(row, body);
    return { status: 200, body: row };
  }
  return null;
}

// ---------------------------------------------------------------- setup (ADR-056)

type SetupState = { secrets: Record<string, { set: boolean; source: string | null }>; stored: Map<string, unknown>; pending: string[]; restarts: number };

export function newSetupState(): SetupState {
  return { secrets: { BIP_PROVIDER_ALCHEMY_ETH_URL: { set: false, source: null }, BIP_TELEGRAM_BOT_TOKEN: { set: false, source: null } }, stored: new Map<string, unknown>(), pending: [], restarts: 0 };
}

const SETUP_SECRETS = [
  { name: "BIP_PROVIDER_ALCHEMY_ETH_URL", group: "Providers", label: "Alchemy (Ethereum)", help: "The full endpoint URL.", applies: "immediately",
    provider_id: "alchemy-eth", chains: ["ethereum"], access: "free_tier", docs_url: "https://www.alchemy.com/docs", terms_url: "https://www.alchemy.com/terms", checkable: true,
    check_path: "/providers/alchemy-eth/health-check", requires_subscription: false },
  { name: "BIP_TELEGRAM_BOT_TOKEN", group: "Alerts", label: "Telegram bot token", help: "From @BotFather.", applies: "after_restart",
    provider_id: null, chains: [], access: null, docs_url: "https://core.telegram.org/bots", terms_url: null, checkable: false,
    check_path: null, requires_subscription: false },
];
const SETUP_SETTINGS = [
  { key: "workers.enabled", group: "Background jobs", label: "Run the background scheduler", help: "Master switch.", kind: "bool", choices: [], contacts_providers: false, value: false },
  { key: "workers.collector_enabled", group: "Background jobs", label: "Ethereum block collector", help: "Reads finalized blocks.", kind: "bool", choices: [], contacts_providers: true, value: false },
  { key: "alerts.telegram_chat_id", group: "Alerts", label: "Telegram chat id", help: "A numeric chat id.", kind: "text", choices: [], contacts_providers: false, value: null },
];

function setupResponse(path: string, method: string, body: Json | undefined, st: SetupState): { status: number; body: unknown } {
  if (path === "/setup" && method === "GET") {
    return {
      status: 200,
      body: {
        secrets: SETUP_SECRETS.map((s) => ({ ...s, ...st.secrets[s.name], updated_at: null, updated_by: null })),
        settings: SETUP_SETTINGS.map((s) => ({ ...s, stored: st.stored.has(s.key) ? st.stored.get(s.key) : null,
          source: st.stored.has(s.key) ? "setup" : "default", updated_at: null, updated_by: null })),
        restart: { available: true, pending: [...st.pending] },
        startup: { overrides_error: null, ignored_keys: [], overridden_by_environment: [] },
      },
    };
  }
  const secret = /^\/setup\/secrets\/(.+)$/.exec(path);
  if (secret) {
    const name = decodeURIComponent(secret[1] ?? "");
    if (!(name in st.secrets)) return { status: 404, body: { error: { code: "not_found", message: "unknown" } } };
    if (method === "POST") {
      const value = String((body as { value?: unknown } | undefined)?.value ?? "");
      if (value.includes("evil")) return { status: 422, body: { error: { code: "invalid_setup_value", message: "Alchemy (Ethereum): host evil.example is not allowed" } } };
      st.secrets[name] = { set: true, source: "setup" };
      if (name === "BIP_TELEGRAM_BOT_TOKEN") st.pending.push(name);
      return { status: 200, body: { name, set: true } };
    }
    st.secrets[name] = { set: false, source: null };
    return { status: 200, body: { name, set: false } };
  }
  const setting = /^\/setup\/settings\/(.+)$/.exec(path);
  if (setting) {
    const key = decodeURIComponent(setting[1] ?? "");
    if (method === "POST") st.stored.set(key, (body as { value?: unknown } | undefined)?.value ?? null);
    else st.stored.delete(key);
    if (!st.pending.includes(key)) st.pending.push(key);
    return { status: 200, body: { key } };
  }
  if (path === "/setup/restart" && method === "POST") {
    st.restarts += 1;
    st.pending = [];
    return { status: 202, body: { restarting: true } };
  }
  return { status: 404, body: { error: { code: "not_found", message: "Not Found" } } };
}

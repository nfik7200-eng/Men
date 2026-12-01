# Architecture Decision Records

Status values: **Proposed** (recommended, awaiting owner approval), **Accepted**, **Superseded**, **Rejected**.
All ADRs below were written on 2026-11-03 and are **Proposed**. None has been approved by the owner yet. "Implemented provisionally" means code follows the proposal, but it can still be changed if the owner decides otherwise.

| ADR | Decision | Status |
|---|---|---|
| 001 | Scope-based acquisition, not a full-chain replica | Proposed |
| 002 | Lakehouse: Parquet+zstd lake (Bronze/Silver/Gold) + PostgreSQL for operational/high-value data | Proposed |
| 003 | DuckDB + Polars for processing; defer ClickHouse | Proposed |
| 004 | Python 3.12, uv, httpx/asyncio, pydantic; ruff, pyright, pytest | Proposed; implemented provisionally in Stage 1 (httpx not yet added) |
| 005 | All external access via the Provider Intelligence Router; registry-driven capabilities | Proposed |
| 006 | Postgres as job/lease queue (`SKIP LOCKED`) and event outbox; Redis only for rate-limit buckets and cache from Stage 3b | Proposed |
| 007 | Baseline provider set (see PROVIDER_REGISTRY §5) | Proposed |
| 008 | Finality-aware statuses and never-delete reorg handling | Proposed |
| 009 | AI out of ingestion path; read-only typed tool API; evidence-cited claims | Proposed |
| 010 | Thin httpx web fetcher; defer Scrapy/Playwright | Proposed |
| 011 | Relocatable storage root with disk guard; separate storage required before scale | Proposed |
| 012 | No self-hosted ETH/SOL nodes in Phase 1 | Proposed |
| 013 | Docker Compose with resource limits for deployment; no Kubernetes | Proposed |
| 014 | Stage 1 package layout and configuration conventions | Proposed; implemented provisionally in Stage 1 |
| 015 | SQLite (via SQLAlchemy Core) as the BIP 0.1 operational store; PostgreSQL deferred | Proposed; implemented provisionally in Stage 1b |
| 016 | FastAPI + React/Vite/TypeScript application moved forward to Stage 1b (was Stages 13/16, Next.js) | Proposed; implemented provisionally in Stage 1b |
| 017 | Provider registry as TOML (stdlib tomllib) instead of YAML; read-only method allow-list; host allow-lists | Proposed; implemented provisionally in Stage 2 |
| 018 | Stdlib HTTPS transport with IP pinning, no redirects and size caps (no httpx/web3/solana SDK) | Proposed; implemented provisionally in Stage 2 |
| 019 | Bounded synchronous ingestion with a single-run lock instead of a job queue | Proposed; implemented provisionally in Stage 2 |
| 020 | Ethereum wallet discovery via Transfer logs over a bounded block window; Solana via signature lists | Proposed; implemented provisionally in Stage 2 |

---

## ADR-001 Scope-based acquisition
**Context.** A full ETH archive is about 2–3 TB on Reth/Erigon. Solana's full ledger is over 400 TB. Free quotas are millions of requests per month, and the VPS has about 8 GB free.
**Decision.** Collect by declarative scopes: contracts, programs, tokens, wallets, event signatures, depth. Chain-wide collection is limited to cheap Tier-0 datasets: headers and slot metadata, plus thresholded transfers.
**Consequences.** Coverage is honest and bounded. Chain-wide analytics, such as total holders for an arbitrary token, are unavailable unless that token is in scope, and reports must state this.
**Alternatives.** Full node (rejected for now: disk). BigQuery full export (rejected: scan quota, paid egress).

## ADR-002 Lakehouse storage
**Decision.** Immutable Bronze Parquet with a provenance envelope. Rebuildable Silver and Gold. PostgreSQL holds checkpoints, coverage, registry state, entities, aggregated edges and findings. Postgres never holds per-transaction chain-wide rows.
**Trade-off.** Parquet needs compaction and manifest discipline. In exchange, storage is cheap and compressed and scales to billions of rows.

## ADR-003 Processing engines
**Decision.** DuckDB (SQL over Parquet) and Polars. ClickHouse is deferred until there is a need for sub-second interactive queries over more than about 10B rows, or for concurrent multi-user analytics.

## ADR-004 Language and tooling
**Decision.** Python 3.12+, uv, httpx (async JSON-RPC), pydantic v2, ruff, pyright, pytest. Web3.py and solders are used only for encoding/decoding and types, not for transport.

## ADR-005 Router as the only egress for chain data
**Decision.** Every chain, dataset and indexer request goes through the router. The router applies capability gates, quotas, breakers, verification and accounting. Intelligence code depends only on chain-agnostic client interfaces.

## ADR-006 Queues
**Decision.** Postgres `FOR UPDATE SKIP LOCKED` for range tasks and leases, so they are transactional with checkpoints. A Postgres outbox table for intelligence events. Redis is introduced at Stage 3b only for shared token buckets and caching.
**Alternative.** Redis Streams for queues. This is deferred because it would split transactional state.

## ADR-007 Baseline providers
**Decision.** As listed in `docs/PROVIDER_REGISTRY.md` §5. It requires the owner to create free accounts. No paid plans.

## ADR-008 Reorgs
**Decision.** Records carry `observed → finalized | orphaned`. Orphaned data is retained. Historical ingestion runs only up to finalized.

## ADR-009 AI boundary
**Decision.** Detectors emit events. Agents consume curated evidence through a read-only typed tool API. Claims must cite evidence IDs. A verifier gates the output. Ollama comes first, through an adapter interface.

## ADR-010 Web fetching
**Decision.** Official APIs and feeds first. A thin httpx fetcher with robots/per-domain limits and change detection. Playwright is used only for allow-listed sites. Scrapy is deferred.

## ADR-011 Storage location
**Decision.** All data lives under a configurable `BIP_DATA_ROOT` (local path or S3-compatible URI). There is a hard BIP byte quota and a free-space guard. The prototype stays at ≤ 5 GB on the VPS. Any larger target requires owner approval. Candidates: an attached volume, a second disk or home server running MinIO, or R2/B2 (paid beyond about 10 GB).

## ADR-012 No self-hosted nodes in Phase 1
**Decision.** No ETH or Solana nodes. Revisit when separate storage of 3 TB+ NVMe exists: a Reth/Erigon archive node would remove most RPC quota constraints for Ethereum.

## ADR-013 Deployment
**Decision.** Docker Compose with explicit CPU and memory limits so existing VPS workloads are protected. Kubernetes is not used.

## ADR-014 Stage 1 package layout and configuration conventions
**Context.** Build Prompt 02 suggested `bip/{config,core,contracts,security,storage}`. The roadmap's Stage 1 row listed `router`, `chains`, `ingest`, `quality`, `process` and `intel` packages as well.
**Decision.**
- Create only packages that contain working code: `config`, `core`, `contracts`, `security` and `storage`. Later packages are added with their stage, never as empty placeholders.
- Settings come only from `BIP_*` environment variables (nested with `__`). `.env` is never read implicitly; local use is `uv run --env-file .env`.
- Contracts are immutable pydantic models with `extra="forbid"` and strict integer types (no bool or string coercion).
- EVM and Solana each get their own record models, sharing only chain-agnostic references: `TxRef`, `ChainPosition`, `AddressRef`, `Provenance`.
- New chains are added as one entry in `KNOWN_CHAINS`.
**Consequences.**
- Unknown `BIP_*` variables are ignored, because provider secret references will share the prefix. This should be revisited in Stage 2.
- Adapters must convert RPC hex and string values to Python ints themselves, since contracts never coerce.

## ADR-015 SQLite as the BIP 0.1 operational store
**Context.** ADR-002 puts operational data in PostgreSQL. Build Prompt "BIP 0.1" asked for a locally runnable app with SQLite and no PostgreSQL/Redis.
**Decision.**
- Use SQLite through **SQLAlchemy Core** (not the ORM). The file lives at `<data_root>/operational/bip.sqlite3`.
- Run with WAL mode and foreign keys on.
- Schema changes go through versioned in-code migrations.
- Core expressions keep SQL dialect-portable, so moving to PostgreSQL later changes the engine URL and migrations rather than every query.
**Consequences.**
- Fine for a single local user. Not for concurrent multi-process writers, or for chain-wide data, which still belongs in the Parquet lake (ADR-002).
- PostgreSQL returns when Stage 3b needs shared state across workers.
**Alternatives.** Stdlib `sqlite3` with hand-written SQL: fewer dependencies, but not portable. Alembic: deferred until there is more than one migration.

## ADR-016 Application stack moved forward
**Context.** The roadmap had the API at Stage 13 and a Next.js dashboard at Stage 16. The owner asked for an integrated, runnable prototype now (BIP 0.1).
**Decision.**
- FastAPI for the API, under `bip/api` (inside the existing package, not a parallel `backend/`).
- React 19, TypeScript and Vite for the UI under `frontend/`, as a static SPA with no server-side rendering.
- Vite's dev and preview servers proxy `/api`, so the browser uses one origin.
**Consequences.**
- No Node server in production: the SPA build can be served as static files.
- Next.js is dropped unless SSR becomes necessary.
- The UI shows real backend state only. Sections whose engines do not exist (flows, opportunities) are clearly marked placeholders.

## ADR-017 Provider registry format and safety rules
**Context.** `PROVIDER_REGISTRY.md` §6 sketched a YAML registry, but YAML would add a dependency.
**Decision.**
- Use `bip/providers/registry.toml`, loaded with the stdlib `tomllib`. Entries are validated by pydantic at startup.
- **Methods:** only methods in a code-level read-only allow-list may be listed. Write and signing methods are rejected.
- **Endpoints:** a built-in URL is allowed only for keyless public providers. Credentialed URLs come from `BIP_PROVIDER_*` environment variables, and their host must match that provider's `allowed_hosts`.
- **Unknowns:** undocumented capabilities and limits are left out, so they load as unknown.
- **Throttle:** `client_rps` is BIP's own politeness throttle and is labelled as such.
- **Consequence:** adding a provider is a data change, and no ingestion code changes.

## ADR-018 Outbound transport
**Decision.**
- A small transport built on the standard-library `http.client`: HTTPS only, the resolved address validated and pinned, TLS checked against the hostname, redirects refused, responses capped by size, timeouts on every request.
- Optional `HTTPS_PROXY` mode for restricted networks. The proxy resolves hosts, so pinning is not possible in that mode, and this is documented.
- JSON-RPC envelopes are validated strictly.
- No web3.py or Solana SDK. Parsing is done by BIP's own pure functions over BIP contracts.
**Trade-off.** The code and its tests are BIP's to maintain. In return it has exact control over the SSRF and size controls, and no new dependency.

## ADR-019 Synchronous bounded ingestion
**Decision.**
- `POST /ingestion/wallet/{chain}/{address}` runs one bounded run inside the request: at most 50 transactions, 150 RPC calls and 90 s by default.
- A process-wide lock allows one run at a time. A second request gets 409.
- Runs, errors and cursors are persisted, so an interrupted run resumes.
**Consequences.**
- The request can take tens of seconds on rate-limited public endpoints.
- A queue (ADR-006, Postgres `SKIP LOCKED`) replaces this when background or bulk ingestion is needed.

## ADR-020 Wallet discovery without an address index
**Context.** Standard Ethereum JSON-RPC has no "transactions by address" method.
**Decision.**
- **Ethereum:** discover activity through `eth_getLogs` for the ERC-20/721 `Transfer` topic with the wallet as sender or recipient, over a bounded recent block window (default 2,000 blocks, chunked and split adaptively). Then fetch each transaction, its receipt and its block.
- **Solana:** use `getSignaturesForAddress`, bounded, newest first, then `getTransaction`.
- Coverage gaps are stored with each run and shown in the UI. On Ethereum these are plain ETH transfers without logs, internal transfers, and activity older than the window.
**Alternatives.**
- Explorer or indexer APIs: need keys, and are planned for Stage 10.
- Block scanning: too costly on free tiers.

## ADR-021 Provider independence by infrastructure group (Proposed)
**Context.** Corroboration is only meaningful if the providers do not share infrastructure. Different provider ids can front the same operator (for example, PublicNode Ethereum and Solana are both Allnodes).
**Decision.**
- Every RPC provider in `registry.toml` must declare `infrastructure = "<group>"`.
- Two providers are independent only when their groups differ.
- Corroboration requires at least two independent groups reporting identical normalized fields.
- The original source counts as one group when its group is declared.
**Consequences.**
- With today's configuration (one keyless provider per chain), corroboration reports `could_not_run`.
- A second, independent provider (free account, owner approval) is required to corroborate anything.

## ADR-022 Intelligence computed on demand from SQLite; no graph database or Parquet yet (Proposed)
**Context.** Stage 3 needs profiles, flows, graphs and detectors. Data volumes are tiny: bounded runs of ≤ 50 transactions.
**Decision.**
- Compute on demand from the operational SQLite tables in pure Python, bounded by `BIP_INTEL__*` limits.
- Persist only analysis snapshots, detector outcomes, findings and leads.
- No NetworkX, Neo4j, DuckDB or Parquet.
**When to revisit (measured triggers).**
- A single wallet analysis exceeds 2 s.
- The graph routinely hits its node or edge limits.
- Stored transfers exceed about 1 million rows.
At that point move analytical reads to Parquet + DuckDB (ADR-005) and keep SQLite for state.

## ADR-023 Reproducible analysis runs keyed by input hash (Proposed)
**Decision.**
- An analysis run is keyed by sha256 over:
  - every input record's identity and effective verification;
  - all intelligence settings;
  - the `as_of` date;
  - the analyzer version.
- Identical inputs reuse the earlier run.
- Detector outcomes are stored for every status.
- Findings get deterministic ids from detector, wallet and supporting evidence, so a refresh never duplicates them.
- Source observations are read-only for the intelligence layer.

## ADR-024 Research leads, not recommendations (Proposed)
**Decision.**
- "Opportunities" are research leads from a published rule (`rising_participation` 1.0.0) with transparent feature contributions.
- They require minimum data, or return no candidate.
- They are labelled "unverified research lead" unless every evidence transaction is corroborated.
- They always carry a "not investment advice" disclaimer.
- No price, return or buy/sell signal is produced.

## ADR-025 Budgeted, manual capability prober built on the router (Proposed)
**Context.** BIP needs evidence about what each provider actually serves before routing work to it, without stressing providers, spending quota or creating accounts.
**Decision.**
- One prober (`bip/providers/prober.py`) reuses the registry, the router (`ProviderRouter.probe`: one request, pinned provider, no retries or failover) and the hardened transport.
- Hard budget ceilings: 8 requests per provider, 48 per run, 90 s, 2 concurrent providers, 5 s timeout, 0 retries, 1 MB per response, ≥ 1 s spacing per provider, one run at a time. Configuration and API callers can only lower them.
- Runs are manual only (API, dashboard button after a preview, `make probe`). There is no scheduler.
- Lookups use hashes and signatures from the provider's own live answers.
- Capability status (supported / unsupported / inconclusive / not_tested) is kept separate from connectivity. Only −32601 means "unsupported". DNS and proxy failures are environment restrictions.
**Consequences.**
- A run tests at most 8 of the 12–14 catalogue capabilities per provider. The rest are explicitly `not_tested` until a targeted run.
- There is no automatic discovery of rate limits.

## ADR-026 Provider reliability needs minimum samples and excludes environment failures (Proposed)
**Decision.**
- Reliability states require ≥ 20 attempts across ≥ 3 runs. Below that the state is `insufficient_data`.
- Environment-blocked attempts are excluded, and a provider with only blocked attempts is `unknown`.
- Median latency needs ≥ 5 samples and p95 needs ≥ 20.
- There is no score and no ranking.
- Consistency checks are stored separately from evidence verification and never change it. Independence follows ADR-021.
**When to revisit.** When real observations exist, calibrate the 0.95 / 0.80 thresholds and decide whether routing should consume these states (Stage 5).

## ADR-027 scikit-learn for wallet classification; rules baseline always on (Proposed)
**Decision.**
- Add `scikit-learn` and `numpy` (CPU-only; about 125 MB in the venv including SciPy) for Random Forest, Isolation Forest, HDBSCAN and calibration.
- Not added: LightGBM, XGBoost, CatBoost or deep learning. These are heavier, and there is no labelled data that could show they add value.
- The deterministic `bip-rules` baseline always runs.
- Models are trained only on request, only past an honest data gate, and are versioned with dataset hashes.
- Synthetic training is opt-in (`BIP_ML__ALLOW_SYNTHETIC_TRAINING`), and its models are always labelled `experimental_synthetic`.
**Risk.**
- Model artifacts are joblib (pickle). They are written and read only inside `<data_root>/ml/models`, and loaded only when the sha256 matches the registry. Files from elsewhere are never loaded.
- scikit-learn has no type stubs, so `bip/ml/backend.py` runs in pyright `basic` mode. All other code stays strict.

## ADR-028 Deterministic research planner; LLM only synthesizes over curated claims (Proposed)
**Decision.**
- Investigations use a fixed (specialist, tool) plan and typed read-only tools scoped to the subject wallet.
- The LLM receives claims as data and may only return interpretations or hypotheses that cite existing claim ids. These pass a screen for instructions, verification claims, identity and financial advice.
- Statuses are assigned by BIP and never by the model.
- Ollama is loopback-only. An OpenAI-compatible provider is optional, and none is the default.
**Consequences.**
- The design is strongly resistant to prompt injection.
- The AI cannot ask for more data mid-run. LLM-driven tool selection would need a new ADR.

## ADR-029 Asynchronous, bounded research runs in-process (Proposed)
**Decision.**
- At most 2 concurrent investigations run in a thread pool inside the API process.
- Every state change is persisted, and cancellation is checked between steps.
- Runs left unfinished at restart are marked failed.
- No queue service is used (ADR-006 still governs any future queue).

## ADR-030 Wallet workspace, grouped navigation and research ↔ case links (Proposed)
**Context.**
- The UI has 11 flat navigation items.
- Flows, Graph, Opportunities and Research depend on a wallet passed in the query string.
- Persisted research runs are not listable.
- Manual cases (Stage 1b) and AI research runs (Stage 5) are not linked.
- The audit is in `docs/FRONTEND_API_MAP.md`.

**Decision.**
- Navigation is grouped Monitor / Explore / Intelligence / Cases / Settings. The owner approved this on 2026-11-06.
- The theme stays dark only (owner decision, 2026-11-06).
- The wallet page becomes a tabbed workspace with path-addressed tabs (`/wallets/:chain/:address/:tab`). Old query-string routes (`/flows?…`, `/graph?…`, `/research?…`) keep working as standalone pages; they do not redirect (implementation ruling, 2026-11-06).
- Research runs get a persisted index and a deep-linkable run page (`/research/runs/:runKey`).
- New additive migration v6: table `investigation_research_runs (investigation_id → investigations.id ON DELETE CASCADE, research_run_id → research_runs.id, note, attached_at, UNIQUE(investigation_id, research_run_id))`; the API addresses runs by their public `run_id`. Deleting a case removes only links; runs and reports are never deleted or rewritten.
- Reports gain feature digest, taxonomy version, as-of and model dataset version, with a `report_version` bump. Older reports show "not recorded"; they are never back-filled from current models.

**Consequences.**
- No new frontend dependencies.
- Existing URLs keep working.
- One additive table.
- Specification: `docs/FRONTEND_ARCHITECTURE.md`.

## ADR-031 Wallet status endpoint and distinct route-not-found code (Proposed)
**Context.**
- `GET /wallets/{chain}/{address}` returns `404 not_found` for a valid but unstored wallet, which shows up as a console 404 on every first visit.
- Unmatched routes return the same `404 not_found`, so the UI cannot tell "nothing stored" from a client/server mismatch.
- Investigation: `docs/FRONTEND_ARCHITECTURE.md` §9.

**Decision.**
- Add `GET /wallets/{chain}/{address}/status`. It returns `200` for any valid address and reports `stored`, counts (`null` when not stored, never 0), related classifications, research runs, watchlists and cases.
- Unmatched routes return `404 route_not_found`.
- The client branches on the error code, not on the status alone.
- The existing endpoint's behaviour is unchanged (backwards compatible).

**Consequences.**
- Global search and the workspace render without expected errors.
- A missing endpoint is shown as an error instead of as "no data".

## ADR-032 Authentication, sessions and access control (Proposed)
**Context.**
- The API had no authentication. The owner wants phone access and requires auth, HTTPS, sessions, rate limits and a protected admin before any public deployment.
- No new dependency is wanted, and the deployment is one process for one person or a small team.

**Decision.**
- `BIP_AUTH__MODE` is `disabled` (local prototype, loopback only: the app refuses to start otherwise) or `required`.
- In `required` mode every route except `/health`, `/auth/login` and `/auth/status` needs a server-side session. Passwords use `hashlib.scrypt`; only a SHA-256 of the session token is stored; sessions expire absolutely and when idle; five failures lock an account.
- Unsafe methods need an `X-CSRF-Token` header matching the session and an allowed `Origin`. The cookie is `HttpOnly`, `SameSite=Strict` and `Secure` by default.
- Roles `viewer`, `analyst`, `admin`. The policy table lives in `bip/api/access.py` and is fail-closed: a mutating route not listed as analyst-level is admin-only.
- Users are created only with `python -m bip.tools.users`; there is no open registration endpoint. Mutating calls and sign-in events go to `audit_log` (no bodies, no secrets).
- Per-client rate limiting (stricter on login). `X-Forwarded-For` is ignored unless `BIP_AUTH__TRUST_PROXY_HEADERS=true`.

**Consequences.**
- Migration v8 (users, sessions, audit_log). The bundled frontend gained a sign-in screen (see implementation evidence); it still works unchanged in `disabled` mode.
- Remote access should use a private network plus a TLS reverse proxy; see `docs/OPERATIONS.md`.

**Implementation evidence (2026-11-10).** `tests/security/` covers login, lockout, CSRF, origin, roles, throttling and audit over HTTP; every provider-contacting route (collectors included) resolves to admin through the fail-closed table, and a test per new route family checks an analyst gets 403. `python -m bip.tools.preflight` refuses an unsafe configuration (authentication off, non-Secure cookie, proxy headers trusted on a reachable bind). The frontend sign-in was built and verified on 2026-11-10: in-memory CSRF token, session restore via `/auth/me`, a TypeScript port of the policy table kept in sync by a test generated from `required_role`, and 116 browser checks in `required` mode at 390x844, 820x1180 and 1366x850 (165/165 with the original 49). Decision basis: implemented under the owner's delegation; still Proposed for owner review.

## ADR-033 Discovery as detectors over stored canonical data (Proposed)
**Context.**
- Discovery must work without a supplied address, within a zero-cost budget and without claiming more than the data supports. Whole-chain indexing needs a data-source and cost decision that has not been made (ADR-012 excludes self-hosted nodes).

**Decision.**
- Detectors read only stored, non-orphaned rows. They emit scored, explainable, deduplicated *signals* (candidates), with cooldown merging, expiry, a per-run cap, and invalidation when evidence is orphaned.
- Scoring is a documented weighted formula; confidence is capped per detector below 1.
- Signals are promoted by a person into a watchlist or a case (as an unverified finding); alerts are in-app only.
- False positives are measured from analyst decisions, and the rate is withheld until 20 signals were reviewed.

**Consequences.**
- Migration v7 (signals, signal_evidence, discovery_runs, alert_rules, alerts).
- Discovery covers only what ingestion already stored. A chain-wide collector is **not built** and needs an approved source, cost estimate and storage target.

**Implementation evidence (2026-11-10).** The catalogue now has ten detectors (large transfers, dormant reactivation, activity burst, new contract, common funding, new pool, new token activity, pool reserve change, holder concentration, Solana new entities), each declaring coverage, limitations, cost and a confidence cap below 1; `RawCandidate.evidence_finalized` lets collector-fed evidence count as finalized without a stored transaction row. Every signal carries an `attribution` block that lists approved labels only. Tests: `tests/discovery/`, `tests/collector/`. Decision basis: implemented under the owner's delegation; still Proposed.

## ADR-034 Evidence-backed relationships and case notes (Proposed)
**Context.**
- The relationship graph was computed on demand; there was no persisted, typed relationship with evidence, and no place for analyst notes or hypotheses.

**Decision.**
- `entity_relationships` (+ `relationship_evidence`) stores `deployed_by`, `funded_by`, `transferred_to` and `interacted_with` built from stored canonical data. The basis is `observed` or `hypothesis`; the schema refuses `verified`.
- A shared first funder is computed on demand as a labelled hypothesis, never stored as an identity link.
- A rebuild invalidates relationships a *complete* scan no longer finds, and nothing after a row-capped scan.
- `investigation_notes` holds notes and hypotheses apart from findings; the case timeline labels each entry's evidential status.

**Consequences.**
- Migration v10. Relationships rest on stored data only, so their coverage equals ingestion coverage.

**Implementation evidence (2026-11-10).** `tests/entities/` exercises relationship rebuilds, reorg invalidation and case notes. Relationships remain observed/hypothesis only (the schema refuses 'verified'); attribution to organisations moved to the separate reviewed-label workflow (ADR-040) instead of widening this table. Decision basis: implemented under the owner's delegation; still Proposed.

## ADR-035 In-process scheduler, backups and retention (Proposed)
**Context.**
- Workers, bounded queues, retries, retention and backups were missing. The VPS is disk-constrained and no new infrastructure is wanted.

**Decision.**
- One daemon thread runs jobs sequentially, records each run in `job_runs`, backs off on failure and is **off by default**.
- Local-only jobs: discovery, relationships, maintenance (retention, WAL checkpoint), backup. The one provider-contacting job (`watchlist_refresh`) has its own switch, is off by default and uses the normal bounded ingestion path.
- Backups use the SQLite online backup API, are integrity-checked, owner-only, size-checked before writing and pruned to the newest few. Restore stays manual.
- SQLite with WAL stays; the assessment and the conditions for leaving it are in `docs/OPERATIONS.md`.

**Consequences.**
- Migration v9. Enabling `watchlist_refresh` is an owner decision about provider usage.

**Implementation evidence (2026-11-10).** Two provider-contacting jobs now exist, `chain_scan` and `solana_scan`, both off by default, both through the single-run ingestion lock and disk guard, and both capped by validators at 150 requests and 90 s. `deploy/` adds a hardened systemd unit that runs the pre-flight check before every start and an off-disk backup timer. Backups, retention and the scheduler are tested in `tests/ops/`. Decision basis: implemented under the owner's delegation; still Proposed.

## ADR-036 Finality upgrade and orphan handling (Proposed)
**Context.**
- Finality labels were written once and never revisited, orphaned data could reach intelligence, and a hash mismatch was only reported.

**Decision.**
- Each ingestion run checks up to five stored Ethereum blocks at or below the finalized height against the canonical hash. A match upgrades the block's transactions to `finalized`; a mismatch marks them `orphaned` (rows kept) and invalidates dependent analyses (stale), signals and relationships in one transaction. Orphaned rows are excluded from all derived reads and labelled in listings.
- Placeholder and receipt-less rows are repaired in later runs, with an attempt limit read from the recorded errors.
- The trust placed in one provider's canonical hash is a stated limitation.

**Consequences.**
- No schema change. A second-provider confirmation before orphaning is a possible hardening.

**Implementation evidence (2026-11-10).** Finalized-only reading is now shared by both collectors: Ethereum reads at or below the `finalized` tag and rejects any log or receipt whose block hash differs from the header it just read; Solana reads at finalized commitment and checks blockhash continuity. In the live runs of 2026-11-09 nothing was rejected and no continuity break occurred. Orphan invalidation of analyses, signals and relationships is covered by `tests/stage2/test_stage1_*.py`. A second provider to confirm an orphaning was not built. Decision basis: implemented under the owner's delegation; still Proposed.

## ADR-037 Solana v1 transactions and token-account coverage (Proposed)
**Context.**
- Solana transaction v1 has been live on mainnet since 2026-09-15, and `maxSupportedTransactionVersion` 0 fails on it. A wallet's signature history omits transfers that only reference its token accounts.

**Decision.**
- Request version 1 and parse legacy, 0 and 1. Discover SPL Token and Token-2022 accounts with `getTokenAccountsByOwner`, scan a bounded number, and report discovery failures and truncation in the coverage manifest. `getTokenAccountsByOwner` is declared for the public endpoint only; other providers are not assumed to support it until probed.

**Consequences.**
- Token-account coverage is bounded (default 5 accounts), and incoming transfers beyond the cap are reported as not covered.

**Implementation evidence (2026-11-10).** Live, on solana-public: version 1 transactions were about 30% of one 25-slot sample (legacy 2,296, v0 2,419, v1 2,012) and the collector's instruction decoder handled all of them (the 59 undecoded were zero-instruction version-1 no-ops). The wallet parser accepts versions legacy, 0 and 1 and token-account discovery is tested offline; neither was exercised on a live wallet. Decision basis: implemented under the owner's delegation; still Proposed. Later the same day a larger scan (about 350 slots, about 100,000 transactions, read-only, at most 141 requests per invocation) caught one real SPL `InitializeMint2`: the decoder produced the mint (9 decimals) and an independent check (a System Program `CreateAccount` of 82 bytes owned by the Token program) matched it one to one. An earlier `InitializeMint2` that produced no discovery was a failed transaction, which the decoder ignores by design. No program deployment or pool initialisation has been seen live.

## ADR-038 Bounded Ethereum block collector (Proposed)
**Context.**
- Discovery detectors only see wallets BIP was asked to ingest, so they cannot surface new contracts or large movements by wallets nobody supplied. Standard RPC has no address index; the only no-index route is reading blocks.

**Decision.**
- `ChainCollector` reads full blocks in order, only up to the provider's `finalized` tag, and keeps contract creations and native transfers of at least `collector.min_native_value_eth` (receipt fetched for each). For the same range it also reads Uniswap v2/v3-style pool-creation factory logs (no address filter, adaptive split) and stores them with their creating transaction in `pool_events` (migration v11, additive). Other transactions are counted and discarded. A cursor in `app_metadata` advances only over fully read blocks. Work per run is bounded by blocks, receipts, an RPC call budget and a deadline, and every run writes a coverage manifest (skipped counts, receipt gaps, what is not covered). It is admin-only, shares the ingestion lock, and the scheduler job is off by default. No raw block payloads are retained.

**Consequences.**
- Cost: about one call per block plus one per candidate (default at most 150 calls per run). Nothing was run against a live provider.
- Coverage is deliberately narrow. ERC-20 activity, DEX/liquidity, holders and Solana need an event source or indexer and stay BLOCKED pending an owner decision on data source and cost.
- Candidates beyond the receipt cap inside one block are a disclosed gap, not retried.
- Version 3 of the collector adds, over the same range: ERC-20 `Transfer` counting per token (`token_stats`), storage of transfers of pooled tokens, and v2 `Sync` reserves of known pools (`pool_reserves`), migration v12. The block loop keeps 60 provider requests in reserve for these feeds, and the cursor moves only after they finish. Counting is guarded by its own block cursor so a rescan never counts a block twice.
- Correction: an earlier note said chain-wide ERC-20 volume exceeds provider limits. That was never measured; the feed splits the window when a limit is hit and must be measured live.
- A pool is an observation that a contract emitted a known event layout; BIP does not verify a DEX, liquidity, price or token legitimacy. Pools beyond `max_pools_per_run` are a disclosed gap.
- Rollback: the code can be reverted; `pool_events` stays unused and nothing is dropped.
- Needs owner approval before it is run against any provider.

**Implementation evidence (2026-11-10).** Live, on publicnode-eth (throwaway database, 110 requests for 20 blocks): about 285 to 750 ERC-20 Transfer logs per block, so the earlier claim that volume exceeds provider limits was wrong. The provider refuses an address-less `eth_getLogs` over several blocks, so the adapter goes block by block and the feed reserve scales with the block count. Contract creations (8) and large native transfers (25) were found; pool creation and `Sync` decoders were then checked on real events: 62 Uniswap v2 `PairCreated` and 14 v3 `PoolCreated` logs over 5,000 blocks all decoded (pools have contract code), 20 real `Sync` logs decoded to plausible reserves, and an end-to-end run over a window containing a real new pair stored the pool and 4 to 7 real reserve updates. That run also showed a TOKEN/WETH pair made every WETH transfer fill the transfer cap, so base assets (WETH9, address from Uniswap's deployments page) and hubs (tokens in 25+ pools) are no longer stored per event. Decision basis: implemented under the owner's delegation; still Proposed.

## ADR-039 Solana finalized-slot collector (Proposed; implemented by delegation of the owner's master goal)
**Context.**
- Discovery of new mints, programs and pools needs block-level reading; `getBlocks` is not in the router allow-list, `getBlock` is.

**Decision.**
- `SolanaCollector` reads finalized slots one `getBlock` at a time (`encoding=json`, versions 0 and 1) and decodes compiled instructions wallet-agnostically in `bip/chains/solana/programs.py`. Only layouts verified against official sources are recognised (SPL Token/Token-2022 `InitializeMint(2)`, upgradeable-loader `DeployWithMaxDataLen`, Raydium AMM v4 `Initialize2`, Orca `initialize_pool`); each is listed with `source_url` and `verified_at`. Cursor plus blockhash continuity; gaps recorded; failing slots given up after `max_slot_attempts`. Migration v13 (`solana_discoveries`).

**Consequences.**
- Each invocation covers seconds of chain (default 10 slots); lag is reported and jumps are recorded as gaps. Never run live; block size on public endpoints is unmeasured and oversize responses become recorded gaps.
- Unverified pool programs are deliberately not recognised.
- Decision basis: the owner delegated ADR decisions in the master goal; this ADR stays Proposed until the owner reviews it.

## ADR-040 Reviewed entity labels and attribution (Proposed; implemented by delegation of the owner's master goal)
**Context.**
- Exchange and entity attribution must be traceable and reviewed (CLAUDE.md principle 11). The existing label store covers wallet classification, not attribution of an address to an organisation.

**Decision.**
- `entity_labels` (migration v14) holds proposals and decisions with an evidence list. Only approved labels appear as attribution. Approval needs a human, a note and human-added evidence; the model's citations alone never suffice; stored transactions and signals cited as evidence must exist; the proposer cannot self-approve when authentication is required. The local model may propose, grounded in stored signals, through `POST /entities/labels/suggest`.

**Consequences.**
- No labels ship with BIP and none are inferred. Until people approve labels every signal is unattributed. The categories describe organisations and protocols, never people.
- Ollama was neither configured nor reachable on 2026-11-09, so the suggestion path is tested with a synthetic provider only.

**Revision after independent review (2026-11-10, ADR-038 to ADR-040).** Two read-only reviewers (correctness and security) found real defects in the first implementation; all were reproduced by tests and fixed. The cursor no longer advances over a block whose receipts were cut off by a cap, feeds always run for the blocks already completed, a block that keeps failing is given up as a recorded gap, token counts and their cursor are written in one transaction, a reverted contract creation is not a deployment, the call reserve is computed from the configured caps and validated at load, Solana "block not available" is retried instead of treated as a skipped slot, only trusted factories feed transfers and reserves, discovery rows are never dropped by the transaction cap, decoders only look at short data of programs they know, manifests are redacted, and the person who asked the model for a label cannot approve it. Not changed: a Unix-socket listener (README, known limits).

**Addendum (2026-11-10, ADR-032).** The security review's remaining finding, that any local process can reach a loopback TCP listener and spoof the client address, is closed by `BIP_API__UNIX_SOCKET`: the API can listen on a socket created 0660, reachable only by the proxy's group. uvicorn `chmod`s its own sockets to 0666, so BIP binds the socket itself. The TCP listener remains for local development.


---

## ADR-041 BIP-owned ingestion checkpoints and coverage ranges (Proposed; Stage 1 of the five-stage programme, 2026-11-13)
**Context.**
- The audit for Stage 1 found that collector progress lived in `app_metadata` string keys (`collector:<chain>:last_*`) and coverage gaps in a capped JSON list. Nothing separated live from historical progress, gaps were not linked to a provider or a decoder version, and "never read", "read and empty", "provider down" and "given up" could not be told apart in storage. ADR-019 (wallet cursors) and ADR-038/039 (the collectors) did not cover this.
- No existing ADR is changed by this one.

**Decision.**
- Migration v16 adds two tables (additive; the old keys are kept and still written):
  - `ingestion_checkpoints`, keyed by `(chain, network, stream, direction)`. `direction` is `live` (forward toward the head) or `historical` (backward toward `boundary`), so the two progress independently. `cursor` is a block number on Ethereum and a slot on Solana (`position_kind`). Providers are provenance (`last_providers_json`), never part of the key. A failure changes `status` (`stalled`, `blocked`) and `last_error_category`, never the cursor. The cursor moves only in its own direction, so a rescan cannot lose progress. `cursor_hash` always belongs to `cursor` (`NULL` when that position has no known hash, for example a given-up block or a skipped slot). Each run sets `running` at its start and `finish_run` turns a still-running status into `idle` and stores `head_seen`, the head that run observed. `skip_to` moves a live cursor over deliberately unread positions and records them as `skipped` in the same transaction, without claiming a committed batch. `set_boundary` gives a historical checkpoint its end; reaching it sets `complete`.
  - `coverage_ranges`, with status `processed`, `confirmed_empty`, `incomplete`, `failed`, `skipped` or `provider_unavailable`, plus provider, decoder version, attempts and a redacted reason. Rows with the same meaning that touch or overlap merge into one, so a rescan adds nothing. A `processed` range sets `resolved_at` on the `failed`, `skipped` and `provider_unavailable` rows it fully covers; they stay as history and leave the gap list. `incomplete` is never resolved that way: it qualifies a processed read of the same positions. A range with no row is *not observed*; a range beyond the live cursor is *not yet processed*; neither is ever shown as empty.
- `bip/db/checkpoints.py` (`CheckpointStore`) is the only writer. Both collectors write coverage and the checkpoint after the batch's data is committed, and before the legacy key, so a crash in between means an idempotent rescan.
- The migration copies existing collector cursors and gap lists in, labelled decoder version `pre-v16`, with reasons redacted. A hash is copied only when it provably belongs to the cursor (Solana's key records its slot; Ethereum's does not, so it is left `NULL`). The seeding uses frozen literals on purpose: a migration must not change behaviour when collector constants or wording change later.
- Read-only routes: `GET /ingestion/checkpoints`, `GET /ingestion/coverage/{chain}`. Lag is `head_seen - cursor`, the head the last run stored; a status read never contacts a provider.

**Consequences.**
- Two sources of the collector cursor exist until Stage 2 moves the collectors to read the checkpoint table. They can only disagree if someone edits `app_metadata` by hand; the checkpoint never moves backward because of that.
- Stage 2 historical backfill and recovery workers can use `direction='historical'` and the gap statuses without another migration.
- Not done here: wallet ingestion (`wallet_cursors`) is not moved into this table, and nothing reads `provider_unavailable` yet (the collectors stop and stall rather than move past an outage).

## ADR-042 Circuit breaker derived from persisted provider state (Proposed; Stage 1, 2026-11-13)
**Context.**
- `router.circuit_breakers_enabled` existed in settings but nothing read it. A provider with many consecutive failures was only ranked lower and still tried, and the router's in-memory cooldowns are lost on restart.

**Decision.**
- When the flag is on (the default), routine routing skips a provider once `rpc.circuit_failure_threshold` (default 5) consecutive failures are recorded, until `rpc.circuit_open_s` (default 120 s) has passed since the last one. Then exactly one call is let through (half-open), using an in-memory trial token per provider held under the router lock and expiring after the request deadline. A success resets the count and closes the circuit; a failure reopens it. Only `ProviderRouter.call` claims the token, and only for the provider it is about to send to; listing eligible providers (the corroborator does this before its pinned calls) never claims one. If every candidate's trial is held by another caller, the call fails with "no eligible provider".
- The state is derived from `provider_checks` (persisted), so it survives a restart. No new table.
- Capability probes and admin health checks bypass it, so an operator can still test a provider whose circuit is open. Their failures count in the same `consecutive_failures`, so a failed admin probe can extend an open window (by at most `circuit_open_s`). Accepted: probes are admin-only and bounded.
- `GET /system/budgets` reports the per-run budgets, retry policy, circuit policy, storage limits and scheduler switches. It states that provider quotas are not tracked across runs.

**Consequences.**
- With only one keyless provider per chain, an open circuit means the collectors report `blocked` for up to two minutes instead of hammering a failing endpoint. The checkpoint keeps its place.
- Persistent per-provider quota accounting is still missing (Stage 2).

---

## ADR-043 Bounded historical backfill, gap recovery and per-direction pause (Proposed; Stage 2, 2026-11-13)
**Context.**
- The live collectors only read forward. Stage 2 asks for bounded history (targets of about 180 days of Ethereum and 90 days of Solana), independent live and historical control, and recoverable gaps, without full-chain replication and without new infrastructure.

**Decision.**
- `bip/ingest/backfill.py` adds two workers. **`Backfill`** reads a small window (default 10 positions, at most 100 calls and 60 s per run) *backward* on the same `collector` stream, with `direction='historical'` (ADR-041).
  - **Start:** it waits until live collection has started. Its first anchor is the lowest processed position, so no range between the two directions goes unrecorded.
  - **Boundary:** set once from the target days times an estimated rate (7,200 blocks/day, 216,000 slots/day). The basis is recorded on the checkpoint.
  - **Cursor:** moves down only after the window's data and event feeds are committed. A block that does not fit the receipt cap, or the call budget kept for the feeds, ends the window and starts the next run. It is never half-stored behind earlier blocks.
  - **Failures:** a position that keeps failing becomes `failed` after `max_attempts`. An outage stalls the run with the cursor unchanged.
  - **Missing history:** if the provider that answered does not serve a position, every other eligible provider is asked once, pinned. The one that has it serves the rest of the run, receipts and logs included, because a pruned node's empty log answer would look complete. A provider failing during that fallback makes the read transient, never "no history".
    - A position nobody serves (Ethereum null block, Solana `-32001`/"cleaned up") is recorded `provider_unavailable` and the run stops `blocked`, rather than shortening the period.
    - Solana's `-32009` ("skipped, or missing in long-term storage") cannot tell a skipped slot from pruned history. Such a slot is recorded `provider_unavailable` with that ambiguity stated, and passed. A window in which nothing is readable is treated as the floor.
- **`GapRecovery`** re-reads a few positions of unresolved `failed`, `skipped` and `provider_unavailable` ranges. A success resolves the gap. It never moves a checkpoint.
- **Same scope as live:** both run the same per-block scan and event feeds as the live collectors, so `processed` means the same thing whoever wrote it.
  - The token-statistics feed counts only positions above its own cursor, so a backward window stores transfers but never recounts.
  - With the token scan off, allowlisted tokens are read with an address filter.
- **Live priority:** both wait (`deferred`) while the live checkpoint is running (a `running` status older than 180 s counts as a crashed run), or is more than `max_live_lag_blocks` / `max_live_lag_slots` behind as of its last run.
  - Their jobs are registered after the live jobs and share the single ingestion lock.
  - A job that finds the lock held retries after a minute, not a full interval.
- **Pause:** a new checkpoint status `paused`, set per chain and direction through admin endpoints. It survives in-flight status updates and is re-checked right after a run starts. Pausing `historical` also pauses recovery. The live and historical directions are independent.
- **Defaults:** scheduler jobs `ethereum_backfill`, `solana_backfill`, `ethereum_gap_recovery` and `solana_gap_recovery` are off by default, behind their own switches. Manual admin endpoints: `POST /ingestion/backfill/{chain}`, `POST /ingestion/recovery/{chain}`, `POST /ingestion/streams/{chain}/{direction}/pause|resume`.

**Consequences.**
- History older than the configured providers serve is visible as `provider_unavailable` with a reason, never silently missing.
- The estimate-based boundary is approximate.
- At 10 blocks per run, 180 days of Ethereum is about 130,000 runs. Reaching the targets needs either much larger runs or a bulk source (BigQuery, Old Faithful), which is an owner decision.
- Coverage rows split when providers alternate, and resolved gaps are kept. There is no compaction yet.
- Not done: WebSocket subscriptions (live stays bounded polling), BigQuery or Old Faithful sources (catalogue only), and per-event multi-provider observations.

## ADR-044 BIP's own per-provider daily request counts and optional budgets (Proposed; Stage 2, 2026-11-13)
**Context.**
- Provider quotas were tracked only per run, and quota figures in the registry were partly search-derived.

**Decision.**
- **Usage table:** migration v17 adds `provider_usage_daily`. The router counts every attempt it records (requests and failures) per provider per UTC day.
- **Budgets:** `rpc.daily_request_budgets` (empty by default) caps requests per provider per day. A provider at its cap is skipped in routing before anything is sent. The operator sets the caps from the provider's documented quota; BIP never assumes one.
- **Visibility:** `GET /system/budgets` shows the caps and today's counts.
- **Registry:** entries for Ankr, Alchemy, Infura, Helius, Solana public RPC, PublicNode, Etherscan and BigQuery were re-checked against official pages on 2026-11-13 (documentation basis `official_docs` with sources). Ankr's 1,000-block and Alchemy Free's 10-block `eth_getLogs` ranges are now structured limits. Terms that restrict bulk collection (PublicNode, Solana site terms, Etherscan Free) are recorded. Blockscout is added as a catalogue-only indexer.

**Consequences.**
- The counts are BIP's own requests, not the provider's billing units: compute-unit and credit plans weigh methods differently.
- Per-method weighting is not modelled.

---

## ADR-045 Intelligence memory: entity registry and append-only fact history (Proposed; Stage 3, 2026-11-13)
**Context.**
- Stage 3 asks BIP to retain evidence-backed knowledge about entities and to evolve it without losing history.
- The audit found that only wallets had a persistent row. Classifications were versioned (`wallet_classifications`), but everything else was derived on read or overwritten in place: signals, relationships and labels.

**Decision.**
- **Schema:** migration v18 adds `entities` and `entity_facts`.
  - **Identity:** one entity per chain address. Two addresses are never merged because they behave alike.
  - **Kind:** moves only toward better evidence (a wallet becomes a contract once a deployment is observed), and that change is itself a fact.
  - **Facts are append-only:**
    - the same value raises `confirmations`, or does nothing when the same source repeats;
    - a different value appends a `changed` fact that supersedes the old one;
    - approved labels of different categories append a `contradiction`, and both stay visible;
    - a label no longer approved becomes `outdated`;
    - a fact resting on an orphaned transaction becomes `invalidated` inside the existing reorg path (`observations._invalidate_derived`).
  - **Evidence:** every fact carries an evidence class (observed, statistical, heuristic, hypothesis, reviewed), its source table and the transaction it rests on.
- **`MemoryService.refresh(chain)`:** reads only the local database, per source (deployments, transfers, pools, Solana discoveries, signals, funding relationships, classifications, labels).
  - **Cursors:** append-only sources (transfers, pools, discoveries, classifications, new signals) use an id cursor. Sources whose rows change in place (deployment rows upgraded in place, relationships, labels, signal statuses) use a rotating window, so no row is starved by the cap.
  - **Transactions:** each source is one transaction (rows, facts and cursor together). Entities whose measurements must be recomputed are queued durably and carried past the per-run cap (default 500).
  - **Concurrency:** a lock refuses concurrent refreshes (409).
  - **Funders:** each funder of a wallet is its own fact.
  - **Reorgs:** a reorg also reverts kind upgrades that rested on the orphaned transaction, and queues the affected addresses for recompute.
  - Activity is recorded as levels (powers of two), so history records changes in behaviour, not every transfer.
- **Access:**
  - Read: `GET /entities/memory/search` and `GET /entities/memory/{chain}/{ref}`. The latter returns facts, history, contradictions, counterparties, relationships with evidence, and the candidates naming the entity with their review state.
  - Refresh: `POST /entities/memory/refresh/{chain}`, for analysts, since it uses local data only.
  - Job: `memory_refresh` is off by default.

**Consequences.**
- Memory is only as complete as the stored data. A wallet's measurements are BIP's stored counts, not its on-chain totals.
- Contradiction detection covers reviewed labels only, not classifications against labels.
- Facts are kept forever; there is no retention yet.

## ADR-046 Candidate review lifecycle and bounded relationship expansion (Proposed; Stage 3, 2026-11-13)
**Context.**
- Candidates (signals) had only machine statuses and a free-text note.
- Discovery could not start from entities nobody named except through the fixed detectors.

**Decision.**
- **Review:** `signal_decisions` (v18) records every human decision: from-state, to-state (new, pending_review, accepted, rejected, monitoring, investigating, archived), a required reason code (plus a note for "other"), the actor from the session, and the time.
  - The review state is the latest decision. It is separate from the machine status, and accepting a candidate never makes it a fact.
  - Existing dismiss and promote actions record `rejected`, `monitoring` or `investigating`.
  - Routes: `POST /signals/{id}/review` (analyst), `GET /signals/{id}/decisions`, a `review_state` filter on `GET /signals`, and the review state on each signal.
- **Expansion:** `ExpansionEngine` runs named policies (`shared_neighbourhood`, `deployer_network`) from seeds BIP chooses: subjects of strong or reviewed candidates, or recent deployers.
  - It walks stored, active relationships both ways, bounded by depth (at most 3, default 2), entities reached, relationship rows read and seeds.
  - **Seeds:** the chosen seeds are expanded every run, so two seeds can meet within one run. A seed counts for an entity only within the depth limit, and is passed on when it reaches an entity late.
  - **Cooldown:** `discovery_examined` records whose edges were read. Within its cooldown, an intermediate entity is not read again (busy hubs), but it can still be reached and become a candidate. The log is written only after the candidates are stored.
  - An entity reached from two or more seeds becomes a normal discovery signal through `DiscoveryService.run_producer`, with the same scoring, deduplication, cooldown and alerts. It is labelled a hypothesis with confidence capped at 0.4, and its explanation lists the seeds and paths.
  - It is local-database only and never contacts a provider.
  - Routes: `GET /discovery/expansion` (policies, budgets, runs) and `POST /discovery/expand/{chain}`, for analysts and under the discovery lock.
  - Job: `discovery_expansion` is off by default.

**Consequences.**
- Expansion sees only relationships the builders stored. Shared links are leads, not proof of common control.
- Older candidate tables (`opportunity_candidates`, `anomaly_observations`) are not merged into this lifecycle yet.

## ADR-047 Audit repairs: censored funder links, newest-window rebuilds, as-of discovery (Proposed; Stage 3 repair, 2026-11-13)
**Context.**
The Stage 3 verification audit found three correctness problems.
- Funder links were labelled observed although collectors store only native transfers above a threshold.
- Capped relationship rebuilds re-read the oldest rows forever.
- Detectors anchored on the current time, so backfilled history could never produce candidates.

**Decision.**
- **Funder links:**
  - `funded_by` relationships carry basis `hypothesis` and a note naming the collector threshold.
  - The memory fact signature includes the basis, so a re-labelled link supersedes the old fact (history kept).
  - Funding and large-transfer explanations state the censoring.
- **Rebuilds:**
  - A capped rebuild reads the newest `max_rows_scanned` rows.
  - A capped scan invalidates nothing, never lowers weight or confidence, never moves first-seen later, and appends evidence (newest 20 kept).
  - A funder is proposed from a capped window only for a recipient with no stored inbound transfer outside the window.
- **As-of discovery:**
  - `DiscoveryService.run(chain, as_of=...)` and an optional `as_of` on `POST /discovery/run` make every detector window end at that time; every detector query has an upper time bound.
  - Detectors that read current-state tables (`new_token_activity`, `holder_concentration`) are skipped and listed under `not_evaluable_as_of`.
  - Signals keep wall-clock creation, expiry and cooldown, and carry `evaluated_as_of` in their explanation. No alerts are raised.
  - `as_of` must be time-zone aware, not in the future and within `discovery.as_of_max_days` (default 365).
  - It is manual and runs under the discovery lock. Nothing triggers it automatically from backfill.

**Consequences.**
- Existing observed funder facts are superseded once on the next memory refresh.
- Weights from capped scans are lower bounds.
- An as-of run and a live run over overlapping windows can open separate signals for one funding event or activity burst. Their dedup keys include a date. Other detectors key on transactions or subjects.
- Feed freshness counts live detector passes only (amended 2026-11-14, see ADR-048). As-of and expansion runs are reported separately as `last_historical_run_at` and `last_expansion_run_at`, so neither makes live discovery look fresh.
- Approval of this ADR is pending with the owner.

## ADR-048 Fail-closed write protection with sign-in off; live-only feed freshness (Proposed; Stage 3 close-out, 2026-11-14)
**Context.**
- With `auth.mode = disabled` (the default, loopback only) there is no session and no CSRF token.
- Any web page the operator visited could send a simple cross-site POST to `127.0.0.1` and start provider collection, which uses up quota.
- A DNS-rebinding page could also read local data, because the `Host` header was never checked.
- Separately, as-of and expansion runs refreshed the feed's freshness time.

**Decision.**
- **Write proof (fail closed).** In disabled mode every POST, PATCH and DELETE needs a non-empty `X-BIP-Client` header (403 `client_proof_missing` otherwise).
  - A page on another site cannot add a custom header without a CORS preflight, and the preflight is granted only to the exact `api.cors_origins`.
  - The frontend sends `X-BIP-Client: web`. Scripts add `-H 'X-BIP-Client: cli'`.
- **Origin.** An `Origin` header outside the exact allowlist (or the request's own loopback origin) is refused (403 `origin_denied`), as is `Sec-Fetch-Site: cross-site`. There is no prefix or wildcard matching.
- **Host.** Every TCP request in disabled mode needs a loopback host, or one listed in the new `api.allowed_hosts` (403 `host_denied`). This blocks host spoofing and DNS rebinding for reads too.
  - A Unix-socket connection skips the host check, because only the local proxy can open the socket and it routes by host itself.
  - The test environment also accepts the test client's `testserver` host.
- **Required mode is unchanged:** session, CSRF token and origin allowlist.
- **Codespaces exception.** The dev preview adds exactly `https://$CODESPACE_NAME-5173.$GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN` to its origins, and Vite's `allowedHosts`, only when those variables are set. The preview runs in required mode.
- **Freshness.**
  - Discovery runs record `kind` (`live`, `historical`, `producer`). Older rows are classified from their summaries.
  - The feed's freshness counts finished live passes only, and reports historical and expansion runs separately. Health uses the last live pass.
  - A run that crashes outside the per-detector guard is closed as `failed` instead of being left `running`.

**Consequences.**
- Existing scripts that POST without the header get 403 until they add it. The documented `curl` example and the e2e helper were updated.
- A LAN or reverse-proxy setup in disabled mode must list its host name in `BIP_API__ALLOWED_HOSTS`.
- Approval of this ADR is pending with the owner.

## ADR-049 Review lifecycle v2 and human ground truth (Proposed; Stage 4, 2026-11-14)
**Context.**
- Stage 3 review had seven states with no transition rules, so any reason could go with any state.
- It had no duplicate link, no corrections and no way to turn decisions into labels.
- The owner chose: rename `accepted` to `confirmed`; one human decision makes a label; disagreement holds the example out.

**Decision.**
- **Schema (v19).** `signal_decisions` is rebuilt, because SQLite cannot change a CHECK constraint in place.
  - The rebuild runs only when the stored table still has the v18 constraint, and in one transaction.
  - Every row is copied unchanged, ids included.
  - Each signal whose latest decision is `accepted` gets one appended `accepted -> confirmed` row (`state_renamed`, by `system:migration-v19`).
  - New columns: `duplicate_of`, `correction`, `wallet_label`, `definitions_version`.
  - `accepted` stays in the constraint only so historical rows remain valid. It is read back as `confirmed`, accepted as an input alias, and never written.
- **States:** new, pending_review, investigating, monitoring, confirmed, rejected, duplicate, insufficient_evidence, archived.
- **Transitions.**
  - An explicit table governs moves. Finished states can only be reopened, to `investigating` with reason `reopened`.
  - A different reviewer may record the opposite confirmed/rejected outcome (a second opinion).
  - `dispute_resolved` settles a disagreement.
  - Each state allows only fitting reasons.
  - A duplicate names the candidate it duplicates. A confirmation may carry a taxonomy wallet label, which is stored as an `analyst_reviewed` wallet label (`synthetic` unless the data is real).
  - Dismiss and promote check the move first, and refuse visibly instead of acting without a review record.
- **Ground truth.**
  - One human confirmed (1) or rejected (0) decision in the current review round makes a label.
  - `system:`, `ai:` and `signal:` actors never count.
  - Different outcomes from different reviewers make the candidate `disputed` (excluded) until a `dispute_resolved` decision.
  - Only a database marked `data_origin = live_network` yields labels (fail closed).
    - An unmarked database at a normal launch takes the operator's `BIP_DATA_ORIGIN` when it is set.
    - Otherwise it is marked `live_network` only if it is empty, and `unknown` if it already holds data. A seeded or copied database is never assumed real.
    - An existing marker is never overwritten. Fixture tools mark theirs `offline_fixture`; test apps mark nothing.
  - `dispute_resolved` is accepted only while the current round is actually disputed.
  - A second opinion (the opposite outcome without reopening) is open only to a reviewer who has not yet given an outcome in that round.
  - When a candidate stops being confirmed, any wallet label its confirmation fed gets a `rejected` review, so it leaves the training data and stays on record.
  - Label definitions are versioned in code (`DEFINITIONS_VERSION`), and each decision stores the version.
- **History.** Entity labels gain an append-only `entity_label_events` history (v19), so re-proposing a rejected label keeps the rejection.

**Consequences.**
- With sign-in off every reviewer is `local`, so disagreement cannot be recorded. The UI says so.
- Old API clients sending `accepted` keep working.
- Approval of this ADR is pending with the owner.

## ADR-050 Candidate ranking: point-in-time features, rule baseline, gated supervised model (Proposed; Stage 4, 2026-11-14)
**Context.**
- Stage 4 asks for advanced ML without leakage and without fabricated training.
- There are no verified labels yet.
- The signal row is refreshed by later runs (score, explanation, merged events), so reading it later leaks the future.

**Decision.**
- **Snapshots.** `signal_feature_snapshots` (v19) stores each candidate's features once, at creation, from data at or before its `observed_at`.
  - Features: rule inputs, subject history, relationship degree, and shared-funder cluster size.
  - Status, review state and expiry are never features. A failed snapshot is logged and never blocks discovery.
- **Splits** are chronological and grouped by (chain, subject), 60/20/20, so no subject sits in two splits.
- **Scorers.** All are pure Python and deterministic.
  - The rule score is the baseline.
  - An unsupervised anomaly score uses robust z-scores against up to 500 *earlier* candidates of the same chain, and reports nothing below 10.
  - Graph and cluster features are included.
  - An L2 logistic regression is trained per ready chain only when it has at least `ml.ranking_min_labels_per_class` (default 50) confirmed and rejected labels each. Otherwise it is `not_ready`.
    - The chain's own training slice must also hold at least half that many of each class.
- **Missing data** stays missing (principle 8).
  - A feature with no data is `None`; for example, a subject with no earlier stored transaction has no age, not age 0.
  - The anomaly score skips features the candidate lacks, and those with fewer than 10 known earlier values.
  - The logistic model imputes the training mean (zero contribution) and records how many values were imputed.
  - Drift compares known values only.
- **Ties** in scores are ranked with negatives first, so a metric never depends on input order and a tie never flatters a scorer.
- **Explanations** carry `evidence_class: statistical_signal`. They use the newest stored model, even when a later run had none.
- **Metrics** on the test split, with a threshold chosen on validation:
  - precision, recall, F1, PR-AUC, precision@10 and @25, Brier score with reliability bins, false-positive volume, and per-chain results;
  - PSI drift between the training window and the latest 200 candidates.
- **Runs.** Each run is stored in `signal_ranking_runs`, with data windows, feature and ranker versions, a dataset hash and model parameters.
  - Synthetic labels are accepted only by an internal test path, marked experimental and never stored.
- **API and UI.**
  - `GET /ml/signal-ranking`, `POST /ml/signal-ranking/evaluate` (analyst, analysis lock), the runs listing and detail, and `GET /signals/{id}/ranking` (explanations).
  - The Models page and the signal page's ranking panel.
  - The model never confirms, rejects or triggers anything; human review stays authoritative.
- **Wallet classifier.**
  - Test-split evaluations now include PR-AUC, precision@10 and a rule-baseline comparison for rule-detectable labels.
  - Review confirmations with a wallet label feed its training labels.

**Consequences.**
- Until enough real labels exist, only the baseline and the unsupervised score are available, and supervised ranking is reported not ready.
- Candidates created before v19 have no snapshot and are excluded.
- Graph features are approximate, because relationship rows change after the fact.
- Approval of this ADR is pending with the owner.

## ADR-051 Renumber local migrations 6/7 to 20/21 and repair affected databases; analyst grant for cases and curation (Proposed; merge repair, 2026-11-21)
**Context.**
- The local Detective line numbered its cases tables as migration 6 and `curation_feedback` as migration 7.
- Upstream `9765710` already used 6 (`investigation_research_runs`) and 7 (signals, signal evidence, discovery runs, alert rules, alerts).
- `migrate()` skips every version at or below the highest recorded one.
- `ANALYST_WRITE` in `bip/api/access.py` is fail-closed and predates the cases and curation routes, so their writes required admin.

**Decision.**
- **Renumbering.** The local migrations became 20 (cases, evidence, hypotheses, leads) and 21 (`curation_feedback`). Upstream keeps 6 and 7. Why: upstream's numbers may already be recorded in other databases, so they cannot move.
- **Upgrade consequence.** A database built on the pre-merge local line has versions 6 and 7 recorded with the local meaning. A plain upgrade would skip upstream's 6 and 7, leaving research links, signals, discovery runs and alerts without tables ("no such table").
- **Repair.** Migration 22, "repair databases from the pre-merge local line", runs `create(checkfirst=True)` for every table in `V6_TABLES + V7_TABLES`. It is additive and idempotent. Migrations 8 to 19 never alter those tables, so creating them late is safe. `SCHEMA_VERSION` is 22.
- **Analyst grant.** Analysts may write `/cases/*` and `/curation/feedback`, mirrored in `frontend/src/auth/access.ts`. Why: the access module's docstring lets analysts change cases, and curation statistics are defined as analyst verdicts. Everything else stays fail-closed.

**Consequences.**
- Databases from either line upgrade to 22 with all tables present.
- Version rows 6 and 7 in a repaired local-line database keep their local descriptions.
- The analyst grant widens what analysts can do. Approval of this ADR, including that grant, is pending with the owner.

## ADR-052 Widen the free RPC pool and keep Dune and Bitquery catalogue-only (Proposed; provider expansion, 2026-11-21)
**Context.**
- The router needs more independent free Ethereum and Solana sources than the existing PublicNode, Ankr, Alchemy, Infura, QuickNode and Helius entries.
- An owner review proposed Dune for SQL validation and Bitquery behind an adapter during its trial.
- Registry facts (checked 2026-11-21): Dune's free plan has no API access (API needs a 7-day trial or a plan from $65/month); Bitquery offers only a 7-day trial (1,000 API points, real-time only; paid plans from $29/month billed annually).
- Unverified, not recorded in the registry: the owner's 2026-11-21 provider review reports that Dune's lower plans are for internal use and Bitquery's $49 Personal plan is non-commercial. To be confirmed before any paid plan is approved.

**Decision.**
- **Wider pool.** Register Validation Cloud (Ethereum and Solana), Ankr Solana, Dwellir (Ethereum), BlockPI and NodeReal as adapter-backed RPC entries; InfStones, Chainbase and Routescan as catalogue entries. Each is unconfigured until the owner creates a key (`docs/PROVIDER_ONBOARDING.md`). Facts are `search_derived` leads until a key probe confirms them.
- **No Dune or Bitquery adapter** until the owner approves a paid plan or trial. Why: a 7-day trial cannot sustain ingestion, a free plan without an API cannot serve it, and both break the $0 target (CLAUDE.md section 2.1). They stay in the registry as catalogue entries marked "do not configure" so the decision stays visible.
- **Hybrid architecture unchanged.** BIP's own ingestion stays the source of truth; indexed providers (Chainbase, Routescan, Etherscan, Blockscout and others) are enrichment and backup, which already matches `docs/DATA_ARCHITECTURE.md`.

**Consequences.**
- No new code path: all additions are registry data plus tests that check the entries.
- Independence between the new providers is not established: operators differ, but upstream sharing cannot be ruled out. Cross-provider agreement is counted only per the registry's `infrastructure` rule.
- Ankr Solana may need a paid plan (the docs conflict); if the probe fails it stays unconfigured.
- Approval of this ADR is pending with the owner.

## ADR-053 Refuse unknown BIP_ environment variables and verify EIP-55 checksums on input (Proposed; hardening, 2026-11-22)
**Context.**
- `CURRENT_STATE.md` listed two known limitations. First, an unknown `BIP_*` variable was silently ignored: pydantic-settings drops unknown top-level prefixed variables even with `extra="forbid"`, so a typo such as `BIP_AUTH_MODE` (one underscore) fell back to the default. Second, EIP-55 checksums were not verified, because the stdlib has no Keccak-256.
- No dependency may be added without approval, and the environment has no Keccak library.

**Decision.**
- **Keccak.** A pure-stdlib Keccak-256 lives in `bip/core/keccak.py`. Its permutation and absorption are tested against `hashlib.sha3_256`, which is the same sponge with padding byte `0x06` instead of `0x01`, across block boundaries.
- **Checksums.** `evm_address` rejects mixed-case input whose EIP-55 checksum is wrong. Single-case input carries no checksum and is accepted. Stored and emitted addresses stay lower-case.
- **Unknown variables.** `load_settings` refuses unknown top-level `BIP_*` names and lists the names only, never the values. A name is known when:
  - its segment before `__` is a `Settings` field;
  - it starts with `BIP_PROVIDER_`, `BIP_LIVE_` or `BIP_E2E_`;
  - it is `BIP_NEW_PASSWORD` or `BIP_API_URL`;
  - it equals the configured `ai.api_key_env`.

  `<NAME>_FILE` is known when `<NAME>` is. Unknown nested keys (`BIP_AUTH__MODEX`) were already refused by `extra="forbid"` on the nested models.

**Consequences.**
- An operator with a misspelled variable gets a startup error naming it, instead of a silent default.
- A new tool variable must be added to the allowlist.
- A pasted address with a corrupted checksum is refused instead of being stored.
- Approval of this ADR is pending with the owner.

## ADR-054 Telegram alert delivery through an outbox (Proposed; Stage 12 alert channel, 2026-11-22)
**Context.**
- Roadmap Stage 12 leaves the alert channel to the owner. On 2026-11-22 the owner chose a Telegram bot.
- Alert evaluation runs inside the discovery transaction. A network call there would let a slow or unreachable channel stall a pass, or roll back the alert.

**Decision.**
- **Outbox.** When an external channel is enabled, `_evaluate_alerts` writes a `pending` row in `alert_deliveries` (migration v23) in the same transaction as the alert, with no network I/O. The `AlertDispatcher`, run by the `alert_delivery` scheduler job, claims due rows, sends each one outside any transaction, and records the outcome in a short transaction of its own.
- **Delivery semantics.** At-least-once: a crash between a send and its update can resend once. A `delivered` or `failed` row is never resent.
- **Retries.** Exponential backoff from `retry_base_s`, or Telegram's `retry_after`, both capped at 1 h. A row fails after `max_attempts`, or immediately on a permanent error.
- **Response validation (§2.7).** Only a 2xx with `"ok": true` counts as delivered. 429, 5xx, transport errors and non-JSON bodies are retried. Other 4xx responses, and `ok: false`, are permanent.
- **Transport.** The existing hardened `HttpsTransport` (pinned IPs, no redirects, size and time limits). No new dependency.
- **Off by default.** `BIP_ALERTS__TELEGRAM_ENABLED=false`. The job is registered only when Telegram is enabled and workers are on. The app refuses to start when Telegram is enabled without a token.
- **Token handling.** The token comes only from `read_secret("BIP_TELEGRAM_BOT_TOKEN")` (or `_FILE`), added to the ADR-053 allowlist. It is checked against a strict pattern before it can be placed in the URL path and registered for redaction. Errors are redacted and cut to 200 characters before they are stored or returned. The token is never logged, stored or returned by the API.
- **Message content.** Plain text (no `parse_mode`), cut to 4096 UTF-16 units, headed `BIP alert — statistical signal (not a verified observation)` (§2.12). It carries only the alert's severity, title and signal id.
- **Provider facts.** The 4096-character limit and about 1 message per second per chat are recorded in `docs/PROVIDER_REGISTRY.md` with `source_url` and `verified_at` 2026-11-22.

**Consequences.**
- Discovery is unaffected by Telegram's availability. Alerts reach Telegram up to one job interval (1 min) late.
- One duplicate message is possible after a crash.
- The alert's title is sent to Telegram's servers, a third party.
- Approval of this ADR is pending with the owner.


## ADR-055 Lake commit protocol: content-addressed files, manifest line as commit point (Proposed; roadmap Stage 5, 2026-11-22)
**Context.**
- Roadmap Stage 5 asks for an atomic, content-addressed Parquet writer with manifests and compaction, accepted by a crash-safety test (kill between write and checkpoint) and manifest integrity. §2.5 requires resumable, idempotent ingestion that never loses committed progress.
- On 2026-11-22 the owner approved pyarrow and duckdb. Installing them was refused by the authoring session's permission classifier, so the protocol is built on the standard library first, behind a codec seam.

**Decision.**
- **Layout.** `<layer>/chain=<chain>/dataset=<dataset>/<key>=<value>/part-<sha256[:32]>.<suffix>` under the existing `StorageRoot` (`docs/DATA_ARCHITECTURE.md` §4.1). Partition names and values come from a restricted character set.
- **Schemas.** Each table has an explicit, versioned `TableSchema` with a fingerprint. Rows are validated strictly before encoding: unknown columns, missing required values and type mismatches are refused, a missing nullable value is `NULL` (§2.8), and nothing is coerced. Rows are sorted by the sort key, so equal batches give byte-identical files.
- **Commit protocol.** Validate, then the disk guard (a conservative JSON-size estimate), then encode to `tmp/lake/` and fsync, then hash, then place under an advisory `flock` (`manifests/.lake.lock`) without ever overwriting, fsync the directory, then append the manifest line (`manifests/<layer>/<chain>.<dataset>.jsonl`, fsynced). **The manifest line is the commit point**; a data file without a valid line is uncommitted and never read.
- **Manifest lines** carry the path, partition, sha256, size, row count, schema version and fingerprint, codec, sort-key min/max, lineage (job, input hashes), `supersedes`, and an `entry_sha256` over the rest. A torn or tampered line is reported as corrupt and ignored; an append after a torn line starts on a new line.
- **Idempotency.** Rewriting a committed batch adds nothing. An uncommitted leftover is adopted only if its hash matches; otherwise the write is refused.
- **Compaction** merges a partition's live files into one file committed with `supersedes` (one line, so readers switch atomically). Inputs are checked (hash, fingerprint, codec, row count) and **kept**: deleting superseded files is a separate, owner-approved retention action. Bronze rows are not de-duplicated.
- **Codec seam.** `Codec` (`encode`/`decode`, deterministic). Production will use a pyarrow Parquet codec with zstd level 3 (Part B). Tests use a JSON-lines test codec that lives only under `tests/`.
- **Inspection.** `python -m bip.tools.lake verify|stats` is read-only. It reports missing or altered files, corrupt lines and dangling supersedes as errors, and crash leftovers (uncommitted files, temp files) as warnings.

**Consequences.**
- A crash at any point loses at most the batch in flight, and re-running it recovers. Crash leftovers stay on disk until an operator removes them.
- A single writer host is assumed (advisory `flock`). A shared or network filesystem would need another lock.
- Superseded files keep using disk until a retention decision is made.
- Not yet wired into ingestion (roadmap Stage 6).
- **Part B (2026-11-23, after the owner-approved install of pyarrow 26.0.1 and duckdb 2.0.1 as the default `lake` group).**
  - `ParquetCodec` writes zstd level 3, with dictionary encoding and statistics. Its output is byte-identical for equal rows, and it stores the schema fingerprint in the file metadata; decoding refuses a mismatch.
  - `LakeReader` reads only committed, non-superseded files, after a size check (or a re-hash with `deep=True`), and hands them to DuckDB as registered pyarrow datasets.
  - The DuckDB connection has `enable_external_access = false` and a locked configuration, so SQL cannot read, write or attach files. Memory (512 MB) and threads (2) are capped.
  - `python -m bip.tools.lake measure` encodes the newest stored rows to report bytes per row, labelled with the database's `data_origin`.
- **Export (2026-11-23).** `LakeExporter` copies stored transactions and transfers past an id cursor (`lake:export:<dataset>:last_id`) into `silver/chain=<c>/dataset=<d>/date=<day|undated>`, in bounded batches. The cursor moves only after the batch's files commit, so a replay adopts identical files. It runs from the `lake_export` job (off by default; Setup switch) or `POST /system/lake/export` (admin), and `GET /system/lake` shows the tables.
  - Rows are exported as stored; later in-place changes (finality, orphan marks) are not re-exported, so readers filter on the exported `finality`.
  - Replaying with a different batch size can overlap, and Silver consumers de-duplicate on natural keys.
- Approval of this ADR is pending with the owner.

## ADR-056 Setup from the web app: a write-only server-side store for keys and allowlisted settings (Proposed; owner goal 2026-11-23)
**Context.**
- On 2026-11-23 the owner asked for the platform to be completed so that they can set it up from the frontend, supplying their own keys and accounts.
- Until now every credential and operator switch was a `BIP_*` environment variable. CLAUDE.md §4 requires secrets to come from the environment or secret files, never committed and never logged.

**Decision.**
- **Store.** `bip/config/store.py` writes two files under `<data_root>/config/` (directory 0700, files 0600, atomic replace, symlinks refused, corrupt file is an error): `secrets.json` and `settings.json`. They are secret files in the §4 sense: server-side, gitignored (under `var/`), not in SQLite backups.
- **Allowlists.** Secrets: every registry `endpoint_env`, `BIP_TELEGRAM_BOT_TOKEN` and the configured AI key variable. Settings: the keys in `bip/config/setup_catalog.py` (alerts, AI, worker switches, continuous training, data origin, collector allowlists). Binding, authentication, storage paths and limits stay environment-only, so a browser cannot expose or lock out the API.
- **Precedence.** The process environment wins over the store for every secret and setting. `LayeredEnviron` never supplies a store value for a name the environment sets directly or as `<NAME>_FILE`.
- **When changes apply.** Provider credentials apply immediately, because the router resolves endpoints per call through `LayeredEnviron`. Settings and the other secrets apply after a restart.
- **Restart.** `python -m bip.api` runs the server in a loop, and `POST /setup/restart` asks it to exit and start again with re-read settings (409 `restart_unavailable` otherwise).
- **Validation.**
  - Provider URLs must pass the registry host allow-list.
  - The Telegram token must match its pattern.
  - A setting is saved only if the configuration the next start would load stays valid.
  - Telegram cannot be switched on without a chat id and token, and its token cannot be removed while it is switched on from the page.
  - Invalid stored settings found at start are skipped and reported, never fatal. Telegram switched on from the page without a token is skipped with a warning.
- **API.** `/setup*` is admin-only for every method, including reads. Secret values are never returned. Every change is audited by name; denied changes record a value-free reason.

**Consequences.**
- The owner can configure providers, alerts, AI and jobs from the browser. Keys sit in a 0600 file on the server, readable by the service user (the same exposure as an env file).
- Restoring a database backup does not restore keys; `<data_root>/config/` must be backed up separately.
- Approval of this ADR is pending with the owner.

## ADR-057 First administrator from the sign-in page, guarded by a one-time server code (Proposed; owner goal 2026-11-23)
**Context.** With `BIP_AUTH__MODE=required`, the first administrator could only be created with `python -m bip.tools.users` on the server. The owner wants to set BIP up from the web app. An open "create the first admin" form would let whoever reaches the page first take the instance.

**Decision.**
- **Code file.** At start, when sign-in is required and no user exists, the API writes a random code (`secrets.token_urlsafe(24)`) to `<data_root>/config/first-admin-code`. The file is 0600 in a 0700 directory, and the API logs the file's path, never the code.
- **Route.** `POST /auth/bootstrap` (public, rate-limited like login) creates an administrator and signs them in, but only if all of these hold:
  - sign-in is required;
  - no user exists, checked under a lock and again at request time;
  - the code matches (constant-time comparison).
- **One use.** The code file is deleted on success, and the route answers 409 `already_set_up` from then on, including when a user was created on the server while the API ran.
- **Wrong guesses.** After five wrong codes, a new code replaces the old one. A weak password returns 422 and keeps the code.
- **Audit.** Every attempt is audited (`user.bootstrap`), and the code never appears in the log or in a response.
- **UI.** The sign-in page shows a "Create administrator" form when the server reports `setup_required`. The CLI path is unchanged.

**Consequences.** Claiming the first account requires read access to the server's data directory, the same trust as running the CLI. Approval of this ADR is pending with the owner.

## ADR-058 Owner-configured web feeds through the hardened transport (Proposed; roadmap Stage 14, part, 2026-11-23)
**Context.**
- Roadmap Stage 14 (web intelligence) asks for a polite web fetcher (robots.txt, per-domain limits, change detection) and governance and announcement feeds.
- `bip/acquisition/` already had a robots-aware fetcher and an RSS parser, but nothing used them. Its default transport (`urllib`) follows redirects and has no private-address guard, which would be a server-side request forgery risk once URLs come from a browser.
- Its Nitter adapter reads X/Twitter through a third-party scraper.

**Decision.**
- **Feeds.** The owner lists https RSS or Atom feed URLs (`BIP_WEB__FEEDS`, or the Setup page). Each URL is validated (https, no private or reserved literal host); at most 50.
- **Fetching.** The `web_feeds` job (off by default; marked as contacting external sites) and an admin `POST /web/feeds/refresh` fetch each feed once through `Fetcher`:
  - robots.txt honoured (failing closed), a per-domain rate (≤ 1 request per second, default 0.5);
  - conditional GET, with ETag and Last-Modified kept in `web_feed_state` (migration v24);
  - `HttpsTransport.get`: https only, pinned public addresses, no redirects (304 allowed), size and time caps.
- **User-Agent.** It carries the owner's optional contact (owner decision #7 is now a Setup setting).
- **Storage.** Items go to `web_feed_items`, keyed by a hash of guid, else link, else title, so each is stored once, with the fetch `request_id` and the document's SHA-256. Failures (`robots_blocked`, `invalid_feed`, `error`) are recorded per feed and never stored as data.
- **Evidence class.** An item is a `verified_observation` that a feed published it. Its content is not verified.
- **Not wired.** The Nitter adapter, because of terms-of-service concerns (CLAUDE.md §2.4); also the exchange and BigQuery adapters.

**Consequences.** BIP contacts only sites the owner listed, only when the job is on or an admin asks. GitHub release feeds (`releases.atom`) give a first GitHub collector without a token. Approval of this ADR is pending with the owner.

## ADR-059 Keyed REST integrations behind one guarded client; paid providers built, owner subscribes (Proposed; owner instruction 2026-11-23)
**Context.** The owner instructed: anything that needs a subscription, build the backend and frontend; the owner sets it up. This overrides ADR-052, which deferred the Dune and Bitquery adapters until a plan was approved. BIP still never signs up for or buys anything (CLAUDE.md §2.1).

**Decision.**
- **Client.** `bip/sources/client.py` (`SourceClient`) checks, before any request, that the provider has a registry `integration`, that the host is on its `allowed_hosts`, and that the per-integration daily cap (`BIP_SOURCES__DAILY_REQUEST_CAP`) is not reached. It then calls through the hardened transport (`HttpsTransport.request`) and counts every call in provider usage and health.
- **Keys.** Keys come live from `LayeredEnviron`, are registered for redaction, and never appear in errors or stored rows.
- **Registry.** `protocol` stays `none`, so the router never routes chain reads to REST APIs. New fields: `integration`, `attribution` (shown where data is displayed) and `requires_subscription`.
- **First integrations**, with facts from official docs checked 2026-11-23:
  - CoinGecko: keyless, demo or pro prices into `token_prices`. A missing or non-finite price is no row.
  - Etherscan V2: contract metadata and normal or internal transaction lists, with the attribution "Powered by Etherscan.io APIs".
  - Dune: latest results of saved queries. Paid; marked "Needs a paid plan".
- **Storage.** Results go to `source_records` and `token_prices` (migration v25), labelled provider-reported.
- **Access.** Every call that contacts a provider is an admin POST; viewers read stored results.
- **UI and jobs.** A Data sources page, Setup entries (keys, plan, tokens, query ids, cap, job switches) and the `price_refresh` and `dune_refresh` jobs (off by default).

**Consequences.** More integrations (Bitquery, Moralis, Birdeye, Solscan, DefiLlama, GitHub, The Graph, Blockscout, Chainbase, Routescan, BigQuery, and Chainstack, dRPC, GetBlock and InfStones as RPC providers) follow the same pattern and are not built yet. Approval of this ADR is pending with the owner.

## ADR-060 BigQuery public Ethereum dataset through fixed, budget-gated templates; `cryptography` for service-account sign-in (Proposed; owner instruction 2026-12-01, roadmap Stage 10, part)

**Context.** The owner asked to add Google's public Ethereum dataset on the BigQuery free tier (1 TiB of query scanning per month) as a free bulk-history source. `bip/acquisition/bigquery.py` had an in-memory budget gate but no client. BigQuery's REST API needs an OAuth access token, and a service-account token needs an RS256-signed JWT, which the standard library cannot produce.

**Decision.**
- New integration `bigquery` in `bip/sources/bigquery.py` behind the guarded `SourceClient` (host allow-list: `oauth2.googleapis.com`, `bigquery.googleapis.com`; daily request cap; hardened transport).
- Only fixed templates run: `eth_token_transfers` and `eth_transactions` over `bigquery-public-data.crypto_ethereum`, for one address and a date range of at most `bigquery_max_days` (31). Inputs are named query parameters; no caller-supplied SQL.
- Cost guards: free dry run first. Refuse above `bigquery_per_query_max_bytes` (10 GiB) or above what is left of `bigquery_monthly_max_bytes` (512 GiB, half the free tier). Send `maximumBytesBilled` so BigQuery fails a job instead of over-scanning. Count bytes per UTC month in a new table `bigquery_usage` (migration v26), so restarts do not reset the count. A failed or timed-out job counts its estimate.
- The credential is a service-account JSON key in `BIP_PROVIDER_GCP_SERVICE_ACCOUNT` (Setup page, validated without echoing) or `..._FILE`. It replaces the unused `BIP_PROVIDER_GCP_PROJECT`; the project id comes from the key.
- New runtime dependency `cryptography` (PyCA) to sign the JWT. The alternative, `google-cloud-bigquery` plus `google-auth`, is heavier and pulls gRPC and more transitive packages.
- Results are stored in `source_records` as provider-reported observations, with job id, bytes, the response hash and a `complete` flag for truncated results.

**Consequences.** Free, bounded wallet history from BigQuery once the owner creates a Google Cloud project (sandbox, no billing account) and a service account with the BigQuery Job User role. In the sandbox the worst case is exhausting the monthly free quota, not a bill. BIP's byte count is its own; Google's console is authoritative. Not done: the Solana dataset, bulk backfill into Bronze/Silver, and scheduled queries. The older unwired `bip/acquisition/bigquery.py` remains.

## ADR-061 Rule-based wallet clusters and movement classes, computed on demand from stored transfers (Proposed; owner goal 2026-12-01, roadmap Phase 2 "entity clustering")

**Context.** The owner wants to see wallet clusters (one controller, many wallets) and how money moves, at no cost and without training. Three research passes (clustering literature, movement data in BIP, graph UI and evaluation) are summarised in `docs/superpowers/specs/2026-12-01-clusters-and-movements-design.md`.

**Decision.**
- `bip/intel/clusters.py` (`clusters-1.0.0`): links from stored transfers.
  - `deposit_reuse` (strong): a behavioural deposit address, after Victor 2020, with no exchange list needed.
  - `shared_funder` (medium): first native funding, both computed from transfers and taken from stored `funded_by`.
  - `common_sweep` (medium): at least 80% of an asset's outflow, in at least 2 transfers, to one collector.
  - `mutual_transfers` (weak): shown, never merged.
- Guards before linking:
  - Exclude contracts (stored creations, account-type labels, token addresses, base assets), approved service labels and the zero address.
  - Exclude any address with more than 50 distinct counterparties.
  - Refuse merges past 50 members and report them.
- Merging is union-find on strong links, or on strong plus medium links (`probable`, the default). Cluster ids are a hash of the members plus the version.
- `bip/intel/movements.py` (`movements-1.0.0`):
  - Classes: mint/burn, cex_deposit, internal_move, swap_buy/swap_sell (both legs in one transaction), transfer, unknown.
  - Flows between clusters keep missing amounts out of the sums.
  - bridge and cex_withdrawal are not produced: they need a curated list.
- Everything is computed on demand, bounded at 20,000 newest canonical rows. There is no new table and no migration.
- API:
  - `GET /clusters/{chain}` (viewer)
  - `GET /clusters/{chain}/{id}` (viewer)
  - `POST /clusters/{chain}/expand` (admin): ingests a seed and at most 10 non-hub counterparties through the existing wallet ingestion and free providers.
- New frontend page **Clusters**: a deterministic SVG bubble map, flow lines, an evidence panel and the expand form. No new dependency.

**Consequences.** Clusters are labelled statistical signal (a strong link is present) or hypothesis, never identity. Results depend on how much data BIP has stored, and the expand action is the free way to grow it.

On live data (115 transfers on 2026-12-01) the first version of the sweep rule produced 5 groups that were artefacts of single payments. The minimum of 2 transfers removed them, and 1 shared-funder cluster remains. Not done:
- persisted clusters and alerts on cluster changes;
- USD values;
- a curated exchange/bridge/mixer list;
- Solana co-signer and authority rules (needs signer parsing);
- ERC-20 approval self-authorization (needs Approval logs);
- labels such as whale, dev, insider, exploiter and copy trader built on top of clusters.

## ADR-062 UI clarity: self-hosted Atkinson fonts, Recharts chart kit, regrouped navigation (Proposed; owner answers 2026-12-01)

**Context.** The owner asked for a clearer interface. Answers on 2026-12-01: scope is the shell, Overview and a shared component kit first, then Chains, Providers, Coverage and Wallets; regroup the navigation; self-host the Atkinson fonts; use a chart library.

**Decision.**
- Fonts: `@fontsource/atkinson-hyperlegible-next` (400, 600) and `@fontsource/atkinson-hyperlegible-mono` (400), bundled by Vite. No runtime network. Supersedes the IBM Plex option in `docs/FRONTEND_ARCHITECTURE.md` §12 item 1.
- Chart library: Recharts (SVG, styleable from CSS, testable in jsdom), used behind the shared kit, not directly in pages.
- Navigation is regrouped; the grouping is specified in the UI clarity plan.
- Palette lifted a step (`docs/FRONTEND_ARCHITECTURE.md` §6.2) with a new `--attention` token. A contrast test guards every text token (4.5:1) and the control border (3:1).

**Consequences.** Three new frontend dependencies (two font packages, one chart library), all MIT or OFL, no backend change, no cost. The production CSP is unchanged (`style-src 'self'`; fonts are same-origin files). Reversible: dropping the font imports falls back to the system stacks.

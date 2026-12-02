# Current State

_Last updated: 2026-12-02 (frontend pages reorganized); earlier 2026-12-01 (first VPS run and live provider responses; earlier 2026-11-23: setup from the web app; earlier: lake storage layer Part A; earlier: Telegram alert delivery, off by default; earlier the same day: hardening fixes; before that: free provider expansion and the rebase repair below)_

## Phase

**Frontend pages reorganized, 2026-12-02.**
- **Providers page.** Replaced a single HTML table with two components:
  - A stacked bar chart showing provider state distribution (healthy/degraded/unavailable/untested/disabled).
  - A DataTable with sortable columns (provider, chain, status, configuration, last success, actions), allowing users to find providers by the column that matters.
  - Extracted provider health checks and details into a collapsible actions panel per row.
- **Chains page.** Regrouped connection and status info into two definition lists: "Network and head" (family, network, head hash) and "Connection" (status pill, provider used, observed time, retrieval time, usable providers, stored count).
- **Tests.** Updated 5 test files (App, Chains, Providers) to query by role and table name instead of text content. Added tests for state chart ordering and registry sorting. All 363 frontend tests pass.
- **Code quality.** Removed inline boolean helpers; now using semantic Pill components. Refactored ProviderRow into ProviderActions for better composition.


**First VPS run, 2026-12-01.** BIP runs on the VPS (API loopback :8000, HTTPS frontend :8443, sign-in required). First real provider answers: publicnode-eth and solana-public pass live smoke; Ethereum block collection and Solana wallet ingestion stored real data. **Ethereum wallet ingestion does not work keyless**: PublicNode refuses address-less `eth_getLogs` beyond one block, so runs end `partial` with nothing stored until a credentialed Ethereum provider is configured. solana-public rate-limits block collection (HTTP 429 after 6 slots). Details in `IMPLEMENTATION_LOG.md`.

**First real model, 2026-12-01.** 150 verified account-type labels (75 Ethereum wallets, from `eth_getCode` at block 26534904) and `wallet-classifier-ethereum 1.0.0` (status `trained`, data_kind `real`, uncalibrated, low-confidence predictions only; test sample tiny). No Solana model. publicnode-eth now returns HTTP 403 for `eth_getLogs` from the VPS.

**Keyed REST integrations, 2026-11-23 (ADR-059, Proposed; migration v25).** Owner instruction: build every subscription-based integration; the owner subscribes and enters keys.
- **Built.** A guarded `SourceClient` (registry integration and host allow-list, daily cap, hardened transport, usage counting, redaction) with three integrations:
  - CoinGecko prices (keyless, demo or pro);
  - Etherscan V2 contract metadata and normal or internal transactions;
  - Dune saved-query results (paid).
- **Interfaces.** `/sources*` routes (admin for anything that contacts a provider), the `price_refresh` and `dune_refresh` jobs, Setup entries, Setup "Check connection" for integrations, and a Data sources page.
- **Tests.** `tests/sources/test_sources.py` (15). Five mutation checks: four were caught at once. The fifth (accepting an invalid price) survived until a NaN case was added. Plus `frontend/src/pages/sources.test.tsx` (3).
- **BigQuery public Ethereum dataset** (2026-12-01, ADR-060 Proposed): fixed templates (token transfers, transactions per address, ≤31 days), dry-run gated with a per-query cap, a monthly byte budget kept in the database (schema v26) and `maximumBytesBilled`. Fake-transport tests only; it waits for the owner's Google Cloud service-account key.
- **Not built yet.** Bitquery, Moralis, Birdeye, Solscan, DefiLlama, GitHub, The Graph, Blockscout, Chainbase and Routescan; and Chainstack, dRPC, GetBlock and InfStones as RPC providers. No live call was made to any integration.

**Lake export, 2026-11-23 (ADR-055 addendum).**
- **What.** `bip/storage/lake/export.py` copies stored transactions and transfers into Silver Parquet partitions (`silver/chain=/dataset=/date=`) in bounded batches past an id cursor. The cursor moves only after commit, so a replay is idempotent.
- **How it runs.** The `lake_export` job (off by default; Setup switch, local only), `POST /system/lake/export` (admin), and `GET /system/lake` (tables, rows, bytes per row, integrity). The System page has a "Parquet lake" panel.
- **Tests.** `tests/storage/test_lake_export.py` (6; seen failing first); two mutation checks (cursor never saved, no batch bound) were caught; plus a Vitest case on the System page.
- **Limits.** Rows are exported as stored (later finality or orphan changes are not re-exported). Ingestion still writes SQLite first; there is no Bronze raw-payload lake.

**Web feeds, 2026-11-23 (ADR-058, Proposed; roadmap Stage 14, part; migration v24).**
- **What.** The owner lists https RSS or Atom feeds and a User-Agent contact on the Setup page. The `web_feeds` job (off by default; contacts external sites) or the admin "Fetch now" fetches them through the acquisition `Fetcher` (robots.txt, per-domain rate, conditional GET kept in `web_feed_state`) over the new `HttpsTransport.get` (https only, pinned public addresses, no redirects, size and time caps).
- **Storage and UI.** New items are stored once in `web_feed_items`, with request id and document hash, as `verified_observation` of the publication (content not verified). The Web feeds page (`/web`) shows them.
- **Tests.** `tests/web/test_feeds.py` (13). Six mutation checks: four were caught at once. Two survived because `validate_url` already refuses `http`; a `wss://` case (which `validate_url` allows) now makes both explicit checks matter. Plus `frontend/src/pages/webfeeds.test.tsx`.
- **Not wired.** The Nitter (X/Twitter) adapter (terms of service), the exchange klines and the BigQuery sandbox adapters. No live feed was fetched.

**Lake storage layer Part B, 2026-11-23 (ADR-055).** pyarrow 26.0.1 and duckdb 2.0.1 are installed as the default `lake` dependency group (owner-approved 2026-11-22; `uv sync --no-group lake` omits them, and nothing imports them at startup).
- **Code.**
  - `bip/storage/lake/parquet.py` (zstd, deterministic, schema fingerprint in the file).
  - `bip/storage/lake/reader.py`: DuckDB over committed files only. SQL cannot touch the filesystem; memory and threads are capped.
  - `bip/storage/lake/runtime.py`: availability check.
  - `bip/storage/lake/datasets.py`: Silver `transactions` and `transfers` schemas, and the bytes-per-row probe.
  - `python -m bip.tools.lake measure`.
- **Tests.** 15 in `tests/storage/test_lake_parquet.py` and `test_lake_measure.py`. Four mutation checks on the reader and codec (SQL file access, size check, schema check, reading uncommitted or superseded files) were each caught.
- **Not done.** No real-data bytes-per-row figure: `measure` on this machine's database reports 0 rows. Ingestion does not write the lake yet (Stage 6).

**First administrator from the sign-in page, 2026-11-23 (ADR-057, Proposed).**
- **How.** With sign-in required and no users, the API writes a one-time code to `<data_root>/config/first-admin-code` (0600; the path is logged, the code never is). The sign-in page then shows "Create administrator", and `POST /auth/bootstrap` (public, rate-limited, audited) creates the admin and signs them in.
- **Guards.** The code works once and is replaced after five wrong tries. The route closes once any user exists, including one created on the server while the API runs.
- **Tests.** `tests/security/test_bootstrap.py` (9; the first 8 were seen failing first) and a Vitest case in `src/auth/auth.test.tsx`. Four mutation checks: three were caught at once. The fourth (dropping the `has_users` re-check) survived until `test_a_user_created_on_the_server_meanwhile_closes_the_route` was added.
- Checks: backend 1368 passed (plus 19/19 targeted after the continuous-training route); ruff, ruff format and pyright clean; frontend Vitest 307/307 twice in a row, tsc and ESLint clean. The two recurring frontend flakes (`runpage` rerun race, `App` navigation timeout) are fixed.

**Setup from the web app, 2026-11-23 (ADR-056, Proposed).** Owner goal: finish the backend and frontend so the owner can configure everything from the UI, supplying their own keys. Plan: `docs/superpowers/plans/2026-11-23-setup-from-ui.md`.
- **Setup page** (`/setup`, admin), sections:
  - provider credentials, with "Get a key", terms links and "Check connection";
  - Telegram token and chat id, with a test message;
  - AI provider, URL, model and key;
  - background-job switches, with quota-spending jobs marked;
  - data origin and the ERC-20 and SPL allowlists.
  - A restart banner lists pending changes and can restart the API in place.
- **Backend.**
  - `bip/config/store.py`: a write-only `0600` store under `<data_root>/config/`, `LayeredEnviron` (the environment always wins) and `load_effective_settings`.
  - `bip/config/setup_catalog.py`: the allowlisted settings.
  - `bip/api/routes/setup.py`: the `/setup*` routes, admin-only including reads.
  - `bip/api/lifecycle.py` plus the `python -m bip.api` server loop: restart in place.
- **When changes apply.** Provider keys apply immediately. Settings, the Telegram token and the AI key apply after a restart. Invalid saved settings found at start are skipped and reported, never fatal.
- **Fixed on the way:** the Settings page said authentication was "Not implemented"; it now shows the real sign-in mode.
- **Not done:** no live provider, Telegram or AI call was made. Keys and accounts are the owner's to create. Database backups do not include the key files.
- Checks: backend 1359 passed; ruff, ruff format and pyright clean; frontend Vitest 302/302, tsc and ESLint clean.

**Solana discovery and memory context (M6, narrowed), 2026-11-22.** Everything uses data the Solana collector already stores; no new collection.
- **`solana_new_entities` v2.**
  - Programs carry their deploy payer and the number of programs that payer paid for in the 30-day baseline window, as Ethereum counts deployers; a repeat payer scores higher.
  - Pools list the mints never seen in an earlier stored pool (0.6 against 0.25, as for Ethereum pools) and the mints initialised earlier in stored data (+0.1, with the mint's signature as extra evidence).
- **Memory.**
  - Solana programs get a `deployed_by` fact (basis: payer of the deploy instruction).
  - Pools get a `pool` fact linking both mints as tokens.
  - Payers get `role:deployer` with `programs_deployed`.
- **Tests.** `tests/discovery/test_solana_detectors.py` (8) and `tests/api/test_memory_solana.py` (2), seen failing first. Mutation checks: removing the baseline lower bound, the "earlier slot" rule for mint links, or the unseen-mint check each made a test fail. The first slot rule survived one mutation, and a missing test case was added for it.
- **Not built:** Solana holder concentration (owners of SPL token accounts are not resolved, so pool vaults would look like top holders) and Solana reserve changes (no reserve data is stored).

**Strategy outputs made honest, 2026-11-22.** The strategy heuristics returned claims nobody had checked. They are now fixed, with tests (`tests/stage5/test_strategy_honesty.py`, 10 tests seen failing first; `frontend/src/pages/strategies.test.tsx`, 3 tests):
- **Dev tracker.**
  - `upgrade_authority_held` was always `true` (the page showed "Upgrade Authority Held" for every deployer) and `github_linked` was always `false`. Both are now `null` and listed in `not_checked`.
  - `funder` was the sender of the wallet's first transaction, usually the wallet itself. It is now the sender of the earliest inbound native transfer, labelled a hypothesis, or `null`.
- **Copy trader.** It returned `recommendation: "moderate_copy"` from a transaction count alone (against ADR-024). This is replaced by `lead` (`no_activity`, `low_activity` or `research_lead`), with a limitation stating that no win rate or profit is measured.
- **Deployments.** Any transaction without a recipient counted as a contract deployment, which made every Solana transaction a "deployment" and every Solana wallet a 0.9 "dev". Only recorded `created_contract` rows now count. EVM creations with no recorded contract are reported as `unconfirmed_creations`.
- **Classifier crash.** The `unknown` classification lacked `metrics`, which the page reads unconditionally (a crash for any wallet with too little stored history).
- **Meme momentum.** `early_entries` (the first five transfers in dataset order) is renamed `first_transfers` and sorted by time.
- **Labels.** Every strategy output now carries `evidence_class: "hypothesis"` and `limitations`. The page shows both on each panel.
- The response fields `recommendation` and `early_entries` were removed, and the frontend types and page were updated to match.

**As-of leak tests, 2026-11-22.** `tests/discovery/test_as_of_bounds.py` covers the five remaining correctness upper bounds of as-of discovery: large transfers, new pools, the reserve series, Solana discoveries and common funding. Each test failed when its `<= ctx.now` bound was deleted. The reserve pool-selection bound is a selection bound only (its rows are re-read under the series bound), so no output test can catch it; this is documented in the test. Test code only; no behaviour change.

**Lake storage layer, roadmap Stage 5 Part A, 2026-11-22 (ADR-055, Proposed).** Plan: `docs/superpowers/plans/2026-11-22-lake-storage.md`.
- **Built (standard library only):** `bip/storage/lake/`.
  - `schema.py`: versioned `TableSchema` with a fingerprint and strict row validation. Missing values are `NULL`, with no coercion.
  - `partition.py`: the `<layer>/chain=/dataset=/k=v` layout.
  - `manifest.py`: per-line checksums; torn lines are ignored and reported.
  - `writer.py`: validate, then disk guard, then encode to temp and fsync, then content-address, then place without overwrite under `flock`, then the manifest line as the commit point.
  - `integrity.py`: verify and bytes-per-row stats.
  - `compaction.py`: supersedes; inputs are kept.
  - `python -m bip.tools.lake verify|stats`: read-only.
- **Crash safety** is tested with real process death (`os._exit` at `encoded`, `placed` and `committed`). Nothing is committed before the manifest line, and a re-run adopts the leftover. Three mutation checks were each caught by a test.
- **Part B** was completed on 2026-11-23 (see above).
- Checks: backend `1306 passed in 719.13s` (1243 before plus 63 new); `ruff check .`, `ruff format --check .` (324 files) and `pyright` (0 errors) clean. No frontend change.

**Telegram alert delivery, 2026-11-22 (ADR-054, Proposed).** Owner decision: the Stage 12 alert channel is a Telegram bot.
- **Outbox.** Migration v23 adds `alert_deliveries`. When Telegram is enabled, discovery writes one `pending` row per new alert, in the alert's transaction and with no network call.
- **Sending.** The `alert_delivery` job (every minute) runs `AlertDispatcher` (`bip/discovery/delivery.py`). It sends through `TelegramChannel` (`bip/discovery/telegram.py`) over the hardened `HttpsTransport`. Delivery is at-least-once, with bounded retries and backoff (honouring `retry_after`). Only `ok: true` counts as delivered.
- **Off by default.** `BIP_ALERTS__TELEGRAM_ENABLED=false`. The token comes only from `BIP_TELEGRAM_BOT_TOKEN` (or `_FILE`) and is never stored, logged or returned. `POST /alerts/channels/telegram/test` sends one test message. `GET /alerts/channels` lists Telegram as unavailable until it is configured.
- **Not done.** No bot exists and nothing was sent live. The owner creates the bot and sets the variables (`docs/OPERATIONS.md`). Telegram facts (4096 characters, about 1 message per second per chat) were read from core.telegram.org on 2026-11-22 (`docs/PROVIDER_REGISTRY.md`).
- **Roadmap.** The roadmap progress table was corrected: UI milestones B (partial) to E are recorded as built.
- Checks: backend 1243 passed (after the review fix); ruff check, ruff format and pyright clean; frontend ESLint and tsc clean, Alerts page Vitest 12/12 (no frontend change needed).

**Hardening fixes, 2026-11-22.**
- `bip/core/keccak.py` is a stdlib Keccak-256, tested against `hashlib.sha3_256`. `evm_address` rejects mixed-case input with a wrong EIP-55 checksum; storage stays lower-case.
- `load_settings` refuses unknown top-level `BIP_*` variables, naming them and never their values (ADR-053, Proposed).
- The `Strategies` page no longer types its error state as `any` (the ESLint failure in CI).
- Checks: backend 1183 passed; ruff and pyright clean; frontend ESLint and tsc clean. Vitest: 293/295 in the full run. The 2 failures (`App.test.tsx` navigation timeout, `runpage.test.tsx` rerun) pass when run alone (24/24), so they look like timing flakes in this slow sandbox. CI's last three runs (before these commits) failed on Pyright and ESLint; both are fixed locally.

**Free provider expansion, 2026-11-21 (branch `providers-expansion`, not merged, not pushed).**
- **Registry.** Nine entries added to `bip/providers/registry.toml`: RPC with an adapter `validationcloud-eth`, `validationcloud-sol`, `ankr-sol`, `dwellir-eth`, `blockpi-eth`, `nodereal-eth`; catalogue only `infstones-eth`, `chainbase`, `routescan`. `dwellir-sol` and `infura-sol` were not added (no Solana offering found / Infura Solana limited to select customers). All facts are `search_derived`, checked 2026-11-21.
- **Nothing is configured or probed.** No account or key exists; every new provider reports "requires configuration". No live request was made, so no new provider capability is verified.
- **Owner steps** are in `docs/PROVIDER_ONBOARDING.md` (accounts and keys are created by the owner personally; verify afterwards with the budgeted `BIP_LIVE_RPC=1 uv run --env-file .env python -m bip.tools.probe`; `make probe` does not load `.env`). ADR-052 (Proposed) records that Dune and Bitquery get no adapter until a paid plan or trial is approved.
- **Tests:** `tests/stage2/test_free_provider_expansion.py` checks the entries and `.env.example` placeholder hosts offline.

**Repair of the rebase merge, 2026-11-21: backend and frontend restored and verified; state documents rebuilt in this commit.**
- **What went wrong.** A rebase of the local Detective work onto upstream `9765710` committed conflict markers (`b0c3f32`), overwrote this file and `IMPLEMENTATION_LOG.md` (`434ded3`), and dropped backend code (`b1d7fc3`). Measured at `b1d7fc3`: pytest 20 failed / 1033 passed, pyright 325 errors, ruff 15 errors, tsc 33 errors.
- **What was done (forward commits, no history rewrite).** `7a666b7` restored the backend: union of the investigations routes (research-links plus the cases workbench) and the `curation_feedback` table; the local migrations 6 and 7 were renumbered to 20 and 21 because upstream already uses 6 and 7, so `SCHEMA_VERSION` was 21 at that commit (22 since the final review fix wave, which added repair migration 22; see ADR-051). `f4b2d6b` disposed an in-memory sqlite engine in `tests/investigations/test_models.py` that caused intermittent failures under `filterwarnings=error`. `5700e75` documented the curation and strategies routes in `docs/API_REFERENCE.md` (186 routes in 17 groups). `364108a` united the frontend (local `EvidenceClass` renamed `ExplorerEvidenceClass`, nav entries in `components/shell.tsx`, local `ConnectionBadge` superseded by upstream's `HealthProvider`). This commit restores the log, this file and the roadmap table.
- **Evidence after the repair (one full run, 2026-11-21).** Backend: `1053 passed in 578.89s`; `ruff check .` clean; `pyright` 0 errors, 0 warnings, 0 informations; `ruff format --check .` reports 1 file (`docs/superpowers/plans/2026-11-06-bip-all-in-one-intelligence-plan.md`, a markdown plan, not code). Frontend: `tsc --noEmit` 0 errors; `vitest run` 29 files / 291 tests passed; `npm run build` OK.
- **Known follow-up.** The post-leak-fix evidence is a single green full run; the earlier failure was intermittent, so it should be re-run before it is trusted. Nothing has been pushed from this documentation commit.
- **Earlier local claims withdrawn.** The "545 backend / 49 frontend tests" and "Stage 5 complete, verified" statements from `5bdddbf`/`9dc8899` are replaced by the figures above. The 1006 backend / 281 frontend counts in the 2026-11-14 entry below were true at that commit and are now superseded.

**Local Detective / strategies / curation work (from `8e9112c`, restored by the repair).** Implemented, with limited test depth, and exercised on fixtures only:
- **Strategies** (`bip/strategies/`: classifier, copy-trader, meme-momentum, dev-tracker; routes `/strategies/{classification,copy-trader,meme-momentum,dev-tracker}/{chain}/{address}`; frontend `/strategies`). Heuristic outputs. Tests: one test in `tests/stage5/test_advanced_strategies.py` and one in `tests/stage5/test_strategy_api.py`. No real-data output and no calibration or accuracy measurement exist.
- **Temporal graph explorer** (`bip/intel/graph_explorer.py`, `/intelligence/graph-explorer/...`, frontend `/explorer`). Reads stored observations only; conflicted or invalidated evidence is shown as hypothesis.
- **Human-in-the-loop curation** (`bip/ml/curation.py`, `/curation/*` routes, `curation_feedback` table, frontend `/curation`). Accepting or rejecting a classification label writes an `analyst_reviewed` row; predictions are never written as labels. Tests: `tests/api/test_curation_api.py` (7 tests), `frontend/src/pages/curation.test.tsx`. This runs next to upstream's Stage 4 signal review lifecycle (below); the two are separate mechanisms.
- **Investigations workbench** (`bip/investigations/`, `/investigations*` and `/cases*` routes: cases, evidence, hypotheses, leads, templates, research-run links; frontend `/investigations`). Tests: `tests/investigations/test_models.py` (6 tests) and API tests.
- **Acquisition fetcher** (`bip/acquisition/`: robots-aware, rate-limited, conditional-GET fetcher with RSS, exchange-kline and BigQuery-sandbox adapters). Tested offline only (`tests/acquisition/`); **no application code imports it**, so it is not wired into any ingestion path.
- **Not present:** no Ollama or other LLM runtime is configured (`BIP_AI__PROVIDER=none` is the default; only the optional client in `bip/research/llm.py` exists), and there is no production deployment (the VPS kit was rehearsed locally only).
- **Withdrawn claim:** the local log recorded a "live RPC connectivity test" (PublicNode, Solana public RPC) on 2026-11-19. It is kept in `IMPLEMENTATION_LOG.md` as recorded; it was not reproduced during the repair.

**Stage 3 close-out and Stage 4 (Human Supervision and Advanced ML), 2026-11-14: built and verified on fixtures; committed in `9765710` (upstream).**
- **Stage 3 close-out.** All in-scope findings are fixed, each with a regression test.
  - **Write protection with sign-in off (ADR-048):** fail-closed `X-BIP-Client` proof on every change request, exact Origin allowlist, Host allowlist against DNS rebinding.
  - **Freshness:** live-only feed freshness; historical and expansion runs reported separately; crashed runs closed as failed.
  - **Locks:** on relationship rebuild (route and job) and on opportunity refresh.
  - **Memory:** activity counts no longer freeze; reorgs withdraw funder facts and expansion candidates at once.
  - **History:** entity-label history (`entity_label_events`).
  - **Ingestion:** an orphaned transaction included again in a canonical block is restored; the Solana backfill keeps finished slots when the budget runs out.
- **Stage 4 (ADR-049, ADR-050; schema v19).**
  - **Review lifecycle:** confirmed, duplicate (with a link) and insufficient_evidence; a transition table; per-state reasons; corrections; wallet labels.
  - **Rename:** `accepted` renamed `confirmed` through a table rebuild that keeps every row.
  - **Ground truth:** human, undisputed decisions only, on real-network data only (fail closed).
  - **Candidate ranking:** point-in-time feature snapshots; chronological, entity-grouped splits; the rule baseline; an unsupervised anomaly score; graph features; a gated supervised model; full metrics with drift.
  - **Wallet classifier:** gains PR-AUC, precision@10 and a rule-baseline comparison.
  - **UI:** signal review form, ground-truth badge, ranking explanation, and a Models page.
- **ML readiness:** supervised ranking is **not ready**. There are no verified real labels; the gate is 50 confirmed and 50 rejected per chain. Only the baseline and the unsupervised score can run. The supervised path is exercised in tests with synthetic labels only, never stored.
- **Reviews:** three independent read-only reviews (no critical findings); their findings were fixed test-first (see `IMPLEMENTATION_LOG.md`).
- **Tests at the time (2026-11-14, upstream):** 1006 backend, 281 frontend unit tests, 221/221 browser checks, 9-step fixture 9/9; ruff, pyright, eslint and tsc clean. Not re-measured in the repair, apart from the totals above.
- **Not done:**
  - CI on these changes (not re-checked after the merge repair);
  - a Codespaces or phone run;
  - any live-chain verification.

**Stage 3 verification audit and repairs, 2026-11-13: committed and pushed with owner approval.**
- **Audit:** a read-only audit (two independent reviews plus a 9-step end-to-end fixture) found three HIGH correctness problems, all now fixed with tests (ADR-047, Proposed):
  - **H2:** funder links come from censored data (collectors keep only transfers ≥ 10 ETH or ≥ 500 SOL), so `funded_by` is now a `hypothesis` with a threshold caveat. Memory supersedes the old observed facts.
  - **H1:** capped relationship rebuilds now read the newest rows. A capped scan never weakens an existing edge and never invents a funder.
  - **H3:** a bounded, manual as-of discovery mode (`POST /discovery/run` with `as_of`) lets backfilled history produce candidates. Every detector query has an upper time bound, current-state detectors are skipped, and no alerts are raised.
- **Codespaces:** `.devcontainer/` installs dependencies only. `.devcontainer/start-preview.sh` starts the SYNTHETIC preview (API on 8000 behind the Vite proxy on 5173, sign-in required). The preview tool also allows the codespace's own forwarded origin, which was verified with simulated Codespaces variables. **Not yet run in a real Codespace or on a phone.**
- **Open (not in the approved scope):**
  - M1–M5 were fixed on 2026-11-14 (M1 ADR-048, `tests/security/test_http.py` local-mode/allowed-hosts/foreign-origin tests; M2, M3 and M5 in `IMPLEMENTATION_LOG.md` 2026-11-14; M4 via `discovery_lock` in `bip/api/routes/discovery.py` and `entities.py`). Rechecked 2026-11-22.
  - M6: Solana has fewer detectors and memory sources. Narrowed 2026-11-22: `solana_new_entities` v2 adds the program payer, repeat-payer counts and pool-mint context, and memory records Solana `deployed_by`, `pool` and `role:deployer` facts. Still missing: Solana reserve changes and holder concentration (data not stored; see `docs/SIGNALS.md`).
- **Live verification:** never done; all chain behaviour is tested against local fakes only.
- **Tests:** 953 backend tests, ruff and pyright clean; the e2e fixture passes 9/9.

**Five-stage programme, Stage 3 (Intelligence Memory and Autonomous Discovery), 2026-11-13: done offline; committed and pushed later the same day with owner approval (`ffc5b6f`).**
- **Memory:** an intelligence-memory registry and append-only fact history (migration v18; `bip/intel/memory.py`). It is filled from stored data only, bounded and resumable.
- **Review:** candidate review decisions with required reasons and an actor (`bip/discovery/review.py`).
- **Expansion:** bounded relationship expansion from seeds BIP chooses, producing hypothesis-labelled candidates (`bip/discovery/expansion.py`).
- **UI:** the wallet workspace has a Memory tab, the signal detail page has Review and Decision history panels, the Signals queue filters by review state, and Coverage has run history and expansion policies.
- **Status:** ADR-045 and ADR-046 (Proposed). Memory refresh and expansion jobs are off by default; nothing in this stage contacts a provider.
- **Tests:** 945 backend tests, ruff and pyright clean; 269 frontend tests, 221/221 browser checks.

**Five-stage programme, Stage 2 (Multi-chain Data Acquisition), 2026-11-13: done offline; committed and pushed later the same day with owner approval (`ffc5b6f`).**
- **Backfill and recovery:** bounded backward backfill and gap recovery for Ethereum and Solana (`bip/ingest/backfill.py`).
  - Live work has priority. Live and historical can each be paused (admin endpoints).
  - History no configured provider serves is recorded `provider_unavailable` and stops the backfill. Other providers are asked first.
- **Collectors:** the Solana collector stores allowlisted SPL transfers, and the Ethereum collector stores allowlisted ERC-20 transfers.
- **Providers:** the router counts BIP's own per-provider daily requests (migration v17) and honours optional daily caps. Provider facts were re-checked against official pages on 2026-11-13.
- **Status:** ADR-043 and ADR-044 (Proposed). Jobs are off by default. Everything is tested with local fakes only; no live provider was contacted in this stage.

**Five-stage programme, Stage 1 (Intelligence Foundation and Control Plane), 2026-11-13: done offline; committed and pushed later the same day with owner approval (`ffc5b6f`).** Audit by four read-only investigators, then a small additive build: migration v16 (`ingestion_checkpoints`, `coverage_ranges`), `bip/db/checkpoints.py`, both collectors wired to it, a persisted-state circuit breaker with a single half-open trial, read-only `GET /ingestion/checkpoints`, `GET /ingestion/coverage/{chain}`, `GET /system/budgets`, and `/settings` now reports the real auth mode. ADR-041 and ADR-042 (Proposed). 880 backend tests pass, ruff and pyright strict clean, frontend tsc and 245 tests pass. Four independent reviews and two repair rounds; see `IMPLEMENTATION_LOG.md`. The programme itself is recorded in `docs/IMPLEMENTATION_ROADMAP.md`.

**Autonomous build (2026-11-09/10): complete locally, committed and pushed to `claude/modest-fermi-0yklvj` (draft PR #2). CI on `cf07957`: backend `checks`, `frontend` and `secret-scan` all concluded success. Not deployed. Remaining items need a real host, rare live events or owner approval (see the BLOCKED register).** Verified locally: 836 backend tests, ruff and pyright strict clean, 245 frontend unit tests, 221 Playwright checks at 390x844, 820x1180 and 1366x850, `deploy/rehearse.sh` 11/11.

Earlier pass, **Backend completion pass (2026-11-08): implemented and verified offline.**
- **Ingestion hardening** (Stage 1 and its independent review): Solana v1, token accounts, placeholder and partial-row repair with attempt limits, oversized-log splitting, hash-checked finality upgrades, **orphan marking and exclusion from all derived reads**, with analyses marked stale and signals and relationships invalidated on a reorg.
- **Discovery** over stored canonical data: ten detectors, explainable scores, deduplication and cooldown, expiry, in-app alerts, promotion to a watchlist or case, detector review statistics. It does not scan the chain (see Blocked).
- **Entities**: evidence-backed relationships (`observed`/`hypothesis` only), search, transaction, token and contract detail, case notes and hypotheses, case timeline.
- **Security**: authentication (`BIP_AUTH__MODE=required`), server-side sessions, CSRF, origin checks, roles, throttling, audit log, a refusal to start unauthenticated on a reachable address. The frontend has a sign-in gate, protected routes, CSRF on writes and role-aware controls (verified in `required` mode at three viewport sizes); `mode=disabled` remains available on loopback only.
- **Operations**: detailed health and RPC usage, API metrics, verified backups, an in-process scheduler (off by default), retention.
- **ML**: feature drift monitoring and detector review statistics. Models are still only rules plus a synthetic-trained demo model; no real reviewed labels exist.
- **API reference** generated from OpenAPI and guarded by a test: `docs/API_REFERENCE.md`.
- Migrations v7 to v16 (additive; v16 `ingestion_checkpoints` and `coverage_ranges`; v11 `pool_events`, v12 `token_stats` and `pool_reserves`, v13 `solana_discoveries`, v14 `entity_labels`, v15 `entity_labels.requested_by`). ADR-032 to ADR-038 (all Proposed).

Earlier in this pass: **Stage 1 ingestion correctness (2026-11-08)**
- Solana transaction versions legacy, 0 and 1 are requested and parsed. Previously, v1 transactions (live on mainnet since 2026-09-15) produced placeholder rows.
- Placeholder rows from earlier runs are re-fetched and replaced by a real parse (bounded per run).
- Solana token accounts (SPL Token and Token-2022) are discovered per wallet run and scanned under a cap. Coverage reports discovery status, counts and what remains uncovered.
- Ethereum: an oversized `eth_getLogs` response splits the window instead of aborting the run. Stored transactions are upgraded to `finalized` only after their block hash is confirmed canonical (at most 5 blocks per run). Mismatches are reported as `reorg_detected`.
- Left open by Stage 1 and **done afterwards**: orphan exclusion in intelligence, partial Ethereum row repair, stale-label fixes in listings. Still open: provisional (`observed`) rows are used by intelligence and labelled, not excluded; provider retry and rate tuning is unchanged; no live provider was contacted.

Earlier phase: **UI integration (2026-11-06/07): implemented and verified offline.** See the capability matrix below and `IMPLEMENTATION_LOG.md`.

Earlier in this phase:
**UI integration, Milestone A (2026-11-06): specification only. No code changed.**
- Produced `docs/FRONTEND_ARCHITECTURE.md` (design system, grouped navigation, global search, wallet workspace, research persistence and traceability, responsive and touch rules, states) and `docs/FRONTEND_API_MAP.md` (page → endpoint map, gaps).
- Investigated the audit's console 404. It is the expected `404 not_found` for an unstored wallet, handled by the UI. A latent defect was found: unmatched routes return the same code. A fix is proposed in ADR-031.
- Milestones B–E are not started.

Previous phase:
**Stage 5: ML wallet classification and AI research**, on top of Stage 4. Built and verified offline.
- **No real ML model is trained.** No real, provenance-backed labelled wallets exist, so training on stored labels honestly returns `insufficient_data`. Classification uses the deterministic `bip-rules` baseline, plus an `experimental_synthetic` model only where someone explicitly trained the labelled synthetic demo set (this is enabled only on the fixture backend).
- **Controlled continuous retraining** (`bip/ml/continuous.py`, job `ml_continuous_training`, off unless `BIP_ML__CONTINUOUS_TRAINING_ENABLED`). A challenger is fitted without registering and replaces the served model only if its macro PR-AUC is not lower and its Brier is within `promotion_brier_tolerance` of the champion re-scored on the challenger's test split (no champion or a changed feature version promotes). A rejected challenger is never inserted in `ml_models`. Decisions live in `app_metadata` under `ml:continuous:<kind>:<chain>:`. Local data only. Tests: `tests/stage5/test_continuous_training.py`. Exposed read-only since 2026-11-23: `GET /ml/continuous` (switch, gate, last decision per model kind and chain; `tests/api/test_continuous_api.py`) and a "Continuous retraining" panel on the Models page; switched on from Setup.
- **No LLM is configured** (`BIP_AI__PROVIDER=none`). Investigations produce deterministic reports with that limitation stated. LLM synthesis is tested with a deterministic fake provider only.

Earlier phase:
**Stage 4: budgeted provider capability prober and reliability intelligence**, on top of Stage 3 (wallet intelligence, cross-provider verification, relationship graphs). Built and verified offline.
- **No live probe has been run.** On 2026-11-04 the proxy status showed the same egress policy that refused CONNECT to the RPC hosts on 2026-11-03, so, as instructed, no identical failing request was repeated. Every provider capability is therefore `not_tested` in a real database. Fixture runs exist only on the offline fixture backend and are labelled.
- **Live provider verification is still blocked.** The bounded live retry on 2026-11-03 at 17:25Z reached 0 of 2 keyless providers (DNS fails direct; the proxy refuses CONNECT with 403). No real Ethereum or Solana provider has answered a BIP request yet.
- **No evidence has been corroborated live.** Corroboration needs two providers on independent infrastructure. Only one keyless provider per chain is configured, so a corroboration request reports `could_not_run`.
- (Stage 4 note, superseded) Authentication was added later: `BIP_AUTH__MODE=required` with server-side sessions, CSRF and roles.

## Capability matrix (2026-11-07)

Statuses:
- **Complete and verified:** implemented, with automated tests and a real-browser or real-process check.
- **Implemented, needs verification:** works offline, never exercised against real external systems.
- **Partial:** some parts exist.
- **Not implemented.**
- **Blocked:** needs an external dependency.

| Capability | Status | Evidence / blocker |
|---|---|---|
| Frontend styling in `vite` dev (the phone's unstyled-page bug) | Complete and verified | Root cause: the CSP blocked Vite's inline dev styles. Per-command CSP (`src/csp.ts`), Chromium check |
| Backend-offline handling (proxy 502s) | Complete and verified | `client.test.ts`; single banner; Chromium with no backend |
| Grouped navigation, skip link, titles, focus on navigation | Complete and verified | `App.test.tsx`, e2e |
| Global wallet search (Ethereum and Solana) | Complete and verified | `search.test.ts`, `WalletSearch.test.tsx`, e2e |
| Responsive layout: Galaxy S24 FE 412x915 touch and 1360x900 | Complete and verified | `e2e/layout.mjs` (all routes, seeded data): no overflow, targets ≥ 44/32 px |
| Wallet workspace (8 tabs) driven by `/wallets/{c}/{a}/status` | Complete and verified | `workspace.test.tsx`, `test_wallet_status.py`, e2e |
| `route_not_found` vs `not_found` | Complete and verified | `test_wallet_status.py`, `App.test.tsx` |
| Research history and run page with report provenance (report v1.1.0) | Complete and verified | `runpage.test.tsx`, `test_research.py`, e2e incl. backend restart |
| Research runs linked to cases (migration v6, additive) | Complete and verified | `test_case_research_links.py` (v5→v6 with data), e2e |
| Finding → case attachment from the Evidence tab | Complete and verified | `task10.test.tsx` (the endpoint existed in Stage 3) |
| Label curation and training-gate progress | Complete and verified | `test_ml.py`, `task10.test.tsx` |
| Provider detail with capability history | Complete and verified | `task10.test.tsx`, layout |
| Watchlist filter and batch analysis | Complete and verified | `watchlists.test.tsx`, real-backend click |
| Backend without scikit-learn (Android path) | Implemented, needs verification on the device | `test_ml_optional.py` (subprocess with ML imports blocked), a venv built with `--no-group ml --no-dev`. **Not yet run on the owner's ARM64 proot** |
| Ethereum and Solana adapters, ingestion, provenance, idempotency | Implemented, needs verification | Offline fakes only. **Blocked:** the sandbox egress policy denies RPC hosts |
| Cross-provider corroboration | Blocked | Needs a second independent provider per chain (free account, owner approval) |
| Capability prober / live provider evidence | Blocked | Network policy; run `make probe` from an allowed network |
| Wallet intelligence, flows, graph, detectors, research leads | Implemented, needs verification | Offline fixtures only; no real-data output yet |
| ML classification pipeline | Partial | Pipeline, rules baseline and synthetic demo work. **No real model** (no real labels) |
| AI research with an LLM | Implemented, needs verification | Fake LLM only; no Ollama configured here |
| Authentication / multi-user | Superseded: implemented later (sessions, CSRF, roles, frontend sign-in; see the component table) | `tests/security/`. Off by default |
| Graph list-view alternative, sticky table headers | Not implemented | Deferred (see `docs/FRONTEND_ARCHITECTURE.md` status) |
| Transaction-hash search | Not implemented | Recognised and declined in the UI |
| Production deployment, PostgreSQL | Not implemented | ADR-gated; not requested yet |

## Status by component (honest labels)

| Component | Status | Evidence |
|---|---|---|
| Stage 1 foundation and BIP 0.1 app (settings, security, storage, contracts, API, SQLite, dashboard) | Implemented and tested | Unchanged behaviour; existing tests pass |
| Provider registry: 16 entries, read-only method allow-list, host allow-lists, unknowns kept unknown | Implemented and tested | `tests/stage2/test_registry_and_rpc.py` |
| Provider lifecycle (registered → … → healthy/degraded/unavailable/disabled), enable/disable | Implemented and tested | Registry, router and API tests |
| Router: capability gating, identity verification, bounded retries with backoff and jitter, 429/Retry-After, unsupported-method memory, call budget, throttle | Implemented and tested (offline) | `tests/stage2/test_router.py` |
| HTTPS transport: IP pinning, DNS-vs-unsafe distinction, no redirects, size cap, proxy mode | Implemented and tested | Offline tests. Against a real allowed host (pypi.org, not an RPC provider) via proxy: TLS tunnel OK, a 301 redirect was refused, the size cap triggered |
| Ethereum adapter and parsers (blocks, tx, receipts, logs, ERC-20/721 Transfer, native value) | Implemented, tested offline. **Not tested against a real provider** | Fixtures in `tests/stage2/fakes.py` |
| Solana adapter and parsers (signatures, tx legacy/v0/v1, fees, errors, System/SPL transfers, balance changes, token accounts, placeholder repair) | Implemented, tested offline. **Not tested against a real provider** | `tests/stage2/test_stage1_ingestion.py`, `tests/stage2/test_parsers.py` |
| Wallet ingestion (bounded, resumable, idempotent, provenance, raw payloads, errors recorded) | Implemented and tested (offline) | `tests/stage2/test_ingestion_api.py` |
| Migration v2 (in place, preserves v1 data) | Implemented and tested | v1 fixture upgrade test |
| API: providers, health check, chain network and latest block, wallet transactions/transfers/balance changes, ingestion jobs | Implemented and tested (offline transport) | API tests |
| Dashboard: Providers (health check, details, enable/disable), Chains (fetch head), Wallet retrieval and observations, Overview metrics | Implemented and tested | Vitest, plus e2e Phase B on fixture data |
| Live smoke command (`make live-smoke`) | Implemented. **Runs: 0/2 keyless providers reachable** (DNS blocked direct; proxy CONNECT refused, 403) | 2026-11-03 runs, latest 16:59 UTC |
| Migration v3 (provider observations, evidence verifications, analysis runs, anomaly observations, research leads, `transactions.created_contract`) | Implemented and tested (additive, idempotent, v1 data preserved) | `tests/stage3/test_findings_opportunities.py` |
| Cross-provider corroboration (infrastructure groups, corroborated / conflicted / invalidated / unverified, per transaction) | Implemented, tested offline with a second fake provider. **Never run live** | `tests/stage3/test_intel_api.py` |
| Wallet profile (scope-labelled), behaviour rules, anomaly detectors (5), flows, bounded graph, research leads, findings | Implemented and tested on synthetic data and fake-RPC ingestion | `tests/stage3/test_analytics.py`, API tests |
| Dashboard: Wallet intelligence sections, Capital Flows, Relationship Graph (SVG: zoom, pan, details), Opportunities, Overview verification metrics, demo-data banner | Implemented and tested | Vitest, e2e Phase B on offline fixtures |
| Migration v4 (probe runs, capability observations, reliability snapshots, consistency checks) | Implemented and tested (additive; v3 evidence survives) | `tests/stage4/test_prober.py` |
| Capability prober: catalogue (Ethereum 12, Solana 14 capabilities), server-enforced budgets, environment/provider failure classification, historical coverage labels | Implemented, tested offline. **Never run against a real provider** | `tests/stage4/test_prober.py` |
| Provider reliability (sample-size rules) and cross-provider consistency (like-for-like, independence-aware) | Implemented and tested | Same |
| Provider intelligence console (profiles, capability matrix, preview, bounded run, results, history, reliability) | Implemented and tested | Vitest, e2e Phase B |
| `make probe` (opt-in live probe CLI) | Implemented; not run here (network policy) | — |
| Migration v5 (features, labels, reviews, model registry, training and evaluation, classifications, research runs, plans, tool calls, claims, reports, model usage) | Implemented and tested (additive) | `tests/stage5/` |
| ML classification: taxonomy (10 account types, 25 roles), 27 versioned features (missing ≠ zero, as-of leakage control), rules baseline, scikit-learn training (out-of-time split, calibration, validated thresholds, Isolation Forest, HDBSCAN), abstention, contracts | Implemented and tested. **Only synthetic-trained models exist; no real-world metrics** | `tests/stage5/test_ml.py` |
| AI research: interpreter, fixed planner, 10 typed tools with permissions, 8 specialists, claims with statuses, LLM synthesis (validated and screened), budgets, cancellation, recovery, rerun, reports | Implemented and tested with a fake LLM. **No real LLM used** | `tests/stage5/test_research.py`, `test_pipeline.py` |
| AI Research page (classification, plan preview, progress and cancel, report, model registry and evaluation, AI provider status) | Implemented and tested | Vitest, e2e Phase B |
| UI integration Milestones B–D (grouped navigation, global search, wallet workspace, research history page, case ↔ research links, label curation UI, wallet status endpoint) | Implemented and tested | See capability matrix |
| Ethereum finality upgrade (hash-checked, bounded) and oversized log splitting | Implemented and tested offline. Downstream intelligence does **not** yet filter provisional events | `tests/stage2/test_stage1_ingestion.py` |
| Orphan handling: marking, exclusion from intelligence, invalidation of analyses, signals and relationships | Implemented and tested offline. Trusts one provider's canonical hash at a finalized height | `tests/stage2/test_stage1_review.py`, `tests/discovery/test_pipeline.py`, `tests/entities/test_relationships.py` |
| Discovery: 10 detectors, scoring, dedupe, cooldown, expiry, alerts, promotion, review statistics (migration v7) | Implemented and tested. Works over stored data only; **no chain-wide collector** | `tests/discovery/` |
| Entity relationships, search, transaction/token/contract detail, case notes and timeline (migration v10) | Implemented and tested | `tests/entities/` |
| Authentication, sessions, CSRF, roles, throttling, audit log (migration v8) | Implemented and tested, **including the frontend sign-in** (in-memory CSRF token, role-aware controls, 116 browser checks at phone, tablet and desktop sizes) | `tests/security/` |
| Health, usage, metrics, backups, scheduler, retention (migration v9) | Implemented and tested. Not measured on the VPS | `tests/ops/`, `docs/OPERATIONS.md` |
| VPS deployment kit (`deploy/`, `python -m bip.tools.preflight`): not applied to any host | Implemented; pre-flight tested; `deploy/rehearse.sh` runs the real steps locally (template, pre-flight, admin, API on a 0660 socket, sign-in and CSRF, backup): 11 of 11 pass. **No systemd, proxy, TLS or real host was involved** | `tests/unit/test_preflight.py` |
| Populated development preview (`make preview` + `make web`): SYNTHETIC data, sign-in required, real detectors and APIs, "Demo data" banner on every page | Implemented and checked in a browser at phone width (13 signals from 9 detectors) | `tests/preview/serve_preview.py` |
| Dashboards: Signals (feed, filters, detail with explanation, evidence, provenance and attribution, dismiss and promote), Alerts (with unread badge and rules), Coverage (both collectors, gaps, recognised programs, detector catalogue, admin-only "Run once" behind a confirm dialog), Attribution (propose, review, approved labels), System (health, jobs, backups) | Implemented, with an on-demand "Run discovery now" (analyst, database only); 245 unit tests and 221 browser checks at phone, tablet and desktop sizes. **Populated signal and alert states are covered by unit tests with SYNTHETIC data only**; the browser suite shows honest empty states there | `frontend/src/pages/*.test.tsx`, `frontend/e2e/smoke.mjs` |
| Reviewed entity labels (migration v14, `/entities/labels*`, attribution on signals) | Implemented and tested offline with synthetic data | `tests/entities/test_labels.py` |
| Solana finalized-slot collector (migration v13, detector `solana_new_entities`, `POST /discovery/collect/solana`, job `solana_scan` off by default) | Implemented and tested offline with synthetic fixtures | `tests/collector/test_solana.py` |
| Collector feeds (migration v12: `token_stats`, `pool_reserves`; detectors `new_token_activity`, `pool_reserve_change`, `holder_concentration`) | Implemented and tested offline with synthetic fixtures | `tests/collector/test_events.py` |
| Bounded Ethereum block collector: contract creations, large native transfers and Uniswap v2/v3-style pool-creation events (migration v11, detector `new_liquidity_pool`) from finalized blocks, no supplied address needed. **Off by default; never run live**, tested against fakes only | Implemented and tested offline | `tests/collector/`, ADR-038 |
| ML feature drift monitor | Implemented and tested on simulated data. Needs real model and feature history to mean anything | `tests/stage5/test_drift.py` |
| Real-data intelligence output | **None yet**: every analysed record so far is an offline fixture (labelled "Demo data") | — |
| AI research, historical crawler, live followers, Parquet lake | Planned | — |
| Strategies (classifier, copy-trader, meme-momentum, dev-tracker) and `/strategies` page | Implemented on fixtures; heuristic, every output labelled a hypothesis with limitations; unchecked facts reported as not checked (2026-11-22); no real-data output and no calibration | `tests/stage5/test_strategy_honesty.py`, `tests/stage5/test_advanced_strategies.py`, `tests/stage5/test_strategy_api.py`, `frontend/src/pages/strategies.test.tsx` |
| Temporal graph explorer | Implemented and tested offline | `tests/intel/test_graph_explorer.py`, `tests/stage3/test_graph_explorer_api.py`, `frontend/src/pages/explorer.test.tsx` |
| Analyst curation of classification labels (`curation_feedback`, `/curation`) | Implemented and tested offline; separate from the Stage 4 signal review lifecycle | `tests/api/test_curation_api.py`, `frontend/src/pages/curation.test.tsx` |
| Investigations workbench (cases, evidence, hypotheses, leads, templates; migration 20; curation feedback is 21; repair migration 22) | Implemented and tested; restored by the 2026-11-21 repair | `tests/investigations/`, `tests/api/` |
| Free multi-source acquisition fetcher (`bip/acquisition/`) | Fetcher and RSS/Atom parsing wired into web feeds (2026-11-23, ADR-058) over the hardened transport; the Nitter, exchange and BigQuery adapters are still unwired | `tests/acquisition/test_acquisition.py`, `tests/web/test_feeds.py` |

## BLOCKED register (goal items not built, and why)

Nothing below is claimed as working. Each needs an owner decision; none was attempted live.

| Goal item | State | Blocked by | Owner decision needed |
|---|---|---|---|
| Ethereum discovery without addresses | **Partial**: creations, large native transfers, v2/v3-style pool creation (finalized blocks, bounded, off by default) | Never run live | Approve live provider use and quota |
| Solana discovery without addresses | **Built, bounded; live-checked on solana-public 2026-11-09** (142 slots, about 31,000 transactions, versions legacy/0/1 all parsed, 2,680+ failed transactions correctly skipped, no continuity breaks, 3 to 101 requests per invocation): `SolanaCollector` reads finalized slots (`getBlock`, versions 0 and 1) for new mints, upgradeable-loader program deployments, Raydium AMM v4 and Orca Whirlpools pool initialisations, and large SOL transfers. Gaps recorded; blockhash continuity checked | **SPL `InitializeMint2` verified on a real event (2026-11-10)**: a real mint (9 decimals) was decoded and independently matched by an 82-byte Token-program account allocation; about 100,000 transactions in about 350 slots were scanned in total. **Program deployments and pool initialisations were never seen live** (hundreds of Orca and tens of Raydium instructions occurred, none a pool initialisation), so those layouts rest on official sources and synthetic fixtures; other pool programs, SPL transfers, holders and reserves are not covered | None |
| ERC-20 transfers chain-wide, new-token discovery | **Built (Ethereum, bounded)**: one topic-filtered `eth_getLogs` per collected range, counted per token; transfers of pooled tokens stored. **Measured live (publicnode-eth, 2026-11-09)**: about 285 to 750 ERC-20 `Transfer` logs per block, far under the 10,000 cap, so earlier notes saying volume exceeded provider limits were wrong. PublicNode refuses address-less `eth_getLogs` over more than one block, so the collector goes block by block (one request per block per feed) | **Pool and reserve decoders verified on real events (2026-11-10)**: 62 real Uniswap v2 `PairCreated` and 14 v3 `PoolCreated` logs (5,000 blocks) all decoded, the pools have contract code, and 20 real `Sync` logs decode to plausible reserves; an end-to-end run over a window with a real new pair stored the pool and its real reserve updates. Not seen live: factories other than Uniswap v2/v3 | None |
| Event streams (WebSocket/gRPC) | **Not built** | Provider-specific, may be paid | Provider choice |
| Liquidity/reserve changes, holder concentration | **Partial**: v2-style `Sync` reserves of known pools; holder concentration as observed net inflow of stored transfers (not balances). v3 pools and true balances not covered | `eth_call balanceOf`/indexer for real holdings | Data source for balances |
| Exchange / entity attribution | **Mechanism built**: reviewed entity labels (proposal, evidence, person-only approval, separate reviewer when auth is required), shown on signals only once approved. **No labels exist**: none were invented, so every entity is unattributed until a person approves one | Real labels and sources, supplied by analysts | Supply labels |
| Frontend sign-in and CSRF handling | **Built and verified**: sign-in gate, session restore after reload, CSRF on writes, 401/403/429 messages, role-aware controls, change password; e2e in `required` mode at three viewport sizes | Not deployed anywhere; lockout is indistinguishable from a wrong password in the UI (the API returns the same 401) | None |
| Classifier on real labels | **Not trained** | No reviewed labels exist | Supply labels |
| Live LLM synthesis / AI label proposals | **Built, not exercised**: `POST /entities/labels/suggest` grounds proposals in stored signals and drops anything uncited. Checked 2026-11-09: `BIP_AI__PROVIDER=none` and nothing listens on 127.0.0.1:11434, so no model was contacted | A reachable local Ollama and an installed model tag | Configure Ollama (optional) |
| Second-provider orphan confirmation | **Not built** | Needs a second approved provider | Provider choice |
| Commit, push, PR | **Done**: pushed to `claude/modest-fermi-0yklvj`, draft PR #2, CI green on `cf07957` | Not merged and not deployed (never done without the owner) | Review and merge |
| Real-host deployment (systemd, reverse proxy, TLS) | **Kit built and rehearsed locally** (`deploy/`, `deploy/rehearse.sh` 11/11, `systemd-analyze verify` shows only missing binaries on this machine). Never run on a real host | Needs the VPS | Deploy |

## Blockers
000. **Discovery without supplied addresses is built and bounded** (Ethereum `ChainCollector` and `SolanaCollector`, admin endpoints, optional scheduled jobs, all off by default; see the register above for what each covers). **Still blocked or not covered:** event streams (WebSocket/gRPC, provider choice), true holder balances and v3 reserves (need `eth_call`/an indexer), Solana program deployments and pool initialisations never seen live, factories other than Uniswap v2/v3 and `collector.extra_factories`, and exchange flows without reviewed labels. The collectors are not chain indexes.
000. **Superseded earlier text removed:** older notes here said the Solana collector, ERC-20 activity and reserve changes were unbuilt; they are built (see the BLOCKED register).
000. **Real reviewed labels** are still needed before any real classifier is trained; the LLM provider (Ollama) was not contacted.
00. **Real labelled wallets** (verified, corroborated or analyst-reviewed, with provenance) are needed before any real model can be trained. A local Ollama model is needed for AI synthesis, and must not change the owner's existing models.
0. **Live provider capability evidence** needs `make probe` from a machine (or environment) whose network allows the RPC hosts.
1. **Network policy (authoring sandbox):** on 2026-11-03/04 the RPC hosts were denied. By 2026-11-09/10 `publicnode-eth` and `solana-public` were reachable through the proxy and bounded live checks ran (see the register). Other providers remain unconfigured and unverified.
2. **Credentials:** Alchemy, Infura, Ankr, QuickNode and Helius need free accounts and keys (`BIP_PROVIDER_*_URL`). None are configured. No accounts were created.
3. **Corroboration needs a second, independent provider per chain** (e.g. an Infura or Alchemy free account for Ethereum, Helius or Alchemy for Solana). This needs owner approval to create the account.
4. **PublicNode Solana hostname** is unconfirmed (sources disagree). It is left unconfigured.

## VPS (owner's Contabo, 8 vCPU / 24 GB RAM / ~145 GB disk, ~94% used at last measurement)
Untouched by BIP. No installs, downloads or deletions have been made. The default `BIP_MAX_DATA_BYTES` is 5 GiB, and the free-space floor is 5 GiB / 5%.

## Branches
- `claude/modest-fermi-0yklvj`: BIP work (this branch, draft PR #2).
- `claude/nifty-ptolemy-1emo3n`: separate Graphify developer tooling. Not merged, not part of BIP code.

## Awaiting owner approval
0. Migration numbering: the local migrations were renumbered 6/7 to 20/21 in the repair, and migration 22 creates the upstream v6/v7 tables on databases from the pre-merge local line (`SCHEMA_VERSION` 22). ADR-051 (Proposed) records this and the analyst-write grant for cases and curation; both await owner approval.
1. ADRs 001–031 (all Proposed). ADR-030/031 (wallet workspace and research ↔ case link; wallet status endpoint and `route_not_found`) are implemented provisionally. ADR-027 to ADR-029 (scikit-learn plus rules baseline; deterministic planner with LLM synthesis only; in-process bounded research runs) are implemented provisionally. ADR-025/026 (budgeted manual prober; reliability sample rules) are implemented provisionally. ADR-021 to ADR-024 (provider independence groups, on-demand SQLite intelligence, reproducible runs, research leads not recommendations) are implemented provisionally. Already implemented provisionally: ADR-004, ADR-014 to ADR-016, and ADR-017 to ADR-020 (TOML registry, stdlib transport, synchronous bounded ingestion, log-based Ethereum discovery).
2. Storage target beyond the ~5 GB prototype cap.
3. Free accounts: Alchemy, Infura, Chainstack, Helius, Etherscan, GitHub PAT, Google Cloud BigQuery sandbox.
4. Where Postgres (and later Redis) run, and with what resource limits.
5. Initial scopes: contracts, programs, tokens and wallets to watch first.
6. ~~Alert channel (Stage 12).~~ Decided 2026-11-22: Telegram (ADR-054). Owner steps: create the bot and set the variables (`docs/OPERATIONS.md`).
7. Web-fetcher User-Agent contact string.
8. Remote LLM providers allowed, or local Ollama only.
9. UI: self-hosted IBM Plex fonts or system fonts (default); confirm transaction-hash search stays out of scope (`docs/FRONTEND_ARCHITECTURE.md` §12). Note: `/search` now matches stored transaction ids; confirm that is wanted.
10. ADR-032 to ADR-040 (all Proposed; implemented provisionally; ADR-039 Solana collector, ADR-040 reviewed entity labels).
11. Switching to `BIP_AUTH__MODE=required` the reverse-proxy/VPN choice, and the first administrator.
12. Running the block collector against a live provider (`POST /discovery/collect/ethereum` or `BIP_WORKERS__COLLECTOR_ENABLED`): it spends provider quota (about one full-block call per block plus one receipt per candidate; default 20 blocks and 60 receipts per run). Enabling the scheduler (`BIP_WORKERS__ENABLED`), backups, and above all `watchlist_refresh`, which spends provider quota.
13. Whether to confirm an orphaned block with a second provider before orphaning, and whether to build a chain-wide collector (with its data source and cost).
14. Partly done: Solana v1 handling was live-checked on `solana-public` (legacy/0/1 parsed). Still open: `getTokenAccountsByOwner` support and token-account discovery on a real provider.

## Provider catalogue (2026-11-21)

The registry lists nine more free or free-trial providers (chainstack, drpc, getblock, moralis, coingecko, birdeye, solscan, dune, bitquery) as catalogue entries with no adapter and no configuration. A live probe on 2026-11-21 reached PublicNode Ethereum and the Solana public endpoint. No stored wallet labels exist, so only synthetic-data models (`experimental_synthetic`) have been trained; their metrics are not evidence of real accuracy.

## Known limitations
- Ethereum wallet history is discovered only through Transfer logs in the last 2,000 blocks (configurable). Plain ETH transfers without logs, internal transfers and ERC-1155 are not covered.
- Solana history is bounded to the most recent signatures per run. Cursors continue older history on later runs.
- Every ingested record is `unverified` until corroborated, and corroboration cannot run until a second, independent provider is configured.
- Intelligence describes the *retrieved dataset* only. On Ethereum that misses plain ETH transfers without logs, so frequency and counterparty metrics undercount.
- Detector thresholds are documented defaults, not calibrated on labelled data. No USD values (no price source).
- Graph and flows are computed per request from SQLite within record limits (ADR-022). Parquet/DuckDB is justified only once the measured triggers in ADR-022 are hit.
- Ingestion is synchronous, one run at a time. A run can take tens of seconds on rate-limited public endpoints.
- `GET /chains/{chain}/latest-block` performs a network request and stores an observation. It is also exposed as POST, which the dashboard uses.
- Authentication exists (`BIP_AUTH__MODE=required`) but is **off by default**; the bundled frontend has a sign-in gate (added 2026-11-10). In `disabled` mode the API refuses to start on a non-loopback address. A cross-site request from a local browser could still call the unauthenticated local API.
- SQLite is single-host and single-writer. It is fine for one process (ADR-015, assessment in `docs/OPERATIONS.md`); it has not been load-tested on the VPS.
- The disk guard measures the data directory on every write request. That is acceptable at prototype scale, but it should be cached once the lake grows.
- The frontend CSP is a `<meta>` tag. Vite's dev server sends no security headers; production static hosting must add them.
- `npm audit`: one moderate advisory (minimatch ReDoS) inside ESLint's dependency tree. It affects development tooling only, not the shipped bundle. The only "fix" downgrades ESLint to v4, so it was not applied.
- Unknown top-level `BIP_*` variables are refused at startup (ADR-053). A new tool variable must be added to the allowlist in `bip/config/settings.py`.
- EIP-55 checksums are verified on mixed-case input. Single-case input carries no checksum and is accepted. EVM addresses are stored lower-cased.
- Redaction patterns are heuristics; only exact registered secret values are guaranteed to be removed.
- Provider limits in `docs/PROVIDER_REGISTRY.md` are still search-derived (`verified_at: null`).
- Context7 and the GitHub plugin failed to connect in the authoring sessions; library behaviour was confirmed by running the installed versions (pydantic 2.14.2, pydantic-settings 2.16.2).
- Discovery, relationships and signals describe **stored** data. A wallet BIP never ingested is invisible to them, and "new", "dormant" and "normal" mean *in the stored data*.
- Provisional (`observed`) rows are used by intelligence and labelled; only orphaned rows are excluded.
- ML features and classifications already stored are not recomputed after an orphan event; stored analyses are marked stale instead.
- Orphaning trusts a single provider's canonical hash. Dashboard counters still count orphaned transactions.
- Token-account history is bounded (5 accounts, 10 signatures each per run) and only the public Solana endpoint is declared to support `getTokenAccountsByOwner`.
- Resource figures in `IMPLEMENTATION_LOG.md` come from this sandbox, not from the production VPS.
- Since 2026-12-01 the VPS test deployment has 7 keyed providers configured (infura/ankr/alchemy/dwellir/blockpi for Ethereum; alchemy/validationcloud for Solana). All passed health checks, and one manual collection per chain succeeded through them. Scheduled collectors remain off. The production install (systemd, Caddy, `/etc/bip`) has not been done: it needs root.
- Since 2026-12-01 NodeReal and dRPC (now `drpc-eth`, an RPC provider, 100-block log limit on Free) are also configured and healthy, so 9 keyed providers are set up in total.
- **Wallet clusters and money movement v1** (2026-12-01, ADR-061 Proposed): rule-based clusters (deposit reuse, shared funder, sweep; weak mutual links shown only) with hub and size guards, movement classes and inter-cluster flows, computed on demand; a `Clusters` page with a bubble map and evidence; a free `expand` action that grows stored data around a seed. Live: 1 cluster of 4 wallets from 115 stored transfers; more data is needed for richer clusters.

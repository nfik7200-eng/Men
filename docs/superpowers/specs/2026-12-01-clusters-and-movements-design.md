# Wallet clusters and money movement, version 1 (zero cost)

Status: design for ADR-061 (Proposed). Owner goal, 2026-12-01: "I am focusing on movement of crypto and wallet clustering",
"build a solution that doesn't incur a cost". The full owner vision (labels for whales, devs, hackers, insiders, copy traders;
trends; risk appetite; a graph where clusters form) is staged. This is the first stage, the base the others need.

## Intent

- Group wallets that are probably controlled together (a "whale with many wallets") and show the evidence for every link.
- Classify each stored transfer (buy, sell, exchange deposit, internal move, plain transfer, mint/burn, unknown) and add up
  flows between clusters, so the owner sees where money goes.
- Cost nothing: rules only (no training, no GPU), no new paid service, no new dependency, existing free RPC keys.

## Non-goals and anti-goals

- No real-world identity. A cluster means "probably one controller", a hypothesis. Never a name (CLAUDE.md §2.11).
- No predictions presented as facts. Flow summaries are observations; anything about "what happens next" is out of scope here.
- No USD values in v1 (BIP has no price history). Amounts are native units, scaled when decimals are known, else `null`.
- No merging on weak evidence (timing, shared counterparties): that would produce false "whales".
- Anti-goal: mega-clusters through exchanges, routers or popular contracts. A wrong giant cluster is worse than none.

## Research basis (three parallel research agents, 2026-12-01)

- Clustering: Victor 2020 "Address clustering heuristics for Ethereum" (deposit-address reuse, airdrop multi-participation,
  self-authorization; https://www.ifca.ai/fc20/preproceedings/31.pdf), Tutela (https://arxiv.org/html/2201.06811), Solana
  fee-payer and first-funder practice. Key lessons: merge only on strong links; exclude hubs before merging; cap degree and
  cluster size; remove the deposit address itself from the user cluster; missing links mean "unknown", not "unrelated".
- Movement: BIP stores `transfers` (native, ERC-20/721/1155, SPL) and `pool_events`; swaps are decoded nowhere; prices exist
  only as the latest CoinGecko value. Swap detection from transfer legs in one transaction is possible but heuristic.
- UI: graphs are hand-drawn SVG (no library). A cluster bubble view fits without a new dependency.

## Approaches considered

1. **Rules over stored data, computed on demand (chosen).** Deterministic, explainable, no schema change, works today; limited
   by how much data BIP has stored, so it ships with a bounded, free "expand around a seed" action.
2. Persisted clusters with history tables (new migration, rebuild job). Better for alerts on cluster changes; more moving parts.
   Deferred to the next stage, once the rules have been seen working on real data.
3. Learned clustering (graph embeddings, GNN). Needs labels and compute; contradicts "no training, no cost". Rejected.

## Design

### Clustering (`bip/intel/clusters.py`, version `clusters-1.0.0`)

Input: canonical (non-orphaned) `transfers` of one chain, newest first, bounded by `max_rows`; `entity_relationships`
(`funded_by`); contract knowledge (`transactions.created_contract`, `wallet_labels` account types, `entity_labels`).

Excluded from clusters (hubs): contracts and token contracts; addresses with an approved `entity_labels` category exchange,
bridge or protocol; the zero address; base assets; any address whose distinct-counterparty degree exceeds `hub_degree`
(default 50) in the scanned window.

Link rules (each link: rule id, version, strength, the two addresses, evidence tx ids capped at 20, parameters):

| Rule | Strength | Definition |
|---|---|---|
| `deposit_reuse` | strong | D is a behavioural deposit address: it received from ≥ 1 sender, and ≥ 80% of each inflow left D to one hub H within 3,200 blocks (Ethereum) or 10,000 slots (Solana), same asset, amount equal (tokens) or within 0.01 native (gas); H collects from ≥ 2 such D. All senders into the same D are linked to each other. D and H are not cluster members. |
| `shared_funder` | medium | Several wallets' stored `funded_by` points to the same funder F, F funds ≤ `max_funded` (default 20) wallets and is not a hub. Recipients are linked to each other (star through F; F itself joins only if it also received nothing from a hub, i.e. it is not excluded). |
| `common_sweep` | medium | Several wallets each sent ≥ 80% of their stored outflow of an asset to the same non-hub collector C, which collects from 2..`max_funded` such wallets. The wallets and C are linked. |
| `mutual_transfers` | weak | ≥ 3 transfers in each direction between a pair. Shown, never merged. |

Merging: union-find over links whose strength ≥ the requested level (`strong` = strong only; `probable` = strong + medium;
default `probable`). Before each union, refuse if the merged size would exceed `max_cluster_size` (default 50); a refused
merge is reported as a "possible unlabelled service" note with its link. Cluster id = `c:<chain>:` + first 12 hex of
sha256(sorted members + version), so the same input gives the same id. Cluster basis: `statistical_signal` if it contains a
strong link, else `hypothesis`. Clusters of one wallet are not listed.

### Movement classes (`bip/intel/movements.py`, version `movements-1.0.0`)

Per stored transfer, first match wins: `mint` / `burn` (already set by parsing); `cex_deposit` (to a behavioural deposit
address D); `internal_move` (D→H, or both ends in the same cluster); `swap_buy` / `swap_sell` (in one transaction an address
sends one asset and receives a different one; receiving a non-base asset is a buy of it, sending a non-base asset for a base
asset is a sell; base = native coin and `BASE_ASSET_ADDRESSES`); `transfer` (both ends are non-contract addresses);
otherwise `unknown`. Each classification carries its rule id and basis (`observed` for mint/burn, `heuristic` otherwise).

Flows: transfers aggregated by (source group, target group, asset) where a group is a cluster or the single address; sum of
`amount_raw` as an integer string, scaled amount only when every row's decimals are known, count, first/last seen, class
counts, up to 5 evidence tx ids. Missing amounts are counted, never added as zero.

### Free data growth: expand around a seed

`POST /clusters/{chain}/expand` (admin): ingests the seed wallet, then up to `limit` (default 5, max 10) of its stored
counterparties that are not hubs and not yet ingested, one at a time through the existing wallet ingestion (router, free
providers, existing per-run caps). Reports what was ingested and requests used.

### API

- `GET /clusters/{chain}?level=probable|strong&limit=` → clusters (id, size, basis, rules count, members preview, totals),
  inter-cluster flows, movement class totals, notes (refused merges), limits and truncation.
- `GET /clusters/{chain}/{cluster_id}?level=` → members (with account type and label hints) and links with evidence.
- `POST /clusters/{chain}/expand` → see above.
GET = viewer, POST = admin (fail-closed default). Responses use the intelligence envelope (`data_origin`, analyzer version)
and a fixed `statement` that clusters are not identity claims.

### Screen

New "Clusters" page next to Graph: bubbles laid out deterministically on a spiral by size (radius ∝ √members), flow lines
between clusters (width ∝ log count), a side panel with members and each link's rule and tx ids, a movement-class summary, a
strength switch (strong / probable), and an admin "expand around a wallet" form. Hand-drawn SVG, no new dependency.

## Evaluation

- Golden fixture test: a synthetic ledger with a funder fanning out to wallets, an exchange-like hub that must not merge
  anyone, a deposit pattern, a sweep, unrelated wallets sharing one popular counterparty. Assert exact membership.
- Determinism (same input → same ids), size cap refusal, hub exclusion, flow totals equal the sum of underlying transfers.

## Left to the builder / later stages

Persisted clusters and change alerts; USD values (stablecoin-pool prices); curated exchange/bridge/mixer list with source
URLs; Solana co-signer and authority rules (need signer parsing); ERC-20 approval self-authorization (needs Approval logs);
labels (whale, dev, insider, exploiter, copy trader) on top of clusters; signal replay for lead time.

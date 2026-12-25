"""Persistence and enrichment pipeline for zero-key free non-RPC blockchain data providers.

Saves deduplicated snapshots into external_intel_snapshots, entity-scoped training samples into
ml_training_samples, and unseen-holdout evaluation reports into ml_model_evaluations, with
bounded retention so disk usage remains well under BIP_MAX_DATA_BYTES.
"""

from __future__ import annotations

import hashlib
import json
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import delete, func, select, text
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from bip.config.settings import Settings
from bip.core.logging import get_logger
from bip.db import schema
from bip.db.repository import Repository
from bip.ml.labels import LabelIn, LabelStore
from bip.sources.free_data import FreeDataError, FreeDataHub

log = get_logger("bip.sources.free_data_store")

MAX_PAYLOAD_CHARS = 12_000


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _compact_json(obj: Any, limit: int = MAX_PAYLOAD_CHARS) -> str:
    raw = json.dumps(obj, default=str, sort_keys=True)
    if len(raw) <= limit:
        return raw
    return json.dumps({"truncated": True, "preview": raw[: limit - 64]}, sort_keys=True)


class FreeDataStore:
    """Persists free non-RPC provider snapshots and assembles ML training samples."""

    def __init__(
        self,
        repo: Repository,
        settings: Settings,
        *,
        hub: FreeDataHub | None = None,
    ) -> None:
        self._repo = repo
        self._settings = settings
        self._hub = hub or FreeDataHub()

    def save_snapshot(
        self,
        *,
        provider: str,
        kind: str,
        chain: str,
        subject: str,
        features: dict[str, Any],
        payload: Any,
        fetched_at: datetime | None = None,
    ) -> None:
        now = fetched_at or _utcnow()
        feat_str = json.dumps(features, default=str, sort_keys=True)
        pay_str = _compact_json(payload)
        digest = hashlib.sha256(pay_str.encode("utf-8")).hexdigest()
        stmt = sqlite_insert(schema.external_intel_snapshots).values(
            provider=provider,
            kind=kind,
            chain=chain.lower(),
            subject=subject,
            features_json=feat_str,
            payload_json=pay_str,
            content_sha256=digest,
            fetched_at=now,
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=["provider", "kind", "chain", "subject"],
            set_={
                "features_json": feat_str,
                "payload_json": pay_str,
                "content_sha256": digest,
                "fetched_at": now,
            },
        )
        with self._repo.engine.begin() as sess:
            sess.execute(stmt)

    def save_training_sample(
        self,
        *,
        entity_key: str,
        chain: str,
        address: str,
        entity_kind: str,
        as_of: datetime,
        label_name: str,
        label_value: int | None,
        label_source: str,
        features: dict[str, Any],
        data_sources: list[str],
        label_class: str | None = None,
    ) -> None:
        now = _utcnow()
        feat_str = json.dumps(features, default=str, sort_keys=True)
        src_str = json.dumps(sorted(set(data_sources)))
        stmt = sqlite_insert(schema.ml_training_samples).values(
            entity_key=entity_key,
            chain=chain.lower(),
            address=address,
            entity_kind=entity_kind,
            as_of=as_of,
            label_name=label_name,
            label_value=label_value,
            label_class=label_class,
            label_source=label_source,
            features_json=feat_str,
            data_sources_json=src_str,
            created_at=now,
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=["entity_key", "label_name", "as_of"],
            set_={
                "label_value": label_value,
                "label_class": label_class,
                "label_source": label_source,
                "features_json": feat_str,
                "data_sources_json": src_str,
                "created_at": now,
            },
        )
        with self._repo.engine.begin() as sess:
            sess.execute(stmt)

    def save_evaluation(
        self,
        *,
        model_name: str,
        model_version: str,
        chain: str,
        eval_kind: str,
        train_entities: int,
        test_entities: int,
        metrics: dict[str, Any],
        top_unseen: list[dict[str, Any]],
        notes: str | None = None,
    ) -> int:
        now = _utcnow()
        with self._repo.engine.begin() as sess:
            res = sess.execute(
                schema.ml_model_evaluations.insert().values(
                    model_name=model_name,
                    model_version=model_version,
                    chain=chain.lower(),
                    eval_kind=eval_kind,
                    train_entities=int(train_entities),
                    test_entities=int(test_entities),
                    metrics_json=json.dumps(metrics, default=str, sort_keys=True),
                    top_unseen_json=json.dumps(top_unseen, default=str, sort_keys=True),
                    notes=notes,
                    evaluated_at=now,
                )
            )
            return int(res.inserted_primary_key[0])

    def prune_old_snapshots(self, *, max_rows: int = 50_000, max_age_days: int = 90) -> dict[str, int]:
        """Enforce bounded retention on external_intel_snapshots and ml_training_samples."""
        cutoff = _utcnow() - timedelta(days=max_age_days)
        removed_snaps = 0
        removed_samples = 0
        with self._repo.engine.begin() as sess:
            r1 = sess.execute(
                delete(schema.external_intel_snapshots).where(
                    schema.external_intel_snapshots.c.fetched_at < cutoff
                )
            )
            removed_snaps += int(r1.rowcount or 0)
            total = sess.execute(select(func.count()).select_from(schema.external_intel_snapshots)).scalar_one()
            if total > max_rows:
                overflow = total - max_rows
                old_ids = [
                    r[0]
                    for r in sess.execute(
                        select(schema.external_intel_snapshots.c.id)
                        .order_by(schema.external_intel_snapshots.c.fetched_at.asc())
                        .limit(overflow)
                    )
                ]
                if old_ids:
                    r2 = sess.execute(
                        delete(schema.external_intel_snapshots).where(
                            schema.external_intel_snapshots.c.id.in_(old_ids)
                        )
                    )
                    removed_snaps += int(r2.rowcount or 0)
            r3 = sess.execute(
                delete(schema.ml_training_samples).where(
                    schema.ml_training_samples.c.created_at < cutoff
                )
            )
            removed_samples += int(r3.rowcount or 0)
        return {"snapshots_pruned": removed_snaps, "samples_pruned": removed_samples}

    def ingest_market_and_token_snapshots(self, *, max_tokens: int = 20) -> dict[str, Any]:
        """Fetch and persist zero-key macro, ecosystem TVL, pool flow, and token security snapshots."""
        now = _utcnow()
        counts: dict[str, Any] = {"snapshots": 0, "token_samples": 0, "errors": []}

        # 1. DefiLlama chains, protocols, stablecoins
        try:
            chains = self._hub.get_defillama_chains(limit=30)
            total_tvl = sum(float(c.get("tvl") or 0.0) for c in chains)
            self.save_snapshot(
                provider="defillama",
                kind="chain_tvl_rankings",
                chain="global",
                subject="top_chains",
                features={"chain_count": len(chains), "top30_tvl_usd": round(total_tvl, 2)},
                payload=chains,
                fetched_at=now,
            )
            counts["snapshots"] += 1
        except FreeDataError as exc:
            counts["errors"].append(f"defillama_chains: {exc}")

        try:
            protocols = self._hub.get_defillama_protocols(limit=40)
            self.save_snapshot(
                provider="defillama",
                kind="protocol_tvl",
                chain="global",
                subject="top_protocols",
                features={
                    "protocol_count": len(protocols),
                    "total_tvl_usd": round(sum(float(p.get("tvl") or 0.0) for p in protocols), 2),
                },
                payload=protocols,
                fetched_at=now,
            )
            counts["snapshots"] += 1
        except FreeDataError as exc:
            counts["errors"].append(f"defillama_protocols: {exc}")

        try:
            stables = self._hub.get_defillama_stablecoins(limit=20)
            self.save_snapshot(
                provider="defillama",
                kind="stablecoins",
                chain="global",
                subject="top_stablecoins",
                features={"stablecoin_count": len(stables)},
                payload=stables,
                fetched_at=now,
            )
            counts["snapshots"] += 1
        except FreeDataError as exc:
            counts["errors"].append(f"defillama_stablecoins: {exc}")

        # 2. Alternative.me Fear & Greed
        try:
            fng = self._hub.get_fear_greed(limit=7)
            latest_val = float(fng[0].get("value") or 50.0) if fng else 50.0
            self.save_snapshot(
                provider="alternative_me",
                kind="fear_greed",
                chain="global",
                subject="fng_7d",
                features={"fear_greed_index": latest_val},
                payload=fng,
                fetched_at=now,
            )
            counts["snapshots"] += 1
        except FreeDataError as exc:
            counts["errors"].append(f"fear_greed: {exc}")

        # 3. CoinGecko free public market rankings
        try:
            markets = self._hub.get_coingecko_markets(limit=25)
            self.save_snapshot(
                provider="coingecko",
                kind="market_snapshot",
                chain="global",
                subject="top_markets",
                features={
                    "asset_count": len(markets),
                    "avg_change_24h": round(
                        sum(float(m.get("price_change_percentage_24h") or 0.0) for m in markets)
                        / max(1, len(markets)),
                        4,
                    ),
                },
                payload=markets,
                fetched_at=now,
            )
            counts["snapshots"] += 1
        except FreeDataError as exc:
            counts["errors"].append(f"coingecko_markets: {exc}")

        # 4. GeckoTerminal trending pools (Ethereum + Solana + Base + Arbitrum)
        eth_tokens_to_check: list[str] = []
        sol_tokens_to_check: list[str] = []
        for net, chain_name in (("eth", "ethereum"), ("solana", "solana"), ("base", "base"), ("arbitrum", "arbitrum")):
            try:
                pools = self._hub.get_geckoterminal_trending(net)[:20]
                self.save_snapshot(
                    provider="geckoterminal",
                    kind="trending_pools",
                    chain=chain_name,
                    subject=f"trending_{net}",
                    features={"pool_count": len(pools)},
                    payload=pools,
                    fetched_at=now,
                )
                counts["snapshots"] += 1
                for pool in pools:
                    pool_addr = str(pool.get("pool_address") or pool.get("address") or "").strip()
                    if not pool_addr:
                        continue
                    liq = float(pool.get("reserve_in_usd") or pool.get("reserve_usd") or pool.get("liquidity_usd") or 0.0)
                    vol24 = float(pool.get("volume_24h_usd") or 0.0)
                    chg24 = float(pool.get("price_change_24h") or pool.get("price_change_24h_pct") or 0.0)
                    buys24 = float(pool.get("buys_24h") or 0.0)
                    sells24 = float(pool.get("sells_24h") or 0.0)
                    total_trades = buys24 + sells24
                    buy_ratio = (buys24 / total_trades) if total_trades > 0 else 0.5
                    turnover = (vol24 / liq) if liq > 0 else 0.0
                    pool_feats = {
                        "liquidity_usd": liq,
                        "volume_24h_usd": vol24,
                        "volume_to_liquidity": round(turnover, 6),
                        "buys_24h": buys24,
                        "sells_24h": sells24,
                        "total_trades_24h": total_trades,
                        "buy_pressure_ratio": round(buy_ratio, 6),
                        "price_change_24h_pct": chg24,
                    }
                    subj = pool_addr.lower() if chain_name != "solana" else pool_addr
                    self.save_snapshot(
                        provider="geckoterminal",
                        kind="pool_flow",
                        chain=chain_name,
                        subject=subj,
                        features=pool_feats,
                        payload=pool,
                        fetched_at=now,
                    )
                    counts["snapshots"] += 1

                    # Positive momentum event label: price_change_24h_pct >= 10% (evaluated against flow features)
                    momentum_label = 1 if chg24 >= 5.0 else 0
                    self.save_training_sample(
                        entity_key=f"{chain_name}:{subj}",
                        chain=chain_name,
                        address=subj,
                        entity_kind="pool",
                        as_of=now,
                        label_name="money_flow_breakout",
                        label_value=momentum_label,
                        label_source="non_rpc:geckoterminal",
                        features=pool_feats,
                        data_sources=["geckoterminal"],
                    )
                    counts["token_samples"] += 1

                    base_tok = str(pool.get("base_token_address") or "").strip()
                    if base_tok:
                        if chain_name == "ethereum" and base_tok.lower() not in eth_tokens_to_check and len(eth_tokens_to_check) < max_tokens:
                            eth_tokens_to_check.append(base_tok.lower())
                        elif chain_name == "solana" and base_tok not in sol_tokens_to_check and len(sol_tokens_to_check) < max_tokens:
                            sol_tokens_to_check.append(base_tok)
            except FreeDataError as exc:
                counts["errors"].append(f"geckoterminal_{net}: {exc}")

        # 5. DexScreener boosted tokens
        try:
            boosted = self._hub.get_dexscreener_boosted_tokens(limit=20)
            self.save_snapshot(
                provider="dexscreener",
                kind="boosted_tokens",
                chain="global",
                subject="top_boosted",
                features={"boosted_count": len(boosted)},
                payload=boosted,
                fetched_at=now,
            )
            counts["snapshots"] += 1
            for b in boosted:
                cid = str(b.get("chain_id") or b.get("chainId") or "").lower()
                taddr = str(b.get("token_address") or b.get("tokenAddress") or "").strip()
                if not taddr:
                    continue
                if cid == "ethereum" and taddr.lower() not in eth_tokens_to_check and len(eth_tokens_to_check) < max_tokens:
                    eth_tokens_to_check.append(taddr.lower())
                elif cid == "solana" and taddr not in sol_tokens_to_check and len(sol_tokens_to_check) < max_tokens:
                    sol_tokens_to_check.append(taddr)
        except FreeDataError as exc:
            counts["errors"].append(f"dexscreener_boosted: {exc}")

        # 6. GoPlusLabs token security (Ethereum)
        for taddr in eth_tokens_to_check[: max_tokens]:
            try:
                sec = self._hub.get_goplus_token_security(taddr, chain="ethereum")
                if not sec.get("found"):
                    continue
                risk_hits = sum(
                    1
                    for k in (
                        "is_honeypot",
                        "is_mintable",
                        "can_take_back_ownership",
                        "owner_change_balance",
                        "hidden_owner",
                        "cannot_sell_all",
                    )
                    if sec.get(k)
                )
                feats = {
                    "is_open_source": 1.0 if sec.get("is_open_source") else 0.0,
                    "is_proxy": 1.0 if sec.get("is_proxy") else 0.0,
                    "buy_tax": float(sec.get("buy_tax") or 0.0),
                    "sell_tax": float(sec.get("sell_tax") or 0.0),
                    "holder_count": float(sec.get("holder_count") or 0.0),
                    "lp_holder_count": float(sec.get("lp_holder_count") or 0.0),
                    "security_risk_hits": float(risk_hits),
                }
                self.save_snapshot(
                    provider="goplus",
                    kind="token_security",
                    chain="ethereum",
                    subject=taddr,
                    features=feats,
                    payload=sec,
                    fetched_at=now,
                )
                counts["snapshots"] += 1
                high_risk = 1 if (sec.get("is_honeypot") or risk_hits >= 2 or feats["sell_tax"] >= 0.1) else 0
                self.save_training_sample(
                    entity_key=f"ethereum:{taddr}",
                    chain="ethereum",
                    address=taddr,
                    entity_kind="token",
                    as_of=now,
                    label_name="token_security_risk",
                    label_value=high_risk,
                    label_source="non_rpc:goplus",
                    features=feats,
                    data_sources=["goplus"],
                )
                counts["token_samples"] += 1
            except FreeDataError:
                pass

        # 7. RugCheck.xyz token risk (Solana)
        for mint in sol_tokens_to_check[: max_tokens]:
            try:
                rc = self._hub.get_rugcheck_solana_token(mint)
                if not rc:
                    continue
                feats = {
                    "rugcheck_score": float(rc.get("score") or 0.0),
                    "rugcheck_score_normalised": float(rc.get("score_normalised") or 0.0),
                    "lp_locked_pct": float(rc.get("lp_locked_pct") or 0.0),
                    "risk_count": float(rc.get("risk_count") or 0.0),
                }
                self.save_snapshot(
                    provider="rugcheck",
                    kind="token_security",
                    chain="solana",
                    subject=mint,
                    features=feats,
                    payload=rc,
                    fetched_at=now,
                )
                counts["snapshots"] += 1
                high_risk = 1 if (feats["rugcheck_score_normalised"] >= 40.0 or feats["risk_count"] >= 3) else 0
                self.save_training_sample(
                    entity_key=f"solana:{mint}",
                    chain="solana",
                    address=mint,
                    entity_kind="token",
                    as_of=now,
                    label_name="token_security_risk",
                    label_value=high_risk,
                    label_source="non_rpc:rugcheck",
                    features=feats,
                    data_sources=["rugcheck"],
                )
                counts["token_samples"] += 1
            except FreeDataError:
                pass

        return counts

    def _select_candidate_wallets(self, chain: str, limit: int) -> list[str]:
        """Select active wallets from bip.sqlite3 that do not yet have a non-RPC address profile."""
        with self._repo.engine.begin() as sess:
            rows = sess.execute(
                text(
                    """
                    SELECT w.address
                    FROM wallets w
                    LEFT JOIN external_intel_snapshots s
                      ON s.chain = w.chain
                     AND LOWER(s.subject) = LOWER(w.address)
                     AND s.kind = 'address_profile'
                    LEFT JOIN (
                      SELECT addr, COUNT(*) AS tx_n FROM (
                        SELECT from_address AS addr FROM transactions WHERE chain = :chain AND from_address IS NOT NULL
                        UNION ALL
                        SELECT to_address AS addr FROM transactions WHERE chain = :chain AND to_address IS NOT NULL
                      ) GROUP BY addr
                    ) t ON LOWER(t.addr) = LOWER(w.address)
                    WHERE w.chain = :chain
                      AND s.id IS NULL
                    ORDER BY EXISTS (
                      SELECT 1 FROM watchlist_entries we
                      WHERE we.chain = w.chain AND LOWER(we.address) = LOWER(w.address)
                    ) DESC, COALESCE(t.tx_n, 0) DESC, w.last_observed_at DESC
                    LIMIT :lim
                    """
                ),
                {"chain": chain, "lim": limit},
            ).fetchall()
        return [str(r[0]) for r in rows]

    def enrich_wallets(
        self,
        *,
        chain: str = "ethereum",
        limit: int = 30,
        try_blockscout: bool = False,
        write_wallet_labels: bool = True,
    ) -> dict[str, Any]:
        """Enrich stored wallets via free non-RPC providers and persist snapshots, labels, and ML samples."""
        addrs = self._select_candidate_wallets(chain, limit)
        now = _utcnow()
        label_store = LabelStore(self._repo) if write_wallet_labels else None
        enriched = 0
        labels_written = 0
        contracts_found = 0
        eoas_found = 0
        risky_found = 0
        errors = 0

        for idx_a, addr in enumerate(addrs):
            if idx_a > 0:
                time.sleep(0.22)
            try:
                res = self._hub.enrich_evm_address(addr, chain=chain, try_blockscout=try_blockscout)
            except Exception:
                errors += 1
                continue
            sources = res.get("sources_used") or []
            if not sources:
                errors += 1
                continue
            feats = res["features"]
            subj = addr.lower() if chain != "solana" else addr
            self.save_snapshot(
                provider="+".join(sources),
                kind="address_profile",
                chain=chain,
                subject=subj,
                features=feats,
                payload=res["raw"],
                fetched_at=now,
            )
            enriched += 1

            is_contract = feats.get("is_contract")
            if is_contract is not None:
                c_val = int(is_contract == 1.0)
                if c_val == 1:
                    contracts_found += 1
                else:
                    eoas_found += 1
                self.save_training_sample(
                    entity_key=f"{chain}:{subj}",
                    chain=chain,
                    address=subj,
                    entity_kind="wallet",
                    as_of=now,
                    label_name="smart_contract",
                    label_value=c_val,
                    label_source=f"non_rpc:{sources[0]}",
                    features=feats,
                    data_sources=sources,
                )
                if label_store is not None:
                    for lab_name, bval in (
                        ("smart_contract", bool(c_val)),
                        ("externally_owned_account", not bool(c_val)),
                    ):
                        try:
                            label_store.add([
                                LabelIn(
                                    chain=chain,
                                    address=subj,
                                    label=lab_name,
                                    value=bval,
                                    status="verified",
                                    source=f"non_rpc:{sources[0]}",
                                    observed_at=now,
                                    note=f"Enriched via zero-key non-RPC sources: {', '.join(sources)}",
                                )
                            ])
                            labels_written += 1
                        except Exception:
                            pass

            if float(feats.get("goplus_risk_flag_count") or 0.0) > 0:
                risky_found += 1

        return {
            "chain": chain,
            "candidates": len(addrs),
            "enriched": enriched,
            "contracts_found": contracts_found,
            "eoas_found": eoas_found,
            "risky_found": risky_found,
            "labels_written": labels_written,
            "errors": errors,
        }

    def get_wallet_external_features(self, chain: str = "ethereum") -> dict[str, dict[str, float]]:
        """Load persisted non-RPC numerical features keyed by lowercase wallet address."""
        out: dict[str, dict[str, float]] = {}
        with self._repo.engine.begin() as sess:
            rows = sess.execute(
                select(
                    schema.external_intel_snapshots.c.subject,
                    schema.external_intel_snapshots.c.features_json,
                ).where(
                    schema.external_intel_snapshots.c.chain == chain.lower(),
                    schema.external_intel_snapshots.c.kind.in_(["address_profile", "bigquery_wallet_stats"]),
                )
            ).fetchall()
        for subj, fjson in rows:
            try:
                parsed = json.loads(fjson)
            except json.JSONDecodeError:
                continue
            if not isinstance(parsed, dict):
                continue
            key = str(subj).lower() if chain.lower() != "solana" else str(subj)
            bucket = out.setdefault(key, {})
            for k, v in parsed.items():
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    bucket[k] = float(v)
        return out

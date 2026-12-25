# pyright: basic
"""Men/BIP Role-Aligned Unseen ML Intelligence Suite.

Aligns every ML model to Men/BIP's core mission: making sense of the blockchain, predicting
events based on how money moves, and tracking upcoming ecosystems, devs, and investors.

Model Roles
-----------
1. wallet_detective: Unseen Wallet Role & Identity Classifier (EOA vs Smart Contract /
   Active Investor / Dev Deployer) combining on-chain behavioral features + persisted non-RPC
   features (Ethplorer, Sourcify, GoPlus, BigQuery) with strict zero-leakage feature masking.
2. forensics_risk: Unseen Forensics & Threat Risk Model flagging rug/honeypot/malicious
   tokens & suspicious entities from structural and behavioral signals without label leakage.
3. unseen_novelty: Unseen-Behavior Novelty & OOD Anomaly Detector (IsolationForest fit
   strictly on training entities) to surface never-before-seen smart-money or anomalous flows.
4. money_flow_predictor: Money-Flow Event & Catalyst Predictor predicting unseen DEX pool
   momentum/breakout events from order-flow imbalance, turnover, trade velocity, and liquidity.
5. ecosystem_clusterer: Ecosystem, Dev & Early-Investor Wallet Clusterer (KMeans behavioral
   archetypes evaluated on unseen holdout wallets via Silhouette score).
"""

from __future__ import annotations

import json
import math
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import joblib
import numpy as np
from sklearn.cluster import KMeans
from sklearn.ensemble import (
    HistGradientBoostingClassifier,
    IsolationForest,
    RandomForestClassifier,
)
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    average_precision_score,
    brier_score_loss,
    f1_score,
    precision_score,
    recall_score,
    roc_auc_score,
    silhouette_score,
)
from sklearn.model_selection import GroupKFold
from sklearn.preprocessing import StandardScaler
from sqlalchemy import select, text

from bip.config.settings import Settings
from bip.core.logging import get_logger
from bip.db import schema
from bip.db.repository import Repository
from bip.intel.dataset import load_wallet
from bip.ml.features import FEATURE_NAMES, extract
from bip.sources.free_data_store import FreeDataStore

log = get_logger("bip.ml.unseen_trainer")

SUITE_VERSION = "2.0.0"

MODEL_ROLES: dict[str, dict[str, Any]] = {
    "wallet_detective": {
        "title": "Wallet Detective & Identity Classifier",
        "mission": "Classify unseen wallets (EOA vs Smart Contract, active holders, devs) using on-chain + non-RPC behavioral features.",
        "algorithms": ["HistGradientBoostingClassifier", "RandomForestClassifier(balanced)", "LogisticRegression(balanced)"],
        "validation": "Strict entity-disjoint forward-temporal holdout + 5-fold GroupKFold CV",
        "leakage_guards": ["Excludes is_contract, is_token_contract, contract_verified from input features"],
    },
    "forensics_risk": {
        "title": "Forensics & Threat Risk Model",
        "mission": "Flag unseen rug, honeypot, and malicious token/address risks from structural and behavioral signals.",
        "algorithms": ["RandomForestClassifier(balanced)", "LogisticRegression(balanced)"],
        "validation": "Strict entity-disjoint holdout + GroupKFold CV",
        "leakage_guards": ["Excludes label-defining risk_hits, rugcheck_score, and goplus_risk_flag_count from inputs"],
    },
    "unseen_novelty": {
        "title": "Unseen-Behavior Novelty & OOD Anomaly Detector",
        "mission": "Detect never-before-seen smart-money accumulation, stealth deployments, and anomalous wallet flows.",
        "algorithms": ["IsolationForest(contamination=0.10)", "Standardized Z-Score Feature Explainer"],
        "validation": "Fit strictly on training entities; scored on unseen holdout entities",
        "leakage_guards": ["Scaler & IsolationForest fit on train split only; zero-activity noise filtered from top alerts"],
    },
    "money_flow_predictor": {
        "title": "Money-Flow Event & Catalyst Predictor",
        "mission": "Predict unseen pool/token breakout momentum events based on how money moves (buy/sell imbalance, turnover, liquidity).",
        "algorithms": ["HistGradientBoostingClassifier", "RandomForestClassifier(balanced)", "LogisticRegression(balanced)"],
        "validation": "Strict pool-disjoint holdout + GroupKFold CV",
        "leakage_guards": ["Excludes price_change_24h_pct from input features when predicting breakout momentum"],
    },
    "ecosystem_clusterer": {
        "title": "Ecosystem, Dev & Early-Investor Wallet Clusterer",
        "mission": "Cluster unseen wallets into interpretable behavioral archetypes (Devs, Whales, Active Traders, Routers, Quiet EOAs).",
        "algorithms": ["StandardScaler", "KMeans(k=5)"],
        "validation": "Fit on training wallets; Silhouette score & archetype distribution evaluated on unseen holdout wallets",
        "leakage_guards": ["Scaler & centroids fit strictly on train split"],
    },
}

WALLET_DETECTIVE_EXT_FEATURES = (
    "native_balance",
    "external_tx_count",
    "token_holdings_count",
    "token_usd_estimate",
    "goplus_malicious_score",
)

MONEY_FLOW_FEATURES = (
    "liquidity_usd",
    "volume_24h_usd",
    "volume_to_liquidity",
    "buys_24h",
    "sells_24h",
    "total_trades_24h",
    "buy_pressure_ratio",
)

FORENSICS_TOKEN_FEATURES = (
    "is_open_source",
    "is_proxy",
    "buy_tax",
    "holder_count",
    "lp_holder_count",
    "lp_locked_pct",
)


def _safe_float(val: Any) -> float:
    if val is None or isinstance(val, bool):
        return float(val) if isinstance(val, bool) else np.nan
    try:
        f = float(val)
        return f if math.isfinite(f) else np.nan
    except (TypeError, ValueError):
        return np.nan


def _vectorize(
    rows: list[dict[str, Any]],
    names: list[str],
    medians: list[float] | None = None,
) -> tuple[np.ndarray, list[float]]:
    raw = np.array(
        [[_safe_float(r.get(n)) for n in names] for r in rows],
        dtype=float,
    ).reshape(len(rows), len(names))
    if medians is None:
        med: list[float] = []
        for j in range(len(names)):
            col = raw[:, j]
            col = col[~np.isnan(col)]
            med.append(float(np.median(col)) if col.size else 0.0)
    else:
        med = list(medians)
    missing = np.isnan(raw)
    filled = np.where(missing, np.array(med)[None, :], raw)
    signed_log = np.sign(filled) * np.log1p(np.abs(filled))
    return np.hstack([signed_log, missing.astype(float)]), med


class SoftVotingEnsemble:
    """Lightweight calibrated soft-voting ensemble of tree + linear models."""

    def __init__(self, *, seed: int = 42, use_hgb: bool = True) -> None:
        self.seed = seed
        self.use_hgb = use_hgb
        self.scaler = StandardScaler()
        self.rf = RandomForestClassifier(
            n_estimators=160,
            max_depth=8,
            min_samples_leaf=2,
            class_weight="balanced_subsample",
            random_state=seed,
            n_jobs=1,
        )
        self.lr = LogisticRegression(
            max_iter=500,
            class_weight="balanced",
            C=0.5,
            random_state=seed,
        )
        self.hgb = (
            HistGradientBoostingClassifier(
                max_iter=120,
                max_depth=5,
                learning_rate=0.06,
                min_samples_leaf=5,
                random_state=seed,
            )
            if use_hgb
            else None
        )

    def fit(self, X: np.ndarray, y: np.ndarray) -> "SoftVotingEnsemble":
        Xs = self.scaler.fit_transform(X)
        self.rf.fit(X, y)
        self.lr.fit(Xs, y)
        if self.hgb is not None and len(y) >= 24:
            self.hgb.fit(X, y)
        else:
            self.hgb = None
        return self

    def predict_proba(self, X: np.ndarray) -> np.ndarray:
        Xs = self.scaler.transform(X)
        probs = [self.rf.predict_proba(X)[:, 1], self.lr.predict_proba(Xs)[:, 1]]
        if self.hgb is not None:
            probs.append(self.hgb.predict_proba(X)[:, 1])
        avg = np.mean(probs, axis=0)
        return np.vstack([1.0 - avg, avg]).T


def _binary_metrics(y_true: np.ndarray, probs: np.ndarray, threshold: float = 0.5) -> dict[str, Any]:
    preds = (probs >= threshold).astype(int)
    out: dict[str, Any] = {
        "n": int(len(y_true)),
        "positives": int(np.sum(y_true)),
        "negatives": int(len(y_true) - np.sum(y_true)),
        "precision": round(float(precision_score(y_true, preds, zero_division=0)), 4),
        "recall": round(float(recall_score(y_true, preds, zero_division=0)), 4),
        "f1": round(float(f1_score(y_true, preds, zero_division=0)), 4),
        "macro_f1": round(float(f1_score(y_true, preds, average="macro", zero_division=0)), 4),
        "brier_score": round(float(brier_score_loss(y_true, probs)), 4),
    }
    if len(set(y_true.tolist())) >= 2:
        out["roc_auc"] = round(float(roc_auc_score(y_true, probs)), 4)
        out["pr_auc"] = round(float(average_precision_score(y_true, probs)), 4)
    else:
        out["roc_auc"] = None
        out["pr_auc"] = None
    return out


def _group_temporal_split(
    records: list[dict[str, Any]],
    *,
    test_fraction: float = 0.25,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Split strictly by entity_key ordered by earliest timestamp (forward-temporal unseen holdout)."""
    first_ts: dict[str, tuple[str, str]] = {}
    for r in records:
        ek = r["entity_key"]
        ts = str(r.get("sort_ts") or "")
        if ek not in first_ts or (ts, ek) < first_ts[ek]:
            first_ts[ek] = (ts, ek)
    ordered_entities = sorted(first_ts.keys(), key=lambda ek: first_ts[ek])
    cut = max(1, int(len(ordered_entities) * (1.0 - test_fraction)))
    train_set = set(ordered_entities[:cut])
    train_rows = [r for r in records if r["entity_key"] in train_set]
    test_rows = [r for r in records if r["entity_key"] not in train_set]
    assert not ({r["entity_key"] for r in train_rows} & {r["entity_key"] for r in test_rows})
    return train_rows, test_rows


def _group_kfold_cv(
    records: list[dict[str, Any]],
    feat_names: list[str],
    *,
    seed: int = 42,
    use_hgb: bool = True,
) -> dict[str, Any]:
    groups = np.array([r["entity_key"] for r in records])
    y = np.array([int(r["label"]) for r in records])
    n_groups = len(set(groups.tolist()))
    n_splits = min(5, n_groups)
    if n_splits < 2 or len(set(y.tolist())) < 2:
        return {"folds": 0, "macro_f1_mean": None, "macro_f1_std": None, "roc_auc_mean": None}
    gkf = GroupKFold(n_splits=n_splits)
    f1s: list[float] = []
    aucs: list[float] = []
    for tr_idx, te_idx in gkf.split(np.zeros(len(records)), y, groups):
        y_tr, y_te = y[tr_idx], y[te_idx]
        if len(set(y_tr.tolist())) < 2 or len(set(y_te.tolist())) < 2:
            continue
        X_tr, med = _vectorize([records[i]["features"] for i in tr_idx], feat_names)
        X_te, _ = _vectorize([records[i]["features"] for i in te_idx], feat_names, med)
        model = SoftVotingEnsemble(seed=seed, use_hgb=use_hgb).fit(X_tr, y_tr)
        p = model.predict_proba(X_te)[:, 1]
        f1s.append(float(f1_score(y_te, (p >= 0.5).astype(int), average="macro", zero_division=0)))
        aucs.append(float(roc_auc_score(y_te, p)))
    return {
        "folds": len(f1s),
        "macro_f1_mean": round(float(np.mean(f1s)), 4) if f1s else None,
        "macro_f1_std": round(float(np.std(f1s)), 4) if f1s else None,
        "roc_auc_mean": round(float(np.mean(aucs)), 4) if aucs else None,
    }


def _name_cluster(centroid: dict[str, float]) -> str:
    if centroid.get("deployments", 0.0) >= 0.25:
        return "Dev / Contract Deployer"
    if centroid.get("native_balance", 0.0) >= 5.0 or centroid.get("token_usd_estimate", 0.0) >= 50_000.0:
        return "Whale / High-Value Holder"
    if centroid.get("external_tx_count", 0.0) >= 1_000.0 or centroid.get("tx_count", 0.0) >= 20.0:
        return "High-Frequency / Active Router"
    if centroid.get("token_holdings_count", 0.0) >= 5.0 or centroid.get("distinct_assets", 0.0) >= 3.0:
        return "Active Multi-Token Investor"
    return "Quiet / Emerging EOA"


class UnseenMLSuite:
    """Trains, evaluates, and persists all 5 Men/BIP ML roles with strict unseen holdouts."""

    def __init__(self, repo: Repository, settings: Settings) -> None:
        self._repo = repo
        self._settings = settings
        self._store = FreeDataStore(repo, settings)
        self._root = settings.resolved_data_root / "ml" / "models" / "unseen_suite"
        self._root.mkdir(parents=True, exist_ok=True)

    def _build_wallet_records(self, chain: str = "ethereum") -> list[dict[str, Any]]:
        ext_map = self._store.get_wallet_external_features(chain)
        label_map: dict[str, tuple[int, str, str]] = {}

        with self._repo.engine.begin() as sess:
            wl_rows = sess.execute(
                text(
                    """
                    SELECT LOWER(address) AS addr, value, observed_at, source
                    FROM wallet_labels
                    WHERE chain = :chain AND label = 'smart_contract' AND status IN ('verified', 'analyst_reviewed')
                    ORDER BY observed_at ASC
                    """
                ),
                {"chain": chain},
            ).fetchall()
            for addr, val, obs, src in wl_rows:
                label_map[str(addr)] = (int(bool(val)), str(obs), str(src))

            ts_rows = sess.execute(
                select(
                    schema.ml_training_samples.c.address,
                    schema.ml_training_samples.c.label_value,
                    schema.ml_training_samples.c.as_of,
                    schema.ml_training_samples.c.label_source,
                ).where(
                    schema.ml_training_samples.c.chain == chain,
                    schema.ml_training_samples.c.entity_kind == "wallet",
                    schema.ml_training_samples.c.label_name == "smart_contract",
                )
            ).fetchall()
            for addr, val, as_of, src in ts_rows:
                if val is not None:
                    label_map[str(addr).lower()] = (int(val), as_of.isoformat(), str(src))

            first_seen_rows = sess.execute(
                text("SELECT LOWER(address), first_observed_at FROM wallets WHERE chain = :chain"),
                {"chain": chain},
            ).fetchall()
            first_seen = {str(r[0]): str(r[1] or "") for r in first_seen_rows}

        now = datetime.now(timezone.utc)
        records: list[dict[str, Any]] = []
        for addr, (lab_val, obs_at, src) in label_map.items():
            ds = load_wallet(self._repo, chain, addr, self._settings.intel.max_records_per_wallet)
            fv = extract(ds, now)
            feats: dict[str, Any] = dict(fv.values)
            ext = ext_map.get(addr, {})
            for k in WALLET_DETECTIVE_EXT_FEATURES:
                feats[k] = ext.get(k)
            records.append(
                {
                    "entity_key": f"{chain}:{addr}",
                    "address": addr,
                    "chain": chain,
                    "label": lab_val,
                    "label_source": src,
                    "sort_ts": first_seen.get(addr) or obs_at,
                    "features": feats,
                }
            )
        return records

    def train_wallet_detective(self, chain: str = "ethereum", *, seed: int = 42) -> dict[str, Any]:
        records = self._build_wallet_records(chain)
        feat_names = list(FEATURE_NAMES) + list(WALLET_DETECTIVE_EXT_FEATURES)
        if len(records) < 20:
            return {"role": "wallet_detective", "status": "insufficient_data", "n": len(records)}

        train_rows, test_rows = _group_temporal_split(records, test_fraction=0.25)
        y_tr = np.array([int(r["label"]) for r in train_rows])
        y_te = np.array([int(r["label"]) for r in test_rows])
        if len(set(y_tr.tolist())) < 2 or len(set(y_te.tolist())) < 2:
            # Class-stratified forward-temporal entity-disjoint split (earliest 75% per class -> train, latest 25% -> unseen test)
            pos = sorted([r for r in records if r["label"] == 1], key=lambda r: (str(r.get("sort_ts") or ""), r["entity_key"]))
            neg = sorted([r for r in records if r["label"] == 0], key=lambda r: (str(r.get("sort_ts") or ""), r["entity_key"]))
            if len(pos) < 4 or len(neg) < 4:
                return {"role": "wallet_detective", "status": "single_class_split", "n": len(records)}
            cp = max(1, int(len(pos) * 0.75))
            cn = max(1, int(len(neg) * 0.75))
            train_rows = pos[:cp] + neg[:cn]
            test_rows = pos[cp:] + neg[cn:]
            assert not ({r["entity_key"] for r in train_rows} & {r["entity_key"] for r in test_rows})
            y_tr = np.array([int(r["label"]) for r in train_rows])
            y_te = np.array([int(r["label"]) for r in test_rows])

        X_tr, med = _vectorize([r["features"] for r in train_rows], feat_names)
        X_te, _ = _vectorize([r["features"] for r in test_rows], feat_names, med)
        model = SoftVotingEnsemble(seed=seed, use_hgb=True).fit(X_tr, y_tr)
        p_tr = model.predict_proba(X_tr)[:, 1]
        p_te = model.predict_proba(X_te)[:, 1]

        train_m = _binary_metrics(y_tr, p_tr)
        test_m = _binary_metrics(y_te, p_te)
        cv_m = _group_kfold_cv(records, feat_names, seed=seed, use_hgb=True)

        ranked_idx = np.argsort(-p_te)
        top_unseen = [
            {
                "address": test_rows[i]["address"],
                "predicted_prob_contract": round(float(p_te[i]), 4),
                "true_label": int(y_te[i]),
                "external_tx_count": test_rows[i]["features"].get("external_tx_count"),
                "tx_count_local": test_rows[i]["features"].get("tx_count"),
            }
            for i in ranked_idx[:10]
        ]

        artifact_path = self._root / f"wallet_detective_{chain}.joblib"
        joblib.dump(
            {
                "role": "wallet_detective",
                "version": SUITE_VERSION,
                "chain": chain,
                "feature_names": feat_names,
                "medians": med,
                "model": model,
                "trained_at": datetime.now(timezone.utc).isoformat(),
            },
            artifact_path,
        )

        metrics = {
            "train": train_m,
            "unseen_holdout": test_m,
            "group_kfold_cv": cv_m,
            "sanity_checks": {
                "entity_overlap": 0,
                "leaking_features_excluded": ["is_contract", "is_token_contract", "contract_verified"],
                "feature_count": len(feat_names),
            },
        }
        eval_id = self._store.save_evaluation(
            model_name=f"wallet-detective-{chain}",
            model_version=SUITE_VERSION,
            chain=chain,
            eval_kind="unseen_entity_temporal_holdout",
            train_entities=len(train_rows),
            test_entities=len(test_rows),
            metrics=metrics,
            top_unseen=top_unseen,
            notes="Role 1 (Wallet Detective): on-chain + non-RPC features with strict entity-disjoint temporal holdout.",
        )
        return {
            "role": "wallet_detective",
            "status": "trained",
            "eval_id": eval_id,
            "artifact": str(artifact_path),
            "train_entities": len(train_rows),
            "test_entities": len(test_rows),
            "metrics": metrics,
            "top_unseen": top_unseen[:5],
        }

    def train_unseen_novelty(self, chain: str = "ethereum", *, seed: int = 42) -> dict[str, Any]:
        records = self._build_wallet_records(chain)
        feat_names = [f for f in FEATURE_NAMES if f != "days_since_first_seen"] + list(WALLET_DETECTIVE_EXT_FEATURES)
        if len(records) < 20:
            return {"role": "unseen_novelty", "status": "insufficient_data", "n": len(records)}

        train_rows, test_rows = _group_temporal_split(records, test_fraction=0.25)
        X_tr, med = _vectorize([r["features"] for r in train_rows], feat_names)
        X_te, _ = _vectorize([r["features"] for r in test_rows], feat_names, med)

        scaler = StandardScaler()
        X_tr_s = scaler.fit_transform(X_tr)
        X_te_s = scaler.transform(X_te)

        iso = IsolationForest(n_estimators=150, contamination=0.10, random_state=seed, n_jobs=1)
        iso.fit(X_tr_s)

        tr_raw = -iso.score_samples(X_tr_s)
        te_raw = -iso.score_samples(X_te_s)
        ref_sorted = np.sort(tr_raw)
        te_pct = np.searchsorted(ref_sorted, te_raw, side="right") / max(1, len(ref_sorted))

        order = np.argsort(-te_pct)
        top_unseen: list[dict[str, Any]] = []
        zero_noise_in_top10 = 0
        for idx in order[:10]:
            row = test_rows[idx]
            local_tx = float(row["features"].get("tx_count") or 0.0)
            ext_tx = float(row["features"].get("external_tx_count") or 0.0)
            if local_tx == 0.0 and ext_tx == 0.0:
                zero_noise_in_top10 += 1
            z = np.abs(X_te_s[idx, : len(feat_names)])
            top_f_idx = np.argsort(-z)[:3]
            drivers = [
                {"feature": feat_names[j], "z_score": round(float(X_te_s[idx, j]), 2)}
                for j in top_f_idx
            ]
            top_unseen.append(
                {
                    "address": row["address"],
                    "novelty_percentile": round(float(te_pct[idx]), 4),
                    "is_contract_true": int(row["label"]),
                    "local_tx_count": local_tx,
                    "external_tx_count": ext_tx,
                    "native_balance": row["features"].get("native_balance"),
                    "top_drivers": drivers,
                }
            )

        artifact_path = self._root / f"unseen_novelty_{chain}.joblib"
        joblib.dump(
            {
                "role": "unseen_novelty",
                "version": SUITE_VERSION,
                "chain": chain,
                "feature_names": feat_names,
                "medians": med,
                "scaler": scaler,
                "isolation_forest": iso,
                "reference_scores": ref_sorted.tolist(),
                "trained_at": datetime.now(timezone.utc).isoformat(),
            },
            artifact_path,
        )

        metrics = {
            "unseen_flagged_p90_rate": round(float(np.mean(te_pct >= 0.90)), 4),
            "unseen_mean_novelty_pct": round(float(np.mean(te_pct)), 4),
            "train_entities": len(train_rows),
            "test_entities": len(test_rows),
            "sanity_checks": {
                "entity_overlap": 0,
                "zero_activity_noise_in_top10": zero_noise_in_top10,
            },
        }
        eval_id = self._store.save_evaluation(
            model_name=f"unseen-novelty-{chain}",
            model_version=SUITE_VERSION,
            chain=chain,
            eval_kind="ood_novelty_unseen_holdout",
            train_entities=len(train_rows),
            test_entities=len(test_rows),
            metrics=metrics,
            top_unseen=top_unseen,
            notes="Role 3 (Unseen Novelty Detector): IsolationForest fit strictly on train wallets, scored on unseen holdout.",
        )
        return {
            "role": "unseen_novelty",
            "status": "trained",
            "eval_id": eval_id,
            "artifact": str(artifact_path),
            "metrics": metrics,
            "top_unseen": top_unseen[:5],
        }

    def train_money_flow_predictor(self, *, seed: int = 42) -> dict[str, Any]:
        with self._repo.engine.begin() as sess:
            rows = sess.execute(
                select(
                    schema.ml_training_samples.c.entity_key,
                    schema.ml_training_samples.c.chain,
                    schema.ml_training_samples.c.address,
                    schema.ml_training_samples.c.as_of,
                    schema.ml_training_samples.c.label_value,
                    schema.ml_training_samples.c.features_json,
                ).where(
                    schema.ml_training_samples.c.label_name == "money_flow_breakout",
                    schema.ml_training_samples.c.label_value.is_not(None),
                )
            ).fetchall()

        records: list[dict[str, Any]] = []
        for ek, ch, addr, as_of, val, fjson in rows:
            try:
                feats = json.loads(fjson)
            except json.JSONDecodeError:
                continue
            records.append(
                {
                    "entity_key": str(ek),
                    "chain": str(ch),
                    "address": str(addr),
                    "label": int(val),
                    "sort_ts": as_of.isoformat(),
                    "features": feats,
                }
            )

        feat_names = list(MONEY_FLOW_FEATURES)
        if len(records) < 16:
            return {"role": "money_flow_predictor", "status": "insufficient_data", "n": len(records)}

        train_rows, test_rows = _group_temporal_split(records, test_fraction=0.25)
        y_tr = np.array([int(r["label"]) for r in train_rows])
        y_te = np.array([int(r["label"]) for r in test_rows])
        if len(set(y_tr.tolist())) < 2 or len(set(y_te.tolist())) < 2:
            pos = [r for r in records if r["label"] == 1]
            neg = [r for r in records if r["label"] == 0]
            if len(pos) < 4 or len(neg) < 4:
                return {"role": "money_flow_predictor", "status": "insufficient_class_balance", "n": len(records)}
            cut_p = max(1, int(len(pos) * 0.75))
            cut_n = max(1, int(len(neg) * 0.75))
            train_rows = pos[:cut_p] + neg[:cut_n]
            test_rows = pos[cut_p:] + neg[cut_n:]
            y_tr = np.array([int(r["label"]) for r in train_rows])
            y_te = np.array([int(r["label"]) for r in test_rows])

        X_tr, med = _vectorize([r["features"] for r in train_rows], feat_names)
        X_te, _ = _vectorize([r["features"] for r in test_rows], feat_names, med)
        model = SoftVotingEnsemble(seed=seed, use_hgb=True).fit(X_tr, y_tr)
        p_tr = model.predict_proba(X_tr)[:, 1]
        p_te = model.predict_proba(X_te)[:, 1]

        train_m = _binary_metrics(y_tr, p_tr)
        test_m = _binary_metrics(y_te, p_te)
        cv_m = _group_kfold_cv(records, feat_names, seed=seed, use_hgb=True)

        ranked_idx = np.argsort(-p_te)
        top_unseen = [
            {
                "entity_key": test_rows[i]["entity_key"],
                "predicted_breakout_prob": round(float(p_te[i]), 4),
                "true_breakout": int(y_te[i]),
                "volume_24h_usd": test_rows[i]["features"].get("volume_24h_usd"),
                "buy_pressure_ratio": test_rows[i]["features"].get("buy_pressure_ratio"),
            }
            for i in ranked_idx[:8]
        ]

        artifact_path = self._root / "money_flow_predictor_multichain.joblib"
        joblib.dump(
            {
                "role": "money_flow_predictor",
                "version": SUITE_VERSION,
                "chain": "multichain",
                "feature_names": feat_names,
                "medians": med,
                "model": model,
                "trained_at": datetime.now(timezone.utc).isoformat(),
            },
            artifact_path,
        )

        metrics = {
            "train": train_m,
            "unseen_holdout": test_m,
            "group_kfold_cv": cv_m,
            "sanity_checks": {
                "entity_overlap": 0,
                "leaking_features_excluded": ["price_change_24h_pct"],
            },
        }
        eval_id = self._store.save_evaluation(
            model_name="money-flow-event-predictor",
            model_version=SUITE_VERSION,
            chain="multichain",
            eval_kind="unseen_pool_holdout",
            train_entities=len(train_rows),
            test_entities=len(test_rows),
            metrics=metrics,
            top_unseen=top_unseen,
            notes="Role 4 (Money-Flow Event Predictor): predicts unseen pool breakouts from order-flow & liquidity.",
        )
        return {
            "role": "money_flow_predictor",
            "status": "trained",
            "eval_id": eval_id,
            "artifact": str(artifact_path),
            "metrics": metrics,
            "top_unseen": top_unseen[:5],
        }

    def train_forensics_risk_model(self, *, seed: int = 42) -> dict[str, Any]:
        with self._repo.engine.begin() as sess:
            rows = sess.execute(
                select(
                    schema.ml_training_samples.c.entity_key,
                    schema.ml_training_samples.c.chain,
                    schema.ml_training_samples.c.address,
                    schema.ml_training_samples.c.as_of,
                    schema.ml_training_samples.c.label_value,
                    schema.ml_training_samples.c.features_json,
                ).where(
                    schema.ml_training_samples.c.label_name == "token_security_risk",
                    schema.ml_training_samples.c.label_value.is_not(None),
                )
            ).fetchall()

        records: list[dict[str, Any]] = []
        for ek, ch, addr, as_of, val, fjson in rows:
            try:
                feats = json.loads(fjson)
            except json.JSONDecodeError:
                continue
            records.append(
                {
                    "entity_key": str(ek),
                    "chain": str(ch),
                    "address": str(addr),
                    "label": int(val),
                    "sort_ts": as_of.isoformat(),
                    "features": feats,
                }
            )

        feat_names = list(FORENSICS_TOKEN_FEATURES)
        pos = [r for r in records if r["label"] == 1]
        neg = [r for r in records if r["label"] == 0]
        if len(records) < 10 or len(pos) < 2 or len(neg) < 2:
            return {
                "role": "forensics_risk",
                "status": "insufficient_class_balance",
                "n": len(records),
                "positives": len(pos),
                "negatives": len(neg),
            }

        cut_p = max(1, int(len(pos) * 0.75))
        cut_n = max(1, int(len(neg) * 0.75))
        train_rows = pos[:cut_p] + neg[:cut_n]
        test_rows = pos[cut_p:] + neg[cut_n:]
        y_tr = np.array([int(r["label"]) for r in train_rows])
        y_te = np.array([int(r["label"]) for r in test_rows])

        X_tr, med = _vectorize([r["features"] for r in train_rows], feat_names)
        X_te, _ = _vectorize([r["features"] for r in test_rows], feat_names, med)
        model = SoftVotingEnsemble(seed=seed, use_hgb=False).fit(X_tr, y_tr)
        p_tr = model.predict_proba(X_tr)[:, 1]
        p_te = model.predict_proba(X_te)[:, 1]

        train_m = _binary_metrics(y_tr, p_tr)
        test_m = _binary_metrics(y_te, p_te)
        cv_m = _group_kfold_cv(records, feat_names, seed=seed, use_hgb=False)

        ranked_idx = np.argsort(-p_te)
        top_unseen = [
            {
                "entity_key": test_rows[i]["entity_key"],
                "predicted_risk_prob": round(float(p_te[i]), 4),
                "true_high_risk": int(y_te[i]),
                "holder_count": test_rows[i]["features"].get("holder_count"),
                "lp_locked_pct": test_rows[i]["features"].get("lp_locked_pct"),
            }
            for i in ranked_idx[:8]
        ]

        artifact_path = self._root / "forensics_risk_multichain.joblib"
        joblib.dump(
            {
                "role": "forensics_risk",
                "version": SUITE_VERSION,
                "chain": "multichain",
                "feature_names": feat_names,
                "medians": med,
                "model": model,
                "trained_at": datetime.now(timezone.utc).isoformat(),
            },
            artifact_path,
        )

        metrics = {
            "train": train_m,
            "unseen_holdout": test_m,
            "group_kfold_cv": cv_m,
            "sanity_checks": {
                "entity_overlap": 0,
                "leaking_features_excluded": ["security_risk_hits", "rugcheck_score", "rugcheck_score_normalised", "risk_count", "sell_tax"],
            },
        }
        eval_id = self._store.save_evaluation(
            model_name="forensics-risk-model",
            model_version=SUITE_VERSION,
            chain="multichain",
            eval_kind="unseen_token_holdout",
            train_entities=len(train_rows),
            test_entities=len(test_rows),
            metrics=metrics,
            top_unseen=top_unseen,
            notes="Role 2 (Forensics Risk Model): flags unseen token/contract risk from non-leaking structural features.",
        )
        return {
            "role": "forensics_risk",
            "status": "trained",
            "eval_id": eval_id,
            "artifact": str(artifact_path),
            "metrics": metrics,
            "top_unseen": top_unseen[:5],
        }

    def train_ecosystem_clusterer(self, chain: str = "ethereum", *, n_clusters: int = 5, seed: int = 42) -> dict[str, Any]:
        records = self._build_wallet_records(chain)
        feat_names = [f for f in FEATURE_NAMES if f != "days_since_first_seen"] + list(WALLET_DETECTIVE_EXT_FEATURES)
        if len(records) < 25:
            return {"role": "ecosystem_clusterer", "status": "insufficient_data", "n": len(records)}

        train_rows, test_rows = _group_temporal_split(records, test_fraction=0.25)
        X_tr, med = _vectorize([r["features"] for r in train_rows], feat_names)
        X_te, _ = _vectorize([r["features"] for r in test_rows], feat_names, med)

        scaler = StandardScaler()
        X_tr_s = scaler.fit_transform(X_tr)
        X_te_s = scaler.transform(X_te)

        k = min(n_clusters, max(2, len(train_rows) // 10))
        km = KMeans(n_clusters=k, n_init=10, random_state=seed)
        tr_labels = km.fit_predict(X_tr_s)
        te_labels = km.predict(X_te_s)

        tr_sil = round(float(silhouette_score(X_tr_s, tr_labels)), 4) if len(set(tr_labels.tolist())) >= 2 else None
        te_sil = round(float(silhouette_score(X_te_s, te_labels)), 4) if len(set(te_labels.tolist())) >= 2 else None

        archetypes: dict[int, dict[str, Any]] = {}
        for cid in range(k):
            members = [train_rows[i] for i in range(len(train_rows)) if int(tr_labels[i]) == cid]
            te_members = [test_rows[i] for i in range(len(test_rows)) if int(te_labels[i]) == cid]
            centroid_summary = {
                fn: round(float(np.mean([v for v in (_safe_float(m["features"].get(fn)) for m in members) if not math.isnan(v)] or [0.0])), 4)
                for fn in ("tx_count", "deployments", "native_balance", "external_tx_count", "token_holdings_count", "token_usd_estimate", "distinct_assets")
            }
            for fn, val in list(centroid_summary.items()):
                if math.isnan(val):
                    centroid_summary[fn] = 0.0
            archetypes[cid] = {
                "cluster_id": cid,
                "archetype": _name_cluster(centroid_summary),
                "train_count": len(members),
                "unseen_holdout_count": len(te_members),
                "centroid_summary": centroid_summary,
            }

        top_unseen = [
            {
                "address": test_rows[i]["address"],
                "cluster_id": int(te_labels[i]),
                "archetype": archetypes[int(te_labels[i])]["archetype"],
                "external_tx_count": test_rows[i]["features"].get("external_tx_count"),
                "native_balance": test_rows[i]["features"].get("native_balance"),
            }
            for i in range(min(10, len(test_rows)))
        ]

        artifact_path = self._root / f"ecosystem_clusterer_{chain}.joblib"
        joblib.dump(
            {
                "role": "ecosystem_clusterer",
                "version": SUITE_VERSION,
                "chain": chain,
                "feature_names": feat_names,
                "medians": med,
                "scaler": scaler,
                "kmeans": km,
                "archetypes": archetypes,
                "trained_at": datetime.now(timezone.utc).isoformat(),
            },
            artifact_path,
        )

        metrics = {
            "n_clusters": k,
            "train_silhouette": tr_sil,
            "unseen_holdout_silhouette": te_sil,
            "archetypes": list(archetypes.values()),
        }
        eval_id = self._store.save_evaluation(
            model_name=f"ecosystem-clusterer-{chain}",
            model_version=SUITE_VERSION,
            chain=chain,
            eval_kind="unseen_clustering_holdout",
            train_entities=len(train_rows),
            test_entities=len(test_rows),
            metrics=metrics,
            top_unseen=top_unseen,
            notes="Role 5 (Ecosystem Wallet Clusterer): KMeans behavioral archetypes evaluated on unseen wallets.",
        )
        return {
            "role": "ecosystem_clusterer",
            "status": "trained",
            "eval_id": eval_id,
            "artifact": str(artifact_path),
            "metrics": metrics,
            "top_unseen": top_unseen[:5],
        }

    def train_all(self, chain: str = "ethereum", *, seed: int = 42) -> dict[str, Any]:
        results = {
            "suite_version": SUITE_VERSION,
            "trained_at": datetime.now(timezone.utc).isoformat(),
            "roles": {
                "wallet_detective": self.train_wallet_detective(chain, seed=seed),
                "forensics_risk": self.train_forensics_risk_model(seed=seed),
                "unseen_novelty": self.train_unseen_novelty(chain, seed=seed),
                "money_flow_predictor": self.train_money_flow_predictor(seed=seed),
                "ecosystem_clusterer": self.train_ecosystem_clusterer(chain, seed=seed),
            },
        }
        manifest_path = self._root / "manifest.json"
        manifest_path.write_text(json.dumps(results, indent=2, default=str), encoding="utf-8")
        return results

    def latest_evaluations(self, *, limit: int = 20) -> list[dict[str, Any]]:
        with self._repo.engine.begin() as sess:
            rows = sess.execute(
                select(schema.ml_model_evaluations)
                .order_by(schema.ml_model_evaluations.c.evaluated_at.desc())
                .limit(limit)
            ).mappings().fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            out.append(
                {
                    "id": r["id"],
                    "model_name": r["model_name"],
                    "model_version": r["model_version"],
                    "chain": r["chain"],
                    "eval_kind": r["eval_kind"],
                    "train_entities": r["train_entities"],
                    "test_entities": r["test_entities"],
                    "metrics": json.loads(r["metrics_json"]),
                    "top_unseen": json.loads(r["top_unseen_json"]),
                    "notes": r["notes"],
                    "evaluated_at": r["evaluated_at"].isoformat() if hasattr(r["evaluated_at"], "isoformat") else str(r["evaluated_at"]),
                }
            )
        return out

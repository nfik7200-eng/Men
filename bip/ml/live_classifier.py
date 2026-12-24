"""Live-retrainable multi-class wallet categorizer with extended behavioral features,
calibrated confidence, unknown abstention, per-wallet explanations, and validation-gated hot-swap.
"""

from __future__ import annotations

import hashlib
import json
import math
import tempfile
import threading
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import joblib
import numpy as np
from sklearn.calibration import CalibratedClassifierCV
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score, f1_score
from sklearn.model_selection import StratifiedShuffleSplit
from sklearn.preprocessing import StandardScaler

from bip.core.logging import get_logger
from bip.intel.dataset import WalletDataset
from bip.ml.features import FEATURE_NAMES as BASE_FEATURE_NAMES
from bip.ml.features import extract as extract_base_features

log = get_logger("bip.ml.live_classifier")

LIVE_FEATURE_VERSION = "2.0.0"

WALLET_CATEGORIES: tuple[str, ...] = (
    "whale",
    "market_maker",
    "automated_bot",
    "treasury",
    "airdrop_farmer",
    "defi_power_user",
    "bridge_operator",
    "retail",
)
UNKNOWN_CATEGORY = "unknown"

EXTENDED_ONLY_FEATURES: tuple[str, ...] = (
    "tx_cadence_burstiness",
    "counterparty_diversity_ratio",
    "contract_interaction_ratio",
    "dex_interaction_ratio",
    "bridge_interaction_ratio",
    "governance_interaction_ratio",
    "stablecoin_interaction_ratio",
    "inflow_outflow_asymmetry",
    "holding_duration_days",
    "balance_retention_ratio",
    "multi_chain_footprint",
)

EXTENDED_FEATURE_NAMES: tuple[str, ...] = BASE_FEATURE_NAMES + EXTENDED_ONLY_FEATURES

# Representative mainnet contract sets for protocol interaction ratios (lowercased).
KNOWN_DEX_TARGETS: frozenset[str] = frozenset({
    "0x7a250d5630b4cf539739df2c5dacb4c659f2488d",  # Uniswap v2 router
    "0xe592427a0aece92de3edee1f18e0157c05861564",  # Uniswap v3 router
    "0x68b3465833fb72a70ecdf485e0e4c7bd8665fc45",  # Uniswap Universal/SwapRouter02
    "0x1111111254eeb25477b68fb85ed929f73a960582",  # 1inch v5 router
    "0xd9e1ce17f2641f24ae83637ab66a2cca9c378b9f",  # SushiSwap router
    "675kpx9mhtjs2zt1qfr1nyhuzelxfqm9h24wfsut1mp8",  # Raydium AMM v4
    "whirlbmiicvdio4qvufm5kag6ct8vwpyzgff3uctycc",  # Orca Whirlpools
})

KNOWN_BRIDGE_TARGETS: frozenset[str] = frozenset({
    "0x3154cf16ccdb4c6d922629664174b904d80f2c35",  # Base L1 Standard Bridge
    "0x4dbd4fc535ac27206064b68ffcf827b0a60bab3f",  # Arbitrum Delayed Inbox
    "0x3ee18b2214aff97000d974cf647e7c347e8fa585",  # Wormhole Token Bridge
    "0x8731d54e9d02c286767d56ac03e8037c07e01e98",  # Stargate Router
    "0x5c7bcd6e7de5423a257d81b442095a1a6ced35c5",  # Across SpokePool
})

KNOWN_GOVERNANCE_TARGETS: frozenset[str] = frozenset({
    "0x408ed6354d4973f66138c91495f2f2fcbd8724c3",  # Uniswap Governor Bravo
    "0xec568fffba86c094cf06b22134b23074dfe2252c",  # Aave Governance v2
    "0xc0da02939e1441f497fd74f78ce7decb17b66529",  # Compound Governor Bravo
    "0x789fc99093b09ad01c34dc7251d0c89ce143e5a4",  # Arbitrum Core Governor
})

KNOWN_STABLECOIN_ASSETS: frozenset[str] = frozenset({
    "0xa0b86991c6218b36c1d19d4a2e9eb0ce3606eb48",  # USDC Ethereum
    "0xdac17f958d2ee523a2206206994597c13d831ec7",  # USDT Ethereum
    "0x6b175474e89094c44da98b954eedeac495271d0f",  # DAI Ethereum
    "0x833589fcd6edb6e08f4c7c32d4f71b54bdA02913".lower(),  # USDC Base
    "0xaf88d065e77c8cc2239327c5edb3a432268e5831",  # USDC Arbitrum
    "epjfwdd5aufqssqem2qn1xzybapc8g4weggkzwytdt1v",  # USDC Solana
    "es9vmfrzacermjfrf4h2fyd4kconky11mcce8benwnyb",  # USDT Solana
})

FEATURE_REASONS: dict[str, tuple[str, str]] = {
    "tx_cadence_burstiness": ("high short-window transaction burstiness", "steady low-burst transaction cadence"),
    "counterparty_diversity_ratio": ("broad diversity of counterparties", "concentrated counterparty set"),
    "contract_interaction_ratio": ("heavy smart-contract interaction share", "mostly direct EOA transfers"),
    "dex_interaction_ratio": ("frequent DEX router/pool interactions", "minimal DEX activity"),
    "bridge_interaction_ratio": ("frequent cross-chain bridge usage", "minimal bridge usage"),
    "governance_interaction_ratio": ("active DAO/governance voting & calls", "no governance calls"),
    "stablecoin_interaction_ratio": ("high stablecoin transfer share", "low stablecoin transfer share"),
    "inflow_outflow_asymmetry": ("strong net accumulation (inflows > outflows)", "net distribution (outflows > inflows)"),
    "holding_duration_days": ("long observed holding/activity span", "short observed activity span"),
    "balance_retention_ratio": ("high net balance retention", "rapid pass-through / low retention"),
    "multi_chain_footprint": ("active across multiple chains", "single-chain footprint"),
    "tx_count": ("high overall transaction volume", "low transaction count"),
    "tx_per_active_day": ("high daily transaction intensity", "low daily transaction intensity"),
    "inter_tx_cv": ("irregular human-like spacing", "machine-regular transaction timing"),
    "distinct_counterparties": ("large number of distinct counterparties", "few distinct counterparties"),
    "distinct_assets": ("wide variety of tokens traded/held", "few distinct assets"),
}


@dataclass(frozen=True, slots=True)
class FeatureExplanation:
    feature: str
    value: float
    contribution: float
    direction: str  # 'supports' | 'opposes'
    reason: str


@dataclass(frozen=True, slots=True)
class LiveCategoryPrediction:
    chain: str
    address: str
    category: str
    confidence: float
    abstained: bool
    abstention_reason: str | None
    probabilities: dict[str, float]
    top_explanations: tuple[FeatureExplanation, ...]
    model_version: str
    feature_version: str = LIVE_FEATURE_VERSION

    def to_dict(self) -> dict[str, Any]:
        return {
            "chain": self.chain,
            "address": self.address,
            "category": self.category,
            "confidence": round(self.confidence, 4),
            "abstained": self.abstained,
            "abstention_reason": self.abstention_reason,
            "probabilities": {k: round(v, 4) for k, v in self.probabilities.items()},
            "top_explanations": [asdict(e) for e in self.top_explanations],
            "model_version": self.model_version,
            "feature_version": self.feature_version,
        }


@dataclass(frozen=True, slots=True)
class TrainingFeedback:
    chain: str
    address: str
    category: str
    features: dict[str, float | None]
    actor: str = "operator"
    source: str = "confirmed_label"
    recorded_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())


@dataclass(frozen=True, slots=True)
class ValidationGateConfig:
    min_examples: int = 24
    min_classes: int = 2
    val_fraction: float = 0.25
    min_macro_f1: float = 0.60
    min_accuracy: float = 0.65
    max_brier_score: float = 0.35
    regression_tolerance: float = 0.02
    abstention_threshold: float = 0.55


@dataclass(frozen=True, slots=True)
class RetrainOutcome:
    promoted: bool
    version: str | None
    reason: str
    metrics: dict[str, float]
    champion_metrics: dict[str, float] | None
    examples_used: int
    active_version: str | None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def extract_extended_features(
    ds: WalletDataset,
    as_of: datetime,
    *,
    multi_chain_count: int = 1,
    known_contracts: set[str] | None = None,
) -> dict[str, float | None]:
    """Extract base 27 BIP features plus 11 extended behavioral & protocol-interaction features."""
    base_fv = extract_base_features(ds, as_of)
    vals: dict[str, float | None] = dict(base_fv.values)

    txs = [t for t in ds.transactions if t.block_time is not None and t.block_time <= as_of]
    trs = [t for t in ds.transfers if t.block_time is not None and t.block_time <= as_of]
    tx_n = len(txs)
    tr_n = len(trs)

    burst = float(vals.get('burst_max_10min') or 0.0)
    in_cnt = float(vals.get('in_transfer_count') or 0.0)
    out_cnt = float(vals.get('out_transfer_count') or 0.0)
    distinct_cp = float(vals.get('distinct_counterparties') or 0.0)
    span_days = float(vals.get('span_days') or 0.0)

    vals['tx_cadence_burstiness'] = round(burst / max(1.0, float(tx_n)), 6) if tx_n > 0 else None
    vals['counterparty_diversity_ratio'] = (
        round(distinct_cp / max(1.0, in_cnt + out_cnt), 6) if (in_cnt + out_cnt) > 0 else None
    )

    contract_set = {c.lower() for c in (known_contracts or set())} | KNOWN_DEX_TARGETS | KNOWN_BRIDGE_TARGETS | KNOWN_GOVERNANCE_TARGETS
    contract_hits = 0
    dex_hits = 0
    bridge_hits = 0
    gov_hits = 0
    for t in txs:
        targets: list[str] = []
        if getattr(t, 'to_address', None):
            targets.append(str(t.to_address).lower())
        for p in getattr(t, 'program_ids', ()) or ():
            targets.append(str(p).lower())
        if any(x in contract_set for x in targets) or getattr(t, 'created_contract', False):
            contract_hits += 1
        if any(x in KNOWN_DEX_TARGETS for x in targets):
            dex_hits += 1
        if any(x in KNOWN_BRIDGE_TARGETS for x in targets):
            bridge_hits += 1
        if any(x in KNOWN_GOVERNANCE_TARGETS for x in targets):
            gov_hits += 1

    vals['contract_interaction_ratio'] = round(contract_hits / tx_n, 6) if tx_n > 0 else None
    vals['dex_interaction_ratio'] = round(dex_hits / tx_n, 6) if tx_n > 0 else None
    vals['bridge_interaction_ratio'] = round(bridge_hits / tx_n, 6) if tx_n > 0 else None
    vals['governance_interaction_ratio'] = round(gov_hits / tx_n, 6) if tx_n > 0 else None

    stable_hits = 0
    for tr in trs:
        asset = str(getattr(tr, 'asset', '') or '').lower()
        if asset in KNOWN_STABLECOIN_ASSETS or any(sym in asset for sym in ('usdc', 'usdt', 'dai')):
            stable_hits += 1
    vals['stablecoin_interaction_ratio'] = round(stable_hits / tr_n, 6) if tr_n > 0 else None

    total_flow = in_cnt + out_cnt
    vals['inflow_outflow_asymmetry'] = (
        round((in_cnt - out_cnt) / total_flow, 6) if total_flow > 0 else None
    )
    vals['holding_duration_days'] = round(span_days, 4) if tx_n > 0 else None
    vals['balance_retention_ratio'] = (
        round(max(0.0, in_cnt - out_cnt) / in_cnt, 6) if in_cnt > 0 else None
    )
    vals['multi_chain_footprint'] = float(max(1, multi_chain_count))
    return vals


def _vectorize(
    rows: Sequence[Mapping[str, float | None]],
    feature_names: Sequence[str],
    medians: Mapping[str, float] | None = None,
) -> tuple[np.ndarray, dict[str, float]]:
    n = len(rows)
    d = len(feature_names)
    mat = np.zeros((n, d), dtype=np.float64)
    computed_medians: dict[str, float] = dict(medians or {})
    for j, name in enumerate(feature_names):
        col_vals = [float(r[name]) for r in rows if r.get(name) is not None and math.isfinite(float(r[name]))]
        med = computed_medians.get(name)
        if med is None:
            med = float(np.median(col_vals)) if col_vals else 0.0
            computed_medians[name] = med
        for i, r in enumerate(rows):
            v = r.get(name)
            mat[i, j] = float(v) if (v is not None and math.isfinite(float(v))) else med
    return mat, computed_medians


def _multiclass_brier(y_true: Sequence[str], proba: np.ndarray, classes: Sequence[str]) -> float:
    class_idx = {c: i for i, c in enumerate(classes)}
    total = 0.0
    for i, label in enumerate(y_true):
        one_hot = np.zeros(len(classes), dtype=np.float64)
        if label in class_idx:
            one_hot[class_idx[label]] = 1.0
        total += float(np.sum((proba[i] - one_hot) ** 2))
    return total / max(1, len(y_true))


class LiveRetrainingPipeline:
    """Feedback store, versioned artifact registry, validation-gated hot-swap, and rollback."""

    def __init__(
        self,
        storage_dir: Path,
        *,
        gate: ValidationGateConfig | None = None,
    ) -> None:
        self._dir = Path(storage_dir)
        self._dir.mkdir(parents=True, exist_ok=True)
        self._feedback_path = self._dir / 'feedback.jsonl'
        self._manifest_path = self._dir / 'manifest.json'
        self._gate = gate or ValidationGateConfig()
        self._lock = threading.Lock()
        self._cached_version: str | None = None
        self._cached_artifact: dict[str, Any] | None = None

    def _load_manifest(self) -> dict[str, Any]:
        if not self._manifest_path.exists():
            return {"active_version": None, "history": [], "versions": {}}
        return json.loads(self._manifest_path.read_text(encoding='utf-8'))

    def _save_manifest(self, manifest: dict[str, Any]) -> None:
        tmp = self._dir / f'.manifest.{tempfile.mkstemp(dir=self._dir)[1].split("/")[-1]}.tmp'
        tmp.write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding='utf-8')
        tmp.replace(self._manifest_path)

    def record_feedback(self, item: TrainingFeedback) -> dict[str, Any]:
        if item.category not in WALLET_CATEGORIES:
            raise ValueError(f"unsupported category {item.category!r}; valid: {WALLET_CATEGORIES}")
        entry = asdict(item)
        with self._lock:
            with self._feedback_path.open('a', encoding='utf-8') as fh:
                fh.write(json.dumps(entry, sort_keys=True) + '\n')
        return entry

    def load_feedback(self) -> list[TrainingFeedback]:
        if not self._feedback_path.exists():
            return []
        deduped: dict[tuple[str, str], TrainingFeedback] = {}
        for line in self._feedback_path.read_text(encoding='utf-8').splitlines():
            if not line.strip():
                continue
            raw = json.loads(line)
            fb = TrainingFeedback(
                chain=str(raw["chain"]),
                address=str(raw["address"]).lower(),
                category=str(raw["category"]),
                features=dict(raw["features"]),
                actor=str(raw.get("actor", "operator")),
                source=str(raw.get("source", "confirmed_label")),
                recorded_at=str(raw.get("recorded_at", "")),
            )
            deduped[(fb.chain, fb.address)] = fb
        return list(deduped.values())

    def status(self) -> dict[str, Any]:
        with self._lock:
            manifest = self._load_manifest()
            fb = self.load_feedback()
            counts = Counter(x.category for x in fb)
            return {
                "active_version": manifest.get("active_version"),
                "history": list(manifest.get("history", [])),
                "versions": manifest.get("versions", {}),
                "feedback_examples": len(fb),
                "feedback_by_category": dict(counts),
                "feature_version": LIVE_FEATURE_VERSION,
                "abstention_threshold": self._gate.abstention_threshold,
            }

    def _load_artifact(self, version: str) -> dict[str, Any]:
        if self._cached_version == version and self._cached_artifact is not None:
            return self._cached_artifact
        manifest = self._load_manifest()
        meta = manifest.get("versions", {}).get(version)
        if not meta:
            raise FileNotFoundError(f"model version {version!r} not found")
        path = self._dir / meta["file"]
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if digest != meta["sha256"]:
            raise ValueError(f"artifact checksum mismatch for version {version!r}")
        art = joblib.load(path)
        self._cached_version = version
        self._cached_artifact = art
        return art

    def retrain(self, extra_examples: Sequence[TrainingFeedback] = ()) -> RetrainOutcome:
        """Train a candidate model, evaluate on a stratified validation split, and promote only if gated."""
        with self._lock:
            manifest = self._load_manifest()
            active_version = manifest.get("active_version")
            combined = { (x.chain, x.address.lower()): x for x in self.load_feedback() }
            for ex in extra_examples:
                if ex.category in WALLET_CATEGORIES:
                    combined[(ex.chain, ex.address.lower())] = ex
            rows = list(combined.values())
            if len(rows) < self._gate.min_examples:
                return RetrainOutcome(
                    promoted=False,
                    version=None,
                    reason=f"insufficient examples ({len(rows)} < {self._gate.min_examples})",
                    metrics={},
                    champion_metrics=None,
                    examples_used=len(rows),
                    active_version=active_version,
                )

            counts = Counter(r.category for r in rows)
            eligible_classes = {c for c, cnt in counts.items() if cnt >= 2}
            rows = [r for r in rows if r.category in eligible_classes]
            if len(eligible_classes) < self._gate.min_classes:
                return RetrainOutcome(
                    promoted=False,
                    version=None,
                    reason=f"insufficient distinct classes with >=2 samples ({len(eligible_classes)} < {self._gate.min_classes})",
                    metrics={},
                    champion_metrics=None,
                    examples_used=len(rows),
                    active_version=active_version,
                )

            y = np.array([r.category for r in rows])
            splitter = StratifiedShuffleSplit(n_splits=1, test_size=self._gate.val_fraction, random_state=42)
            train_idx, val_idx = next(splitter.split(np.zeros(len(rows)), y))
            train_rows = [rows[i] for i in train_idx]
            val_rows = [rows[i] for i in val_idx]

            X_train_raw, medians = _vectorize([r.features for r in train_rows], EXTENDED_FEATURE_NAMES)
            X_val_raw, _ = _vectorize([r.features for r in val_rows], EXTENDED_FEATURE_NAMES, medians)
            y_train = [r.category for r in train_rows]
            y_val = [r.category for r in val_rows]

            scaler = StandardScaler()
            X_train = scaler.fit_transform(X_train_raw)
            X_val = scaler.transform(X_val_raw)

            base_lr = LogisticRegression(max_iter=500, class_weight="balanced", random_state=42)
            base_lr.fit(X_train, y_train)

            min_train_class = min(Counter(y_train).values())
            if min_train_class >= 3:
                cv_folds = min(3, min_train_class)
                clf: Any = CalibratedClassifierCV(LogisticRegression(max_iter=500, class_weight="balanced", random_state=42), cv=cv_folds, method='sigmoid')
                clf.fit(X_train, y_train)
                calibrated = True
            else:
                clf = base_lr
                calibrated = False

            proba = clf.predict_proba(X_val)
            classes = list(clf.classes_)
            preds = [classes[int(np.argmax(p))] for p in proba]
            max_conf = [float(np.max(p)) for p in proba]
            val_macro_f1 = float(f1_score(y_val, preds, average='macro', zero_division=0))
            val_acc = float(accuracy_score(y_val, preds))
            val_brier = float(_multiclass_brier(y_val, proba, classes))
            abstain_rate = sum(1 for c in max_conf if c < self._gate.abstention_threshold) / max(1, len(max_conf))

            metrics = {
                "macro_f1": round(val_macro_f1, 4),
                "accuracy": round(val_acc, 4),
                "brier_score": round(val_brier, 4),
                "abstention_rate": round(abstain_rate, 4),
            }

            champion_metrics: dict[str, float] | None = None
            if active_version:
                try:
                    champ_art = self._load_artifact(active_version)
                    X_val_c, _ = _vectorize([r.features for r in val_rows], champ_art['feature_names'], champ_art['medians'])
                    X_val_cs = champ_art['scaler'].transform(X_val_c)
                    c_proba = champ_art['classifier'].predict_proba(X_val_cs)
                    c_classes = list(champ_art['classifier'].classes_)
                    c_preds = [c_classes[int(np.argmax(p))] for p in c_proba]
                    champion_metrics = {
                        "macro_f1": round(float(f1_score(y_val, c_preds, average="macro", zero_division=0)), 4),
                        "accuracy": round(float(accuracy_score(y_val, c_preds)), 4),
                        "brier_score": round(float(_multiclass_brier(y_val, c_proba, c_classes)), 4),
                    }
                except Exception as exc:  # noqa: BLE001
                    log.warning("champion_eval_failed version=%s error=%s", active_version, exc)

            # Strict promotion gating
            if val_macro_f1 < self._gate.min_macro_f1:
                return RetrainOutcome(False, None, f'val macro_f1 {val_macro_f1:.3f} < {self._gate.min_macro_f1:.3f}', metrics, champion_metrics, len(rows), active_version)
            if val_acc < self._gate.min_accuracy:
                return RetrainOutcome(False, None, f'val accuracy {val_acc:.3f} < {self._gate.min_accuracy:.3f}', metrics, champion_metrics, len(rows), active_version)
            if val_brier > self._gate.max_brier_score:
                return RetrainOutcome(False, None, f'val brier_score {val_brier:.3f} > {self._gate.max_brier_score:.3f}', metrics, champion_metrics, len(rows), active_version)
            if champion_metrics is not None and val_macro_f1 < (champion_metrics['macro_f1'] - self._gate.regression_tolerance):
                return RetrainOutcome(
                    False,
                    None,
                    f"candidate macro_f1 {val_macro_f1:.3f} regressed below champion {champion_metrics['macro_f1']:.3f}",
                    metrics,
                    champion_metrics,
                    len(rows),
                    active_version,
                )

            # Save versioned artifact and atomically hot-swap active pointer
            version = f"live-{datetime.now(UTC).strftime('%Y%m%dT%H%M%S')}-{len(manifest.get('versions', {})) + 1}"
            file_name = f'{version}.joblib'
            art_path = self._dir / file_name
            artifact = {
                "version": version,
                "feature_version": LIVE_FEATURE_VERSION,
                "feature_names": list(EXTENDED_FEATURE_NAMES),
                "medians": medians,
                "scaler": scaler,
                "classifier": clf,
                "explainer_lr": base_lr,
                "calibrated": calibrated,
                "classes": classes,
                "metrics": metrics,
                "created_at": datetime.now(UTC).isoformat(),
            }
            joblib.dump(artifact, art_path)
            sha256 = hashlib.sha256(art_path.read_bytes()).hexdigest()

            history: list[str] = list(manifest.get('history', []))
            if active_version:
                history.append(active_version)
            versions = dict(manifest.get('versions', {}))
            versions[version] = {
                "file": file_name,
                "sha256": sha256,
                "metrics": metrics,
                "examples_used": len(rows),
                "calibrated": calibrated,
                "classes": classes,
                "created_at": artifact["created_at"],
            }
            manifest["active_version"] = version
            manifest["history"] = history[-20:]
            manifest["versions"] = versions
            self._save_manifest(manifest)
            self._cached_version = version
            self._cached_artifact = artifact
            return RetrainOutcome(True, version, 'passed validation gate and promoted', metrics, champion_metrics, len(rows), version)

    def rollback(self) -> dict[str, Any]:
        """Atomically roll back active_version to the previous promoted version."""
        with self._lock:
            manifest = self._load_manifest()
            history: list[str] = list(manifest.get("history", []))
            if not history:
                return {"rolled_back": False, "reason": "no previous version in rollback history", "active_version": manifest.get("active_version")}
            prev = history.pop()
            old_active = manifest.get("active_version")
            manifest["active_version"] = prev
            manifest["history"] = history
            self._save_manifest(manifest)
            self._cached_version = None
            self._cached_artifact = None
            return {"rolled_back": True, "from_version": old_active, "active_version": prev}

    def classify(
        self,
        chain: str,
        address: str,
        features: Mapping[str, float | None],
        *,
        top_k: int = 5,
    ) -> LiveCategoryPrediction:
        """Classify a wallet with calibrated confidence, unknown abstention, and per-wallet explanations."""
        with self._lock:
            manifest = self._load_manifest()
            active_version = manifest.get("active_version")
            if not active_version:
                return LiveCategoryPrediction(
                    chain=chain,
                    address=address,
                    category=UNKNOWN_CATEGORY,
                    confidence=0.0,
                    abstained=True,
                    abstention_reason="no promoted live model available",
                    probabilities={},
                    top_explanations=(),
                    model_version="none",
                )
            art = self._load_artifact(active_version)

        tx_count = features.get('tx_count')
        if tx_count is not None and float(tx_count) < 2:
            return LiveCategoryPrediction(
                chain=chain,
                address=address,
                category=UNKNOWN_CATEGORY,
                confidence=0.0,
                abstained=True,
                abstention_reason="insufficient observed activity (tx_count < 2)",
                probabilities={},
                top_explanations=(),
                model_version=active_version,
            )

        feat_names: list[str] = list(art['feature_names'])
        X_raw, _ = _vectorize([features], feat_names, art['medians'])
        X_scaled = art['scaler'].transform(X_raw)
        proba = art['classifier'].predict_proba(X_scaled)[0]
        classes = list(art['classes'])
        probs = {classes[i]: float(proba[i]) for i in range(len(classes))}
        best_idx = int(np.argmax(proba))
        best_cat = classes[best_idx]
        best_conf = float(proba[best_idx])

        explanations = self._explain(art['explainer_lr'], X_scaled[0], X_raw[0], feat_names, best_cat, top_k=top_k)

        if best_conf < self._gate.abstention_threshold:
            return LiveCategoryPrediction(
                chain=chain,
                address=address,
                category=UNKNOWN_CATEGORY,
                confidence=best_conf,
                abstained=True,
                abstention_reason=f"top class {best_cat!r} confidence {best_conf:.2f} below abstention threshold {self._gate.abstention_threshold:.2f}",
                probabilities=probs,
                top_explanations=explanations,
                model_version=active_version,
            )

        return LiveCategoryPrediction(
            chain=chain,
            address=address,
            category=best_cat,
            confidence=best_conf,
            abstained=False,
            abstention_reason=None,
            probabilities=probs,
            top_explanations=explanations,
            model_version=active_version,
        )

    def _explain(
        self,
        lr: LogisticRegression,
        x_scaled: np.ndarray,
        x_raw: np.ndarray,
        feature_names: Sequence[str],
        target_class: str,
        *,
        top_k: int = 5,
    ) -> tuple[FeatureExplanation, ...]:
        lr_classes = list(lr.classes_)
        if target_class not in lr_classes:
            return ()
        if lr.coef_.shape[0] == 1:
            # Binary logistic regression: coef_[0] corresponds to classes_[1]
            coef = lr.coef_[0] if target_class == lr_classes[1] else -lr.coef_[0]
        else:
            coef = lr.coef_[lr_classes.index(target_class)]
        contribs = coef * x_scaled
        ranked = sorted(range(len(feature_names)), key=lambda i: abs(float(contribs[i])), reverse=True)
        out: list[FeatureExplanation] = []
        for i in ranked[: max(1, top_k)]:
            c = float(contribs[i])
            name = feature_names[i]
            val = float(x_raw[i])
            pos_desc, neg_desc = FEATURE_REASONS.get(name, (f'elevated {name}', f'low {name}'))
            reason = pos_desc if float(x_scaled[i]) >= 0 else neg_desc
            out.append(
                FeatureExplanation(
                    feature=name,
                    value=round(val, 4),
                    contribution=round(c, 4),
                    direction="supports" if c >= 0 else "opposes",
                    reason=reason,
                )
            )
        return tuple(out)

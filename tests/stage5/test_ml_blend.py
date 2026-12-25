"""Wallet-classifier blend (random forest + logistic member): behaviour and compatibility."""

from __future__ import annotations

import pickle

import numpy as np
import pytest

from bip.ml import backend
from bip.ml.features import FEATURE_NAMES


def _data(n: int = 120, seed: int = 0) -> tuple[list[dict[str, float | None]], np.ndarray]:
    rng = np.random.default_rng(seed)
    rows: list[dict[str, float | None]] = []
    y = []
    for i in range(n):
        label = int(i % 2 == 0)
        row: dict[str, float | None] = {name: float(rng.normal()) for name in FEATURE_NAMES}
        row["tx_count"] = float(rng.integers(1, 50) * (4 if label else 1))
        if i % 7 == 0:
            row["median_inter_tx_s"] = None
        rows.append(row)
        y.append(label)
    return rows, np.array(y)


def _fit() -> tuple[backend.LabelModel, np.ndarray]:
    rows, y = _data()
    x, _ = backend.matrix(rows, FEATURE_NAMES)
    m = backend.fit_label(
        "smart_contract",
        x[:72],
        y[:72],
        x[72:96],
        y[72:96],
        seed=7,
        high_target=0.95,
        moderate_target=0.8,
        min_support=5,
    )
    return m, x[96:]


def test_blend_is_default_and_scores_are_probabilities() -> None:
    m, x = _fit()
    assert isinstance(m.estimator, backend.BlendedEstimator)
    p = backend.scores(m, x)
    assert len(p) == len(x)
    assert all(0.0 <= v <= 1.0 for v in p)
    assert isinstance(m.estimator.forest, object)


def test_blend_can_be_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BIP_ML_BLEND", "0")
    m, _ = _fit()
    assert not isinstance(m.estimator, backend.BlendedEstimator)


def test_blend_exposes_forest_importances_and_round_trips() -> None:
    m, x = _fit()
    imp = m.estimator.feature_importances_
    assert imp is not None
    assert len(imp) == 2 * len(FEATURE_NAMES)
    clone = pickle.loads(pickle.dumps(m.estimator))  # noqa: S301 - our own artifact
    assert np.allclose(clone.predict_proba(x), m.estimator.predict_proba(x))


def test_linear_matrix_matches_evaluation_preprocessing() -> None:
    rows, _ = _data(30)
    x, _ = backend.matrix(rows, FEATURE_NAMES)
    xl, med = backend._linear_matrix(x, FEATURE_NAMES, None)  # pyright: ignore[reportPrivateUsage]
    assert xl.shape == x.shape
    j = list(FEATURE_NAMES).index("tx_count")
    raw = np.array([r["tx_count"] for r in rows], dtype=float)
    assert np.allclose(xl[:, j], np.log1p(raw))
    k = list(FEATURE_NAMES).index("median_inter_tx_s")
    missing = [i for i, r in enumerate(rows) if r["median_inter_tx_s"] is None]
    assert missing
    assert all(xl[i, len(FEATURE_NAMES) + k] == 1.0 for i in missing)
    assert len(med) == len(FEATURE_NAMES)

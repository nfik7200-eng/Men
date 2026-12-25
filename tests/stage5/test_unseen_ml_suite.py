"""Unit tests for the 5-role Men/BIP Unseen ML Intelligence Suite."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from bip.config.settings import Settings
from bip.db.engine import create_db_engine
from bip.db.repository import Repository
from bip.ml.unseen_trainer import MODEL_ROLES, UnseenMLSuite
from bip.sources.free_data_store import FreeDataStore


def test_unseen_ml_suite_all_5_roles_no_leakage(tmp_path: Path) -> None:
    settings = Settings(data_root=tmp_path)
    engine = create_db_engine(settings)
    repo = Repository(engine)
    store = FreeDataStore(repo, settings)
    base_ts = datetime(2026, 12, 1, tzinfo=timezone.utc)

    # Seed 40 distinct wallet samples (20 contracts, 20 EOAs) + external snapshots
    for i in range(40):
        addr = f"0x{i + 1:040x}"
        is_c = 1 if i % 2 == 0 else 0
        ts = base_ts + timedelta(hours=i)
        ext_feats = {
            "is_contract": float(is_c),
            "native_balance": 50.0 + i if is_c else 0.5 + (i % 5),
            "external_tx_count": 5000.0 + i * 10 if is_c else 10.0 + i,
            "token_holdings_count": 40.0 if is_c else 2.0,
            "token_usd_estimate": 100000.0 if is_c else 200.0,
            "goplus_malicious_score": 0.0,
        }
        store.save_snapshot(
            provider="ethplorer+goplus",
            kind="address_profile",
            chain="ethereum",
            subject=addr,
            features=ext_feats,
            payload=ext_feats,
            fetched_at=ts,
        )
        store.save_training_sample(
            entity_key=f"ethereum:{addr}",
            chain="ethereum",
            address=addr,
            entity_kind="wallet",
            as_of=ts,
            label_name="smart_contract",
            label_value=is_c,
            label_source="non_rpc:ethplorer",
            features=ext_feats,
            data_sources=["ethplorer"],
        )

    # Seed 24 distinct pool flow samples
    for i in range(24):
        pool = f"0xpool{i:036x}"
        br = 1 if i % 2 == 0 else 0
        ts = base_ts + timedelta(hours=i)
        store.save_training_sample(
            entity_key=f"ethereum:{pool}",
            chain="ethereum",
            address=pool,
            entity_kind="pool",
            as_of=ts,
            label_name="money_flow_breakout",
            label_value=br,
            label_source="non_rpc:geckoterminal",
            features={
                "liquidity_usd": 500000.0 if br else 80000.0,
                "volume_24h_usd": 2000000.0 if br else 15000.0,
                "volume_to_liquidity": 4.0 if br else 0.18,
                "buys_24h": 400.0 if br else 30.0,
                "sells_24h": 150.0 if br else 60.0,
                "total_trades_24h": 550.0 if br else 90.0,
                "buy_pressure_ratio": 0.72 if br else 0.33,
                "price_change_24h_pct": 25.0 if br else -5.0,
            },
            data_sources=["geckoterminal"],
        )

    # Seed 16 distinct token security samples
    for i in range(16):
        tok = f"0xtok{i:037x}"
        risky = 1 if i % 2 == 0 else 0
        ts = base_ts + timedelta(hours=i)
        store.save_training_sample(
            entity_key=f"ethereum:{tok}",
            chain="ethereum",
            address=tok,
            entity_kind="token",
            as_of=ts,
            label_name="token_security_risk",
            label_value=risky,
            label_source="non_rpc:goplus",
            features={
                "is_open_source": 0.0 if risky else 1.0,
                "is_proxy": 1.0 if risky else 0.0,
                "buy_tax": 0.15 if risky else 0.0,
                "holder_count": 15.0 if risky else 4000.0,
                "lp_holder_count": 1.0 if risky else 25.0,
                "lp_locked_pct": 5.0 if risky else 98.0,
                "security_risk_hits": 4.0 if risky else 0.0,
            },
            data_sources=["goplus"],
        )

    assert len(MODEL_ROLES) == 5
    suite = UnseenMLSuite(repo, settings)
    out = suite.train_all(chain="ethereum", seed=42)

    for role_name in MODEL_ROLES:
        r = out["roles"][role_name]
        assert r["status"] == "trained", f"{role_name} failed: {r}"
        assert Path(r["artifact"]).exists()

    # Check zero entity overlap & leakage guards
    wd = out["roles"]["wallet_detective"]["metrics"]
    assert wd["sanity_checks"]["entity_overlap"] == 0
    assert "is_contract" in wd["sanity_checks"]["leaking_features_excluded"]
    assert wd["unseen_holdout"]["roc_auc"] >= 0.9

    mf = out["roles"]["money_flow_predictor"]["metrics"]
    assert mf["sanity_checks"]["entity_overlap"] == 0
    assert "price_change_24h_pct" in mf["sanity_checks"]["leaking_features_excluded"]
    assert mf["unseen_holdout"]["roc_auc"] >= 0.9

    evals = suite.latest_evaluations(limit=10)
    assert len(evals) == 5

    engine.dispose()

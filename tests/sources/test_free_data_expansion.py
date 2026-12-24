"""Unit tests for expanded free non-RPC providers, BigQuery snapshot importer, and FreeDataStore."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from sqlalchemy import func, select

from bip.config.settings import Settings
from bip.db import schema
from bip.db.engine import create_db_engine
from bip.db.repository import Repository
from bip.sources.bigquery_public import bigquery_public_status, import_bigquery_snapshot
from bip.sources.free_data import FreeDataHub
from bip.sources.free_data_store import FreeDataStore


def _make_repo(tmp_path: Path) -> tuple[Repository, Settings]:
    settings = Settings(data_root=tmp_path)
    engine = create_db_engine(settings)
    return Repository(engine), settings


def test_free_data_hub_new_providers_mocked() -> None:
    def fake_fetch(method: str, url: str, body: Any, timeout: float) -> tuple[int, str, dict[str, str]]:
        if "eth.blockscout.com/api/v2/addresses/0xabc/counters" in url:
            return 200, json.dumps({"transactions_count": "42", "token_transfers_count": "17"}), {}
        if "eth.blockscout.com/api/v2/addresses/0xabc/token-balances" in url:
            return 200, json.dumps([{"token": {"address": "0x1", "symbol": "USDC", "type": "ERC-20"}, "value": "1000"}]), {}
        if "eth.blockscout.com/api/v2/addresses/0xabc/transactions" in url:
            return 200, json.dumps({"items": [{"hash": "0xtx1", "status": "ok", "from": {"hash": "0xabc"}, "to": {"hash": "0xdef"}}]}), {}
        if "eth.blockscout.com/api/v2/addresses/0xabc" in url:
            return 200, json.dumps({"hash": "0xabc", "is_contract": True, "is_verified": True, "coin_balance": "2000000000000000000"}), {}
        if "api.ethplorer.io/getAddressInfo" in url:
            return 200, json.dumps({
                "address": "0xabc",
                "ETH": {"balance": 3.5, "price": {"rate": 2000.0}},
                "countTxs": 120,
                "contractInfo": {"creatorAddress": "0xdev"},
                "tokens": [{"balance": 10, "tokenInfo": {"decimals": "0", "price": {"rate": 5.0}}}],
            }), {}
        if "sourcify.dev/server/v2/contract/1/0xabc" in url:
            return 200, json.dumps({"match": "exact_match", "verifiedAt": "2026-01-01T00:00:00Z"}), {}
        if "sourcify.dev/server/v2/contract/1/0xunverified" in url:
            return 404, "", {}
        if "api.gopluslabs.io/api/v1/address_security" in url:
            return 200, json.dumps({"code": 1, "result": {"contract_address": "1", "phishing_activities": "1", "mixer": "0"}}), {}
        if "api.gopluslabs.io/api/v1/token_security" in url:
            return 200, json.dumps({"code": 1, "result": {"0xtok": {"is_open_source": "1", "is_honeypot": "0", "buy_tax": "0.01", "sell_tax": "0.02", "holder_count": "500"}}}), {}
        if "api.rugcheck.xyz/v1/tokens/So111" in url:
            return 200, json.dumps({"tokenProgram": "Tokenkeg", "score": 100, "score_normalised": 12, "lpLockedPct": 99.5, "risks": [{"name": "low"}]}), {}
        if "api.llama.fi/v2/chains" in url:
            return 200, json.dumps([{"name": "Ethereum", "tvl": 5e10}, {"name": "Solana", "tvl": 1e10}]), {}
        if "api.coingecko.com/api/v3/coins/markets" in url:
            return 200, json.dumps([{"id": "ethereum", "symbol": "eth", "current_price": 2000, "market_cap": 2e11, "price_change_percentage_24h": 3.5}]), {}
        return 404, "", {}

    hub = FreeDataHub(fetcher=fake_fetch)
    bs = hub.get_blockscout_address("0xabc", chain="ethereum")
    assert bs["is_contract"] is True and bs["balance_native"] == pytest.approx(2.0)
    assert hub.get_blockscout_address_counters("0xabc")["transactions_count"] == 42
    assert len(hub.get_blockscout_address_tokens("0xabc")) == 1
    assert len(hub.get_blockscout_address_txs("0xabc")) == 1

    ep = hub.get_ethplorer_address_info("0xabc")
    assert ep["is_contract"] is True and ep["eth_balance"] == pytest.approx(3.5) and ep["tx_count"] == 120

    sc = hub.get_sourcify_contract("0xabc")
    assert sc["verified"] is True
    assert hub.get_sourcify_contract("0xunverified")["verified"] is False

    gp_addr = hub.get_goplus_address_security("0xabc")
    assert gp_addr["risk_flag_count"] == 1 and "phishing_activities" in gp_addr["risk_flags"]

    gp_tok = hub.get_goplus_token_security("0xtok")
    assert gp_tok["found"] is True and gp_tok["holder_count"] == 500

    rc = hub.get_rugcheck_solana_token("So111")
    assert rc["lp_locked_pct"] == pytest.approx(99.5) and rc["risk_count"] == 1

    assert hub.get_defillama_chains(limit=2)[0]["name"] == "Ethereum"
    assert hub.get_coingecko_markets(limit=5)[0]["symbol"] == "eth"

    enriched = hub.enrich_evm_address("0xabc", chain="ethereum", try_blockscout=False)
    assert "ethplorer" in enriched["sources_used"] and "goplus" in enriched["sources_used"]
    assert enriched["features"]["is_contract"] == 1.0
    assert enriched["features"]["contract_verified"] == 1.0


def test_bigquery_snapshot_importers_and_status(tmp_path: Path) -> None:
    repo, settings = _make_repo(tmp_path)
    st = bigquery_public_status(settings)
    assert len(st["templates"]) >= 3

    # JSONL import
    jsonl_path = tmp_path / "bq.jsonl"
    jsonl_path.write_text(
        json.dumps({"address": "0x1111111111111111111111111111111111111111", "tx_count": 25, "total_eth_sent": 4.2, "label_name": "smart_contract", "label_value": 0}) + "\n",
        encoding="utf-8",
    )
    r_jsonl = import_bigquery_snapshot(jsonl_path, repo, chain="ethereum")
    assert r_jsonl["snapshots_saved"] == 1 and r_jsonl["samples_saved"] == 1

    # CSV import
    csv_path = tmp_path / "bq.csv"
    csv_path.write_text("address,tx_count,deployments\n0x2222222222222222222222222222222222222222,12,2\n", encoding="utf-8")
    r_csv = import_bigquery_snapshot(csv_path, repo, chain="ethereum")
    assert r_csv["snapshots_saved"] == 1

    # Parquet import
    pq_path = tmp_path / "bq.parquet"
    tbl = pa.table({"address": ["0x3333333333333333333333333333333333333333"], "tx_count": [99], "total_eth_sent": [15.0]})
    pq.write_table(tbl, pq_path)
    r_pq = import_bigquery_snapshot(pq_path, repo, chain="ethereum")
    assert r_pq["snapshots_saved"] == 1

    with repo.engine.begin() as conn:
        cnt = conn.execute(select(func.count()).select_from(schema.external_intel_snapshots)).scalar_one()
    assert cnt == 3


def test_free_data_store_dedup_and_pruning(tmp_path: Path) -> None:
    repo, settings = _make_repo(tmp_path)
    store = FreeDataStore(repo, settings)
    old_ts = datetime.now(timezone.utc) - timedelta(days=120)
    now = datetime.now(timezone.utc)

    store.save_snapshot(provider="ethplorer", kind="address_profile", chain="ethereum", subject="0xold", features={"tx_count": 1}, payload={"a": 1}, fetched_at=old_ts)
    store.save_snapshot(provider="ethplorer", kind="address_profile", chain="ethereum", subject="0xnew", features={"tx_count": 5}, payload={"a": 2}, fetched_at=now)
    # Upsert dedup on same key
    store.save_snapshot(provider="ethplorer", kind="address_profile", chain="ethereum", subject="0xnew", features={"tx_count": 9}, payload={"a": 3}, fetched_at=now)

    feats = store.get_wallet_external_features("ethereum")
    assert feats["0xnew"]["tx_count"] == 9.0

    pruned = store.prune_old_snapshots(max_rows=10, max_age_days=90)
    assert pruned["snapshots_pruned"] == 1

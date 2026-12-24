"""Google BigQuery Public Crypto Datasets connector & offline Parquet/JSONL/CSV snapshot importer.

Supports two modes without burning any RPC quota:
1. Live mode (1 TiB/month free tier on Google Cloud BigQuery) via ``bip.sources.bigquery`` when a
   GCP service-account JSON or Application Default Credentials (ADC) are configured.
2. Offline snapshot mode: imports exported BigQuery Parquet (via pyarrow), JSONL, or CSV files
   directly into BIP's ``external_intel_snapshots`` and ``ml_training_samples`` SQLite tables.
"""

from __future__ import annotations

import csv
import hashlib
import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from bip.config.settings import Settings
from bip.db import schema
from bip.db.repository import Repository


@dataclass(frozen=True)
class PublicDatasetTemplate:
    name: str
    chain: str
    dataset: str
    description: str
    sql: str


PUBLIC_TEMPLATES: dict[str, PublicDatasetTemplate] = {
    "eth_wallet_activity_30d": PublicDatasetTemplate(
        name="eth_wallet_activity_30d",
        chain="ethereum",
        dataset="bigquery-public-data.crypto_ethereum",
        description="Per-wallet 30-day transaction, gas, value, and counterparty aggregates on Ethereum.",
        sql=(
            "SELECT from_address AS address, COUNT(*) AS tx_count, "
            "COUNT(DISTINCT to_address) AS distinct_counterparties, "
            "SUM(CAST(value AS FLOAT64)) / 1e18 AS total_eth_sent, "
            "COUNTIF(receipt_contract_address IS NOT NULL) AS deployments, "
            "COUNTIF(receipt_status = 0) / NULLIF(COUNT(*), 0) AS failed_tx_rate "
            "FROM `bigquery-public-data.crypto_ethereum.transactions` "
            "WHERE block_timestamp >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 30 DAY) "
            "GROUP BY from_address HAVING tx_count >= 5 LIMIT 5000"
        ),
    ),
    "eth_token_flows_7d": PublicDatasetTemplate(
        name="eth_token_flows_7d",
        chain="ethereum",
        dataset="bigquery-public-data.crypto_ethereum",
        description="7-day ERC-20 token transfer velocity and unique holder churn.",
        sql=(
            "SELECT token_address AS address, COUNT(*) AS transfer_count, "
            "COUNT(DISTINCT from_address) AS unique_senders, "
            "COUNT(DISTINCT to_address) AS unique_receivers "
            "FROM `bigquery-public-data.crypto_ethereum.token_transfers` "
            "WHERE block_timestamp >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 7 DAY) "
            "GROUP BY token_address HAVING transfer_count >= 50 LIMIT 5000"
        ),
    ),
    "sol_account_activity_7d": PublicDatasetTemplate(
        name="sol_account_activity_7d",
        chain="solana",
        dataset="bigquery-public-data.crypto_solana_mainnet_us",
        description="7-day Solana account transaction and fee activity from Google Cloud public dataset.",
        sql=(
            "SELECT signer AS address, COUNT(*) AS tx_count, "
            "AVG(fee) / 1e9 AS avg_fee_sol "
            "FROM `bigquery-public-data.crypto_solana_mainnet_us.Transactions`, "
            "UNNEST(accounts) AS acc WITH OFFSET pos "
            "WHERE block_timestamp >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL 7 DAY) "
            "AND pos = 0 "
            "GROUP BY signer HAVING tx_count >= 5 LIMIT 5000"
        ),
    ),
}


def bigquery_public_status(settings: Settings | None = None) -> dict[str, Any]:
    """Report whether live GCP BigQuery credentials are configured and list public SQL templates."""
    sa_path = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS") or ""
    adc_path = Path.home() / ".config" / "gcloud" / "application_default_credentials.json"
    configured_sa = False
    if settings is not None:
        bq_cfg = getattr(settings.sources, "bigquery", None)
        if bq_cfg is not None and getattr(bq_cfg, "credentials_path", None):
            configured_sa = Path(str(bq_cfg.credentials_path)).exists()
    env_sa = bool(sa_path and Path(sa_path).exists())
    adc_exists = adc_path.exists()
    live_ready = configured_sa or env_sa or adc_exists
    return {
        "live_credentials_configured": live_ready,
        "env_google_application_credentials": env_sa,
        "gcloud_adc_present": adc_exists,
        "bip_settings_credentials": configured_sa,
        "free_tier_note": (
            "Google Cloud BigQuery includes 1 TiB/month of free queries on "
            "bigquery-public-data.crypto_ethereum and crypto_solana_mainnet_us. "
            "Offline Parquet/JSONL/CSV snapshot import is always available."
        ),
        "templates": [
            {
                "name": t.name,
                "chain": t.chain,
                "dataset": t.dataset,
                "description": t.description,
            }
            for t in PUBLIC_TEMPLATES.values()
        ],
    }


def _read_snapshot_rows(path: Path, max_rows: int) -> list[dict[str, Any]]:
    suffix = path.suffix.lower()
    if suffix == ".parquet":
        import pyarrow.parquet as pq

        table = pq.read_table(path)
        rows = table.slice(0, max_rows).to_pylist()
        return [dict(r) for r in rows]
    if suffix in {".jsonl", ".ndjson"}:
        out: list[dict[str, Any]] = []
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                obj = json.loads(line)
                if isinstance(obj, dict):
                    out.append(obj)
                if len(out) >= max_rows:
                    break
        return out
    if suffix == ".csv":
        out = []
        with path.open("r", encoding="utf-8", newline="") as fh:
            reader = csv.DictReader(fh)
            for row in reader:
                out.append(dict(row))
                if len(out) >= max_rows:
                    break
        return out
    raise ValueError(f"Unsupported BigQuery snapshot format: {suffix} (expected .parquet, .jsonl, or .csv)")


def _coerce_numeric_features(row: dict[str, Any]) -> dict[str, float]:
    feats: dict[str, float] = {}
    for k, v in row.items():
        if k in {"address", "wallet", "token_address", "chain", "label", "label_name", "label_class", "as_of"}:
            continue
        if isinstance(v, bool):
            feats[k] = 1.0 if v else 0.0
        elif isinstance(v, (int, float)):
            feats[k] = float(v)
        elif isinstance(v, str):
            try:
                feats[k] = float(v)
            except ValueError:
                pass
    return feats


def import_bigquery_snapshot(
    path: str | Path,
    repo: Repository,
    *,
    chain: str = "ethereum",
    dataset_kind: str = "bigquery_wallet_stats",
    entity_kind: str = "wallet",
    max_rows: int = 5000,
) -> dict[str, Any]:
    """Import a local BigQuery Parquet/JSONL/CSV export into BIP external_intel_snapshots & ml_training_samples."""
    src = Path(path)
    if not src.exists():
        raise FileNotFoundError(f"BigQuery snapshot file not found: {src}")
    rows = _read_snapshot_rows(src, max_rows=max(1, max_rows))
    now = datetime.now(timezone.utc)
    snapshots_saved = 0
    samples_saved = 0
    skipped = 0

    with repo.engine.begin() as sess:
        for row in rows:
            addr = str(row.get("address") or row.get("wallet") or row.get("token_address") or "").strip()
            if not addr:
                skipped += 1
                continue
            row_chain = str(row.get("chain") or chain).strip().lower()
            subject = addr.lower() if row_chain != "solana" else addr
            feats = _coerce_numeric_features(row)
            payload_str = json.dumps(row, default=str, sort_keys=True)[:4000]
            feat_str = json.dumps(feats, sort_keys=True)
            digest = hashlib.sha256(payload_str.encode("utf-8")).hexdigest()

            stmt = sqlite_insert(schema.external_intel_snapshots).values(
                provider="bigquery_public",
                kind=dataset_kind,
                chain=row_chain,
                subject=subject,
                features_json=feat_str,
                payload_json=payload_str,
                content_sha256=digest,
                fetched_at=now,
            )
            stmt = stmt.on_conflict_do_update(
                index_elements=["provider", "kind", "chain", "subject"],
                set_={
                    "features_json": feat_str,
                    "payload_json": payload_str,
                    "content_sha256": digest,
                    "fetched_at": now,
                },
            )
            sess.execute(stmt)
            snapshots_saved += 1

            label_name = row.get("label_name") or ("bigquery_profile" if feats else None)
            if label_name:
                raw_val = row.get("label_value")
                label_val: int | None = None
                if raw_val is not None and str(raw_val) != "":
                    try:
                        label_val = int(float(raw_val))
                    except ValueError:
                        label_val = None
                label_cls = str(row["label_class"]) if row.get("label_class") else None
                entity_key = f"{row_chain}:{subject}"
                s_stmt = sqlite_insert(schema.ml_training_samples).values(
                    entity_key=entity_key,
                    chain=row_chain,
                    address=subject,
                    entity_kind=entity_kind,
                    as_of=now,
                    label_name=str(label_name),
                    label_value=label_val,
                    label_class=label_cls,
                    label_source="bigquery_public_snapshot",
                    features_json=feat_str,
                    data_sources_json=json.dumps(["bigquery_public"]),
                    created_at=now,
                )
                s_stmt = s_stmt.on_conflict_do_update(
                    index_elements=["entity_key", "label_name", "as_of"],
                    set_={
                        "label_value": label_val,
                        "label_class": label_cls,
                        "features_json": feat_str,
                        "created_at": now,
                    },
                )
                sess.execute(s_stmt)
                samples_saved += 1

    return {
        "file": str(src),
        "rows_read": len(rows),
        "snapshots_saved": snapshots_saved,
        "samples_saved": samples_saved,
        "skipped": skipped,
    }

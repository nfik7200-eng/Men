"""Bounded storage maintenance for BIP's Web Intelligence data and temporary caches.

Usage::

    python -m bip.web_intel.retention            # read-only storage summary
    python -m bip.web_intel.retention --prune    # dry-run prune (reports what would be removed)
    python -m bip.web_intel.retention --prune --apply

Only touches Web Intelligence tables (web_intel_documents, web_intel_document_versions,
web_intel_crawl_runs, web_intel_entities, and the FTS index) plus stale files in the
configured temporary directory / cache directories under the data root. Never touches
wallets, watchlist_entries, wallet_labels, entities, source-tracing links, ML models,
or backups.
"""

from __future__ import annotations

import json
import os
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, bindparam, text

from bip.web_intel.relevance import compact_evidence_excerpt

PROTECTED_TABLES: tuple[str, ...] = (
    "wallets",
    "watchlist_entries",
    "watchlists",
    "wallet_labels",
    "entities",
    "entity_facts",
    "entity_relationships",
    "relationship_evidence",
    "transactions",
    "transfers",
    "ml_models",
)

_WEB_INTEL_TABLES: tuple[str, ...] = (
    "web_intel_sources",
    "web_intel_crawl_runs",
    "web_intel_documents",
    "web_intel_document_versions",
    "web_intel_entities",
)


def _table_exists(conn: Any, name: str) -> bool:
    return (
        conn.execute(
            text("SELECT 1 FROM sqlite_master WHERE type='table' AND name=:n"), {"n": name}
        ).first()
        is not None
    )


def _count(conn: Any, table: str) -> int:
    if not _table_exists(conn, table):
        return 0
    return int(conn.execute(text(f'SELECT count(*) FROM "{table}"')).scalar_one())  # noqa: S608


def _dir_size(path: Path) -> tuple[int, int]:
    total = 0
    files = 0
    if not path.exists():
        return 0, 0
    if path.is_file():
        return path.stat().st_size, 1
    for root, _dirs, names in os.walk(path, followlinks=False):
        for n in names:
            p = Path(root) / n
            try:
                if p.is_symlink():
                    continue
                total += p.stat().st_size
                files += 1
            except OSError:
                continue
    return total, files


def _db_file(engine: Engine) -> Path | None:
    db = engine.url.database
    if not db or db == ":memory:":
        return None
    return Path(db)


def policy_dict(wi: Any) -> dict[str, Any]:
    return {
        "require_relevance": bool(wi.require_relevance),
        "relevance_min_keyword_hits": int(wi.relevance_min_keyword_hits),
        "max_body_text_chars": int(wi.max_body_text_chars),
        "max_text_excerpt_chars": int(wi.max_text_excerpt_chars),
        "max_evidence_excerpt_chars": int(wi.max_evidence_excerpt_chars),
        "max_versions_per_document": int(wi.max_versions_per_document),
        "max_failure_logs_per_run": int(wi.max_failure_logs_per_run),
        "max_failure_message_chars": int(wi.max_failure_message_chars),
        "max_crawl_runs_retained": int(wi.max_crawl_runs_retained),
        "crawl_run_retention_days": int(wi.crawl_run_retention_days),
        "temp_file_retention_days": int(wi.temp_file_retention_days),
    }


def storage_summary(engine: Engine, settings: Any, *, top: int = 15) -> dict[str, Any]:
    """Read-only storage footprint summary (database, tables, data-root directories)."""
    wi = settings.web_intel
    db_path = _db_file(engine)
    db_files: dict[str, int] = {}
    if db_path is not None:
        for suffix in ("", "-wal", "-shm"):
            p = Path(str(db_path) + suffix)
            if p.exists():
                db_files[p.name] = p.stat().st_size

    with engine.connect() as conn:
        page_size = int(conn.execute(text("PRAGMA page_size")).scalar_one())
        page_count = int(conn.execute(text("PRAGMA page_count")).scalar_one())
        freelist = int(conn.execute(text("PRAGMA freelist_count")).scalar_one())
        try:
            sizes = {
                str(r[0]): int(r[1] or 0)
                for r in conn.execute(
                    text("SELECT name, sum(pgsize) FROM dbstat GROUP BY name")
                ).all()
            }
        except Exception:
            sizes = {}
        tables = [
            str(r[0])
            for r in conn.execute(
                text(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                )
            ).all()
        ]
        counts = {t: _count(conn, t) for t in tables}

    protected = {t: counts.get(t) for t in PROTECTED_TABLES if t in counts}
    web_intel = {t: counts.get(t, 0) for t in _WEB_INTEL_TABLES}
    ranked = sorted(
        (
            {"table": t, "rows": counts[t], "bytes": sizes.get(t, 0)}
            for t in tables
            if not t.startswith("web_intel_documents_fts_")
        ),
        key=lambda r: (r["bytes"], r["rows"]),
        reverse=True,
    )[:top]

    data_root = Path(settings.data_root)
    dirs: dict[str, dict[str, int]] = {}
    if data_root.exists():
        for child in sorted(data_root.iterdir()):
            size, files = _dir_size(child)
            dirs[child.name] = {"bytes": size, "files": files}
    root_size, root_files = _dir_size(data_root)

    return {
        "database": {
            "path": str(db_path) if db_path else None,
            "files": db_files,
            "page_size": page_size,
            "page_count": page_count,
            "freelist_pages": freelist,
            "bytes": page_size * page_count,
        },
        "top_tables": ranked,
        "protected_core_rows": protected,
        "web_intel_rows": web_intel,
        "data_root": {
            "path": str(data_root),
            "bytes": root_size,
            "files": root_files,
            "dirs": dirs,
        },
        "retention_policy": policy_dict(wi),
    }


def _is_within(path: Path, parent: Path) -> bool:
    try:
        path.resolve(strict=False).relative_to(parent.resolve(strict=False))
        return True
    except ValueError:
        return False


def _temp_candidates(settings: Any) -> list[Path]:
    data_root = Path(settings.data_root).resolve(strict=False)
    candidates: list[Path] = []
    temp_dir = getattr(settings, "temp_dir", None)
    if temp_dir:
        candidates.append(Path(temp_dir))
    for name in ("tmp", "cache"):
        candidates.append(data_root / name)
    candidates.append(data_root / "operational" / "cache")
    safe: list[Path] = []
    for c in candidates:
        rc = c.resolve(strict=False)
        # Never touch backups, ML models, config, or the operational DB directory itself.
        if rc == data_root or rc.name in {"backups", "models", "ml", "operational", "config"}:
            continue
        if "backups" in rc.parts or "models" in rc.parts:
            continue
        if rc.exists() and rc.is_dir() and not rc.is_symlink() and rc not in safe:
            safe.append(rc)
    return safe


def _parse_dt(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    if isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
    return None


def trim_failure_logs(logs: list[Any], max_logs: int, max_msg: int) -> list[Any]:
    trimmed: list[Any] = []
    for entry in logs[: max(0, max_logs)]:
        if isinstance(entry, dict):
            entry = dict(entry)
            msg = entry.get("message")
            if isinstance(msg, str) and len(msg) > max_msg:
                entry["message"] = msg[:max_msg]
            url = entry.get("url")
            if isinstance(url, str) and len(url) > 2000:
                entry["url"] = url[:2000]
        trimmed.append(entry)
    return trimmed


def prune_storage(
    engine: Engine,
    settings: Any,
    *,
    dry_run: bool = True,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Prune excess Web Intelligence history and stale temporary files.

    dry_run=True (default) reports what would be removed without changing anything.
    """
    wi = settings.web_intel
    now = now or datetime.now(UTC)
    actions: dict[str, dict[str, int]] = {}

    with engine.connect() as conn:
        protected_before = {t: _count(conn, t) for t in PROTECTED_TABLES}

        has_versions = _table_exists(conn, "web_intel_document_versions")
        has_runs = _table_exists(conn, "web_intel_crawl_runs")
        has_docs = _table_exists(conn, "web_intel_documents")

        version_ids: list[int] = []
        version_bytes = 0
        if has_versions:
            rows = conn.execute(
                text(
                    "SELECT id, sz FROM ("
                    "  SELECT id,"
                    "         length(coalesce(text_excerpt,'')) + length(coalesce(diff_summary,''))"
                    "         + length(coalesce(title,'')) AS sz,"
                    "         row_number() OVER (PARTITION BY document_id"
                    "                            ORDER BY version_number DESC) AS rn"
                    "  FROM web_intel_document_versions"
                    ") WHERE rn > :keep"
                ),
                {"keep": int(wi.max_versions_per_document)},
            ).all()
            version_ids = [int(r[0]) for r in rows]
            version_bytes = sum(int(r[1] or 0) for r in rows)

        run_ids: list[int] = []
        run_bytes = 0
        logs_trim: list[tuple[int, str, int]] = []
        if has_runs:
            cols = {
                r[1] for r in conn.execute(text("PRAGMA table_info(web_intel_crawl_runs)")).all()
            }
            size_expr = (
                "length(coalesce(failure_logs_json,'')) + length(coalesce(error_summary,''))"
                if "failure_logs_json" in cols
                else "length(coalesce(error_summary,''))"
            )
            to_delete: dict[int, int] = {}
            rows = conn.execute(
                text(
                    f"SELECT id, status, {size_expr} FROM ("  # noqa: S608
                    "  SELECT *, row_number() OVER (ORDER BY started_at DESC, id DESC) AS rn"
                    "  FROM web_intel_crawl_runs"
                    ") WHERE rn > :keep"
                ),
                {"keep": int(wi.max_crawl_runs_retained)},
            ).all()
            for rid, status, sz in rows:
                if status != "running":
                    to_delete[int(rid)] = int(sz or 0)
            cutoff = now - timedelta(days=int(wi.crawl_run_retention_days))
            for rid, started, status, sz in conn.execute(
                text(f"SELECT id, started_at, status, {size_expr} FROM web_intel_crawl_runs")  # noqa: S608
            ).all():
                if status == "running":
                    continue
                started_dt = _parse_dt(started)
                if started_dt is not None and started_dt < cutoff:
                    to_delete[int(rid)] = int(sz or 0)
            run_ids = sorted(to_delete)
            run_bytes = sum(to_delete.values())

            if "failure_logs_json" in cols:
                max_logs = int(wi.max_failure_logs_per_run)
                max_msg = int(wi.max_failure_message_chars)
                for rid, blob in conn.execute(
                    text(
                        "SELECT id, failure_logs_json FROM web_intel_crawl_runs "
                        "WHERE failure_logs_json IS NOT NULL"
                    )
                ).all():
                    if int(rid) in to_delete:
                        continue
                    try:
                        logs = json.loads(blob)
                    except Exception:
                        continue
                    if not isinstance(logs, list):
                        continue
                    trimmed = trim_failure_logs(logs, max_logs, max_msg)
                    new_blob = json.dumps(trimmed)
                    if len(logs) > max_logs or len(new_blob) < len(blob):
                        logs_trim.append((int(rid), new_blob, len(blob) - len(new_blob)))

        oversized_docs: list[tuple[int, str, str]] = []
        doc_bytes = 0
        if has_docs:
            max_body = int(wi.max_body_text_chars)
            max_ev = int(wi.max_evidence_excerpt_chars)
            for did, body, ev in conn.execute(
                text("SELECT id, text_content, raw_evidence_excerpt FROM web_intel_documents")
            ).all():
                body = body or ""
                ev = ev or ""
                new_body = body[:max_body]
                new_ev = (
                    compact_evidence_excerpt(ev, "", max_ev) if ("<" in ev and ">" in ev) else ev
                )
                new_ev = new_ev[:max_ev]
                if new_body != body or new_ev != ev:
                    oversized_docs.append((int(did), new_body, new_ev))
                    doc_bytes += (len(body) - len(new_body)) + (len(ev) - len(new_ev))

        placeholder_ids: list[int] = []
        placeholder_bytes = 0
        if has_docs:
            # Empty placeholder documents written by older crawls for blocked/failed fetches
            # (non-ok access status and no stored text). Never matches real documents.
            for did, sz in conn.execute(
                text(
                    "SELECT id, length(coalesce(title,'')) + length(coalesce(description,''))"
                    " + length(coalesce(raw_evidence_excerpt,''))"
                    " + length(coalesce(metadata_json,''))"
                    " FROM web_intel_documents"
                    " WHERE access_status != 'ok' AND length(trim(coalesce(text_content,''))) = 0"
                )
            ).all():
                placeholder_ids.append(int(did))
                placeholder_bytes += int(sz or 0)

        oversized_versions: list[tuple[int, str]] = []
        ver_trim_bytes = 0
        if has_versions:
            max_ex = int(wi.max_text_excerpt_chars)
            vset = set(version_ids)
            for vid, ex in conn.execute(
                text(
                    "SELECT id, text_excerpt FROM web_intel_document_versions "
                    "WHERE length(text_excerpt) > :m"
                ),
                {"m": max_ex},
            ).all():
                if int(vid) in vset:
                    continue
                oversized_versions.append((int(vid), (ex or "")[:max_ex]))
                ver_trim_bytes += len(ex or "") - max_ex

    temp_files: list[tuple[Path, int]] = []
    temp_dirs = _temp_candidates(settings)
    cutoff_ts = time.time() - int(wi.temp_file_retention_days) * 86400
    db_path = _db_file(engine)
    for d in temp_dirs:
        for root, _dirs, names in os.walk(d, followlinks=False):
            for n in names:
                p = Path(root) / n
                try:
                    if p.is_symlink() or not p.is_file():
                        continue
                    if db_path is not None and p.resolve(strict=False) == db_path.resolve(
                        strict=False
                    ):
                        continue
                    st = p.stat()
                    if st.st_mtime < cutoff_ts:
                        temp_files.append((p, st.st_size))
                except OSError:
                    continue

    actions["document_versions_excess"] = {"rows": len(version_ids), "bytes": version_bytes}
    actions["crawl_runs_expired"] = {"rows": len(run_ids), "bytes": run_bytes}
    actions["failure_logs_trimmed"] = {
        "rows": len(logs_trim),
        "bytes": sum(max(0, t[2]) for t in logs_trim),
    }
    actions["documents_compacted"] = {"rows": len(oversized_docs), "bytes": max(0, doc_bytes)}
    actions["version_excerpts_compacted"] = {
        "rows": len(oversized_versions),
        "bytes": max(0, ver_trim_bytes),
    }
    actions["placeholder_documents_removed"] = {
        "rows": len(placeholder_ids),
        "bytes": placeholder_bytes,
    }
    actions["temp_files_expired"] = {
        "rows": len(temp_files),
        "bytes": sum(sz for _p, sz in temp_files),
    }

    if not dry_run:
        with engine.begin() as conn:
            if version_ids:
                conn.execute(
                    text("DELETE FROM web_intel_document_versions WHERE id IN :ids").bindparams(
                        bindparam("ids", expanding=True)
                    ),
                    {"ids": version_ids},
                )
            if run_ids:
                conn.execute(
                    text("DELETE FROM web_intel_crawl_runs WHERE id IN :ids").bindparams(
                        bindparam("ids", expanding=True)
                    ),
                    {"ids": run_ids},
                )
            for rid, blob, _saved in logs_trim:
                conn.execute(
                    text("UPDATE web_intel_crawl_runs SET failure_logs_json=:b WHERE id=:id"),
                    {"b": blob, "id": rid},
                )
            for did, body, ev in oversized_docs:
                conn.execute(
                    text(
                        "UPDATE web_intel_documents SET text_content=:b, raw_evidence_excerpt=:e "
                        "WHERE id=:id"
                    ),
                    {"b": body, "e": ev, "id": did},
                )
                try:
                    conn.execute(
                        text(
                            "UPDATE web_intel_documents_fts SET text_content=:b"
                            " WHERE document_id=:id"
                        ),
                        {"b": body[:20_000], "id": did},
                    )
                except Exception:
                    pass
            if placeholder_ids:
                ph = {"ids": placeholder_ids}
                if has_versions:
                    conn.execute(
                        text(
                            "DELETE FROM web_intel_document_versions WHERE document_id IN :ids"
                        ).bindparams(bindparam("ids", expanding=True)),
                        ph,
                    )
                if _table_exists(conn, "web_intel_entities"):
                    conn.execute(
                        text("DELETE FROM web_intel_entities WHERE document_id IN :ids").bindparams(
                            bindparam("ids", expanding=True)
                        ),
                        ph,
                    )
                try:
                    conn.execute(
                        text(
                            "DELETE FROM web_intel_documents_fts WHERE document_id IN :ids"
                        ).bindparams(bindparam("ids", expanding=True)),
                        ph,
                    )
                except Exception:
                    pass
                conn.execute(
                    text("DELETE FROM web_intel_documents WHERE id IN :ids").bindparams(
                        bindparam("ids", expanding=True)
                    ),
                    ph,
                )
            for vid, ex in oversized_versions:
                conn.execute(
                    text("UPDATE web_intel_document_versions SET text_excerpt=:e WHERE id=:id"),
                    {"e": ex, "id": vid},
                )
        for p, _sz in temp_files:
            try:
                if any(_is_within(p, d) for d in temp_dirs) and not p.is_symlink():
                    p.unlink()
            except OSError:
                continue

    with engine.connect() as conn:
        protected_after = {t: _count(conn, t) for t in PROTECTED_TABLES}

    return {
        "dry_run": dry_run,
        "generated_at": now.isoformat(),
        "actions": actions,
        "rows_affected": sum(a["rows"] for a in actions.values()),
        "bytes_reclaimable": sum(a["bytes"] for a in actions.values()),
        "temp_dirs_scanned": [str(d) for d in temp_dirs],
        "protected_core_rows_before": protected_before,
        "protected_core_rows_after": protected_after,
        "protected_core_unchanged": protected_before == protected_after,
        "retention_policy": policy_dict(wi),
        "note": (
            "Deleted SQLite rows free pages for reuse (freelist); the DB file shrinks only after "
            "VACUUM, which this helper never runs automatically."
        ),
    }


def main(argv: list[str] | None = None) -> int:
    import argparse

    from bip.config import load_settings
    from bip.db.engine import create_db_engine

    parser = argparse.ArgumentParser(description="BIP storage summary / bounded prune helper")
    parser.add_argument("--prune", action="store_true", help="plan (or apply) pruning")
    parser.add_argument("--apply", action="store_true", help="actually delete (default is dry-run)")
    args = parser.parse_args(argv)

    settings = load_settings()
    engine = create_db_engine(settings)
    try:
        out = (
            prune_storage(engine, settings, dry_run=not args.apply)
            if args.prune
            else storage_summary(engine, settings)
        )
        print(json.dumps(out, indent=2, default=str))
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

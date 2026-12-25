"""WebIntelService: end-to-end orchestration for BIP's Web Intelligence Scraper subsystem."""

from __future__ import annotations

import difflib
import hashlib
import json
import threading
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from sqlalchemy import Engine, and_, delete, desc, insert, select, text, update

from bip.config.settings import Environment, Settings
from bip.contracts.blockchain import is_evm_chain
from bip.db import schema
from bip.db.repository import Repository
from bip.research.llm import LLMProvider
from bip.web_intel.ai_enricher import enrich_document
from bip.web_intel.claims import (
    EXTRACTOR_VERSION,
    claims_table_exists,
    derive_claims,
    ensure_claims_table,
    source_reliability,
    store_claims,
)
from bip.web_intel.compliance import (
    canonicalize_url,
    detect_access_restriction,
    validate_scrape_url,
)
from bip.web_intel.correlator import correlate_entity
from bip.web_intel.crawler import execute_crawl
from bip.web_intel.extractors import (
    extract_claim_subjects,
    extract_crypto_entities,
    extract_html,
    extract_link_entities,
    refine_solana_entity_types,
)
from bip.web_intel.registry import seed_default_sources, serialize_source_row
from bip.web_intel.relevance import (
    assess_relevance,
    compact_evidence_excerpt,
    normalize_watch_terms,
)
from bip.web_intel.retention import trim_failure_logs

# In-process per-source crawl locks (source_key -> lock). Cross-process / cross-worker
# overlap is additionally guarded by the DB check for an active status='running' run.
_SOURCE_CRAWL_LOCKS: dict[str, threading.Lock] = {}
_SOURCE_CRAWL_LOCKS_GUARD = threading.Lock()
STALE_RUNNING_RUN_MINUTES = 10


def _source_crawl_lock(source_key: str) -> threading.Lock:
    with _SOURCE_CRAWL_LOCKS_GUARD:
        lock = _SOURCE_CRAWL_LOCKS.get(source_key)
        if lock is None:
            lock = threading.Lock()
            _SOURCE_CRAWL_LOCKS[source_key] = lock
        return lock


def _sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8", errors="ignore")).hexdigest()


def _diff_summary(old_text: str, new_text: str) -> str:
    old_lines = [ln.strip() for ln in (old_text or "").splitlines() if ln.strip()]
    new_lines = [ln.strip() for ln in (new_text or "").splitlines() if ln.strip()]
    if not old_lines and not new_lines:
        return "content metadata updated"
    diff = list(difflib.unified_diff(old_lines, new_lines, lineterm="", n=1))
    added = sum(1 for ln in diff if ln.startswith("+") and not ln.startswith("+++"))
    removed = sum(1 for ln in diff if ln.startswith("-") and not ln.startswith("---"))
    preview = " | ".join(ln for ln in diff[2:8] if ln.startswith(("+", "-")))[:400]
    return (
        f"+{added}/-{removed} lines; {preview}" if preview else f"+{added}/-{removed} lines changed"
    )


class WebIntelService:
    """Manages source registry, bounded crawling, deduplication, change tracking,
    entity extraction, correlation, AI summarization, and searchable historical records."""

    def __init__(
        self,
        repo: Repository,
        settings: Settings,
        *,
        llm_provider: LLMProvider | None = None,
        allow_private_hosts: bool | None = None,
    ) -> None:
        self._repo = repo
        self._engine: Engine = repo.engine
        self._settings = settings
        self._wi = settings.web_intel
        self._llm = llm_provider
        self._failure_col_checked = False
        self._allow_private = (
            allow_private_hosts
            if allow_private_hosts is not None
            else (settings.env == Environment.TEST)
        )

    def _ensure_failure_logs_column(self) -> None:
        if self._failure_col_checked:
            return
        with self._engine.begin() as conn:
            cols = {
                row[1]
                for row in conn.execute(text("PRAGMA table_info(web_intel_crawl_runs)")).all()
            }
            if "failure_logs_json" not in cols:
                conn.execute(
                    text("ALTER TABLE web_intel_crawl_runs ADD COLUMN failure_logs_json TEXT")
                )
        self._failure_col_checked = True

    # ------------------------------------------------------------- relevance & retention

    def _load_watch_terms(self) -> tuple[str, ...]:
        """Read-only load of watchlist names/notes and non-generic wallet label terms."""
        terms: list[str | None] = []
        try:
            with self._engine.connect() as conn:
                for row in conn.execute(
                    text("SELECT name, description FROM watchlists LIMIT 500")
                ).all():
                    terms.extend([row[0], row[1]])
                for row in conn.execute(
                    text("SELECT note FROM watchlist_entries WHERE note IS NOT NULL LIMIT 2000")
                ).all():
                    terms.append(row[0])
                for row in conn.execute(
                    text(
                        "SELECT DISTINCT label FROM wallet_labels "
                        "WHERE label IS NOT NULL AND dimension != 'account_type' LIMIT 2000"
                    )
                ).all():
                    terms.append(row[0])
        except Exception:
            return ()
        return normalize_watch_terms(terms)

    def _prune_document_versions(self, conn: Any, doc_id: int) -> int:
        """Keep only the newest max_versions_per_document versions for a document."""
        keep = int(self._wi.max_versions_per_document)
        v = schema.web_intel_document_versions
        ids = [
            int(r[0])
            for r in conn.execute(
                select(v.c.id)
                .where(v.c.document_id == doc_id)
                .order_by(desc(v.c.version_number))
                .offset(keep)
            ).all()
        ]
        if ids:
            conn.execute(delete(v).where(v.c.id.in_(ids)))
        return len(ids)

    def enforce_run_retention(self, conn: Any, *, now: datetime | None = None) -> int:
        """Delete finished crawl runs beyond the count cap or older than the day window."""
        now = now or datetime.now(UTC)
        r = schema.web_intel_crawl_runs
        keep = int(self._wi.max_crawl_runs_retained)
        cutoff = now - timedelta(days=int(self._wi.crawl_run_retention_days))
        rows = conn.execute(
            select(r.c.id, r.c.started_at, r.c.status).order_by(desc(r.c.started_at), desc(r.c.id))
        ).all()
        doomed: set[int] = set()
        for idx, row in enumerate(rows):
            if row.status == "running":
                continue
            if idx >= keep:
                doomed.add(int(row.id))
                continue
            started = row.started_at
            if started is not None:
                if started.tzinfo is None:
                    started = started.replace(tzinfo=UTC)
                if started < cutoff:
                    doomed.add(int(row.id))
        if doomed:
            conn.execute(delete(r).where(r.c.id.in_(sorted(doomed))))
        return len(doomed)

    # ------------------------------------------------------------- source registry

    def seed_defaults(self) -> int:
        return seed_default_sources(self._engine)

    def list_sources(self, *, enabled_only: bool = False) -> list[dict[str, Any]]:
        self.seed_defaults()
        stmt = select(schema.web_intel_sources).order_by(schema.web_intel_sources.c.source_key)
        if enabled_only:
            stmt = stmt.where(schema.web_intel_sources.c.enabled.is_(True))
        with self._engine.connect() as conn:
            rows = conn.execute(stmt).all()
        return [serialize_source_row(r) for r in rows]

    def get_source(self, source_key: str) -> dict[str, Any] | None:
        with self._engine.connect() as conn:
            row = conn.execute(
                select(schema.web_intel_sources).where(
                    schema.web_intel_sources.c.source_key == source_key
                )
            ).first()
        return serialize_source_row(row) if row is not None else None

    def upsert_source(self, payload: dict[str, Any]) -> dict[str, Any]:
        validate_scrape_url(str(payload["base_url"]), allow_private_hosts=self._allow_private)
        for url_field in ("seed_urls", "feed_urls", "sitemap_urls"):
            for u in payload.get(url_field) or []:
                validate_scrape_url(str(u), allow_private_hosts=self._allow_private)

        now = datetime.now(UTC)
        source_key = str(payload["source_key"]).strip()
        values = {
            "name": str(payload["name"]).strip(),
            "category": str(payload.get("category", "general")),
            "base_url": str(payload["base_url"]).strip(),
            "seed_urls_json": json.dumps(list(payload.get("seed_urls") or [])),
            "feed_urls_json": json.dumps(list(payload.get("feed_urls") or [])),
            "sitemap_urls_json": json.dumps(list(payload.get("sitemap_urls") or [])),
            "allowed_domains_json": json.dumps(list(payload.get("allowed_domains") or [])),
            "allow_patterns_json": json.dumps(list(payload.get("allow_patterns") or [])),
            "deny_patterns_json": json.dumps(list(payload.get("deny_patterns") or [])),
            "selectors_json": json.dumps(dict(payload.get("selectors") or {})),
            "render_mode": str(payload.get("render_mode", self._wi.default_engine)),
            "respect_robots_txt": bool(payload.get("respect_robots_txt", True)),
            "rate_limit_rps": float(payload.get("rate_limit_rps", self._wi.default_rate_limit_rps)),
            "max_depth": int(payload.get("max_depth", self._wi.default_max_depth)),
            "request_budget": int(payload.get("request_budget", self._wi.default_request_budget)),
            "schedule_minutes": int(payload.get("schedule_minutes", 360)),
            "enabled": bool(payload.get("enabled", False)),
            "updated_at": now,
        }
        with self._engine.begin() as conn:
            existing = conn.execute(
                select(schema.web_intel_sources.c.id).where(
                    schema.web_intel_sources.c.source_key == source_key
                )
            ).first()
            if existing is None:
                conn.execute(
                    insert(schema.web_intel_sources).values(
                        source_key=source_key,
                        last_crawled_at=None,
                        created_at=now,
                        **values,
                    )
                )
            else:
                conn.execute(
                    update(schema.web_intel_sources)
                    .where(schema.web_intel_sources.c.id == existing.id)
                    .values(**values)
                )
        res = self.get_source(source_key)
        assert res is not None  # noqa: S101
        return res

    def patch_source(self, source_key: str, patch: dict[str, Any]) -> dict[str, Any] | None:
        existing = self.get_source(source_key)
        if existing is None:
            return None
        merged = dict(existing)
        for k, v in patch.items():
            if v is not None:
                merged[k] = v
        return self.upsert_source(merged)

    # ------------------------------------------------------------- crawling & ingestion

    def _sync_fts(
        self,
        conn: Any,
        *,
        document_id: int,
        title: str | None,
        description: str | None,
        text_content: str,
        ai_summary: str | None,
    ) -> None:
        try:
            conn.execute(
                text("DELETE FROM web_intel_documents_fts WHERE document_id = :doc_id"),
                {"doc_id": document_id},
            )
            conn.execute(
                text(
                    "INSERT INTO web_intel_documents_fts(document_id, title, description, text_content, ai_summary) "
                    "VALUES (:doc_id, :title, :description, :text_content, :ai_summary)"
                ),
                {
                    "doc_id": document_id,
                    "title": title or "",
                    "description": description or "",
                    "text_content": (text_content or "")[:20_000],
                    "ai_summary": ai_summary or "",
                },
            )
        except Exception:
            pass

    @staticmethod
    def _skipped_result(
        source_key: str, source: dict[str, Any], *, reason: str, active_run_id: int | None
    ) -> dict[str, Any]:
        return {
            "run_id": None,
            "source_key": source_key,
            "engine": str(source.get("render_mode") or ""),
            "status": "skipped_already_running",
            "skip_reason": reason,
            "active_run_id": active_run_id,
            "pages_fetched": 0,
            "pages_unchanged": 0,
            "pages_changed": 0,
            "pages_blocked": 0,
            "entities_extracted": 0,
            "notes": [f"skipped_already_running:{reason}"],
            "pages_skipped_irrelevant": 0,
            "failure_count": 0,
            "failure_logs": [],
            "failure_logs_truncated": False,
            "started_at": None,
            "finished_at": None,
        }

    def _claim_run(
        self,
        source: dict[str, Any],
        requested_engine: str,
        started_at: datetime,
    ) -> tuple[int | None, int | None]:
        """Atomically insert a 'running' run unless this source already has an active one.

        Returns (run_id, None) on success or (None, active_run_id) when another crawl of the
        same source is still running. Runs left 'running' for more than
        STALE_RUNNING_RUN_MINUTES (e.g. after a crash) are marked failed so they never
        deadlock the source forever.
        """
        runs = schema.web_intel_crawl_runs
        stale_before = started_at - timedelta(minutes=STALE_RUNNING_RUN_MINUTES)
        with self._engine.connect() as conn:
            conn.exec_driver_sql("BEGIN IMMEDIATE")
            try:
                active_id: int | None = None
                for row in conn.execute(
                    select(runs.c.id, runs.c.started_at).where(
                        runs.c.source_id == int(source["id"]), runs.c.status == "running"
                    )
                ).all():
                    started = row.started_at
                    if isinstance(started, str):
                        try:
                            started = datetime.fromisoformat(started)
                        except ValueError:
                            started = None
                    if started is not None and started.tzinfo is None:
                        started = started.replace(tzinfo=UTC)
                    if started is None or started < stale_before:
                        conn.execute(
                            update(runs)
                            .where(runs.c.id == row.id)
                            .values(
                                status="failed",
                                error_summary="stale_running_run_marked_failed",
                                finished_at=started_at,
                            )
                        )
                        continue
                    active_id = int(row.id)
                if active_id is not None:
                    conn.commit()
                    return None, active_id
                run_id = int(
                    conn.execute(
                        insert(runs)
                        .values(
                            source_id=int(source["id"]),
                            engine=requested_engine,
                            status="running",
                            pages_fetched=0,
                            pages_unchanged=0,
                            pages_changed=0,
                            pages_blocked=0,
                            entities_extracted=0,
                            error_summary=None,
                            failure_logs_json="[]",
                            started_at=started_at,
                            finished_at=None,
                        )
                        .returning(runs.c.id)
                    ).scalar_one()
                )
                conn.commit()
                return run_id, None
            except Exception:
                conn.rollback()
                raise

    def crawl_source(
        self,
        source_key: str,
        *,
        engine_override: str | None = None,
        request_budget_override: int | None = None,
    ) -> dict[str, Any]:
        """Crawl one source, skipping cleanly if the same source is already being crawled."""
        self._ensure_failure_logs_column()
        source = self.get_source(source_key)
        if source is None:
            raise KeyError(f"unknown web_intel source: {source_key}")
        lock = _source_crawl_lock(source_key)
        if not lock.acquire(blocking=False):
            return self._skipped_result(
                source_key, source, reason="in_process_lock_held", active_run_id=None
            )
        try:
            return self._crawl_source_locked(
                source_key,
                source,
                engine_override=engine_override,
                request_budget_override=request_budget_override,
            )
        finally:
            lock.release()

    def _crawl_source_locked(
        self,
        source_key: str,
        source: dict[str, Any],
        *,
        engine_override: str | None = None,
        request_budget_override: int | None = None,
    ) -> dict[str, Any]:

        crawl_cfg = dict(source)
        if request_budget_override is not None:
            crawl_cfg["request_budget"] = max(1, min(int(request_budget_override), 200))

        requested_engine = engine_override or str(crawl_cfg["render_mode"])
        started_at = datetime.now(UTC)

        claimed_run_id, active_run_id = self._claim_run(source, requested_engine, started_at)
        if claimed_run_id is None:
            return self._skipped_result(
                source_key,
                source,
                reason="active_running_run_in_db",
                active_run_id=active_run_id,
            )
        run_id = claimed_run_id

        pages_fetched = 0
        pages_unchanged = 0
        pages_changed = 0
        pages_blocked = 0
        entities_extracted = 0
        pages_skipped_irrelevant = 0
        watch_terms = self._load_watch_terms() if self._wi.require_relevance else ()
        notes: list[str] = []
        failure_logs: list[dict[str, Any]] = []
        seen_canonical_in_run: set[str] = set()
        pages_duplicate_in_run = 0
        claims_inserted = 0
        claims_superseded = 0
        claims_backfilled_documents = 0

        try:
            exec_res = execute_crawl(
                crawl_cfg,
                self._wi,
                engine_override=requested_engine,
                allow_private_hosts=self._allow_private,
            )
            notes.extend(exec_res.notes)
            engine_used = exec_res.engine_used

            feed_fallbacks = 0
            for item in exec_res.items:
                raw_url = str(item.get("url") or "").strip()
                if not raw_url:
                    continue
                # A feed entry's article page failed (HTTP error, 5xx, robots refusal of the
                # article URL...). If the feed itself supplied text for that entry, keep that
                # text as a feed-entry document instead of losing the entry entirely.
                # Entries already known (stored article or earlier fallback) are not duplicated.
                if (
                    item.get("source_kind") == "feed_item"
                    and isinstance(item.get("feed_meta"), dict)
                    and cast(dict[str, Any], item["feed_meta"]).get("title")
                    and (
                        item.get("access_override")
                        or detect_access_restriction(
                            item.get("http_status"),
                            item.get("headers") or {},
                            str(item.get("body") or ""),
                        ).access_status
                        != "ok"
                    )
                ):
                    fallback = self._feed_fallback_item(item, source)
                    if fallback is not None:
                        item = fallback
                        raw_url = str(item["url"])
                        feed_fallbacks += 1
                canon = canonicalize_url(str(item.get("canonical_url") or raw_url))
                http_status = item.get("http_status")
                ctype = item.get("content_type")
                body = str(item.get("body") or "")
                headers = item.get("headers") or {}
                access_override = item.get("access_override")

                if access_override:
                    access_status = str(access_override)
                    access_reason = str(item.get("error") or access_override)
                else:
                    chk = detect_access_restriction(http_status, headers, body)
                    access_status = chk.access_status
                    access_reason = chk.reason

                now = datetime.now(UTC)

                if access_status != "ok":
                    pages_blocked += 1
                    failure_logs.append(
                        {
                            "timestamp": now.isoformat(),
                            "url": raw_url,
                            "error_type": access_status,
                            "http_status": http_status,
                            "attempts": int(item.get("attempts") or 1),
                            "message": str(access_reason or item.get("error") or access_status),
                        }
                    )
                    # Blocked/failed fetches are recorded only in the crawl run (counts +
                    # failure_logs_json); never persisted as empty placeholder documents.
                    continue

                if canon in seen_canonical_in_run:
                    # Two fetched URLs (e.g. redirects or feed/link variants) resolved to the same
                    # canonical document in one run. Previously the second INSERT raised
                    # UNIQUE constraint failed: web_intel_documents.canonical_url.
                    pages_duplicate_in_run += 1
                    continue
                seen_canonical_in_run.add(canon)

                pages_fetched += 1
                extracted = extract_html(body, raw_url, selectors=source.get("selectors") or {})
                feed_meta = item.get("feed_meta") or {}
                title: str | None = extracted.title or cast(dict[str, Any], feed_meta).get("title")
                description = extracted.description or feed_meta.get("summary")
                author = extracted.author or feed_meta.get("author")
                published_at = extracted.published_at or feed_meta.get("published_at")
                text_content = extracted.text_content
                content_hash = _sha256_text(f"{title or ''}\n{text_content}")

                gate_entities = extract_crypto_entities(text_content, extracted.tables)
                if self._wi.require_relevance:
                    correlated = False
                    if gate_entities:
                        with self._engine.connect() as conn:
                            for ent in gate_entities:
                                c = correlate_entity(
                                    conn,
                                    chain=ent.chain,
                                    entity_type=ent.entity_type,
                                    normalized_value=ent.normalized_value,
                                )
                                if (
                                    c.correlated_wallet_id is not None
                                    or c.correlated_entity_id is not None
                                    or c.on_watchlist
                                ):
                                    correlated = True
                                    break
                    decision = assess_relevance(
                        title=title,
                        description=description,
                        text=text_content,
                        entities=gate_entities,
                        correlated=correlated,
                        watch_terms=watch_terms,
                        min_keyword_hits=int(self._wi.relevance_min_keyword_hits),
                    )
                    if not decision.relevant:
                        pages_skipped_irrelevant += 1
                        continue

                stored_text = text_content[: int(self._wi.max_body_text_chars)]
                stored_links = list(extracted.links)[: int(self._wi.max_links_stored)]
                evidence_excerpt = compact_evidence_excerpt(
                    body, text_content, int(self._wi.max_evidence_excerpt_chars)
                )

                with self._engine.begin() as conn:
                    existing_doc = conn.execute(
                        select(schema.web_intel_documents).where(
                            schema.web_intel_documents.c.canonical_url == canon
                        )
                    ).first()

                    if existing_doc is not None and existing_doc.content_hash == content_hash:
                        pages_unchanged += 1
                        conn.execute(
                            update(schema.web_intel_documents)
                            .where(schema.web_intel_documents.c.id == existing_doc.id)
                            .values(
                                http_status=http_status,
                                access_status="ok",
                                last_fetched_at=now,
                            )
                        )
                        if self._claims_need_backfill(conn, int(existing_doc.id), content_hash):
                            res = self._derive_and_store_claims(
                                conn,
                                doc_id=int(existing_doc.id),
                                source=source,
                                source_url=raw_url,
                                content_hash=content_hash,
                                fetched_at=now,
                                title=existing_doc.title,
                                text_content=existing_doc.text_content,
                                entities=None,
                                links=json.loads(existing_doc.links_json or "[]"),
                                tables=json.loads(existing_doc.tables_json or "[]"),
                            )
                            claims_inserted += res["inserted"]
                            claims_backfilled_documents += 1
                        else:
                            self._touch_claims(conn, int(existing_doc.id), now)
                        continue

                    # New document or content changed
                    entities = extract_crypto_entities(text_content, extracted.tables)
                    ai_res = enrich_document(
                        title=title,
                        text=text_content,
                        existing_entities=entities,
                        llm_provider=self._llm,
                        enabled=self._wi.ai_enrichment_enabled,
                        timeout_s=self._wi.ai_timeout_s,
                    )
                    # Merge any AI-extracted extra entities (still unverified)
                    existing_keys = {(e.entity_type, e.normalized_value) for e in entities}
                    for extra in ai_res.extra_entities:
                        if (extra.entity_type, extra.normalized_value) not in existing_keys:
                            entities.append(extra)
                            existing_keys.add((extra.entity_type, extra.normalized_value))

                    if existing_doc is None:
                        version_num = 1
                        diff_text = "initial capture"
                        doc_id = int(
                            conn.execute(
                                insert(schema.web_intel_documents)
                                .values(
                                    source_id=int(source["id"]),
                                    url=raw_url,
                                    canonical_url=canon,
                                    content_type=ctype,
                                    http_status=http_status,
                                    access_status="ok",
                                    title=title,
                                    description=description,
                                    author=author,
                                    published_at=published_at,
                                    text_content=stored_text,
                                    metadata_json=json.dumps(extracted.metadata),
                                    links_json=json.dumps(stored_links),
                                    tables_json=json.dumps(extracted.tables),
                                    raw_evidence_excerpt=evidence_excerpt,
                                    content_hash=content_hash,
                                    version_count=1,
                                    ai_summary=ai_res.summary,
                                    ai_provider=ai_res.provider,
                                    first_seen_at=now,
                                    last_fetched_at=now,
                                    last_changed_at=now,
                                )
                                .returning(schema.web_intel_documents.c.id)
                            ).scalar_one()
                        )
                    else:
                        pages_changed += 1
                        doc_id = int(existing_doc.id)
                        version_num = int(existing_doc.version_count) + 1
                        diff_text = _diff_summary(existing_doc.text_content, text_content)
                        conn.execute(
                            update(schema.web_intel_documents)
                            .where(schema.web_intel_documents.c.id == doc_id)
                            .values(
                                url=raw_url,
                                content_type=ctype,
                                http_status=http_status,
                                access_status="ok",
                                title=title,
                                description=description,
                                author=author,
                                published_at=published_at,
                                text_content=stored_text,
                                metadata_json=json.dumps(extracted.metadata),
                                links_json=json.dumps(stored_links),
                                tables_json=json.dumps(extracted.tables),
                                raw_evidence_excerpt=evidence_excerpt,
                                content_hash=content_hash,
                                version_count=version_num,
                                ai_summary=ai_res.summary,
                                ai_provider=ai_res.provider,
                                last_fetched_at=now,
                                last_changed_at=now,
                            )
                        )

                    conn.execute(
                        insert(schema.web_intel_document_versions).values(
                            document_id=doc_id,
                            crawl_run_id=run_id,
                            version_number=version_num,
                            content_hash=content_hash,
                            title=title,
                            text_excerpt=stored_text[: int(self._wi.max_text_excerpt_chars)],
                            diff_summary=diff_text,
                            captured_at=now,
                        )
                    )
                    self._prune_document_versions(conn, doc_id)

                    self._sync_fts(
                        conn,
                        document_id=doc_id,
                        title=title,
                        description=description,
                        text_content=stored_text,
                        ai_summary=ai_res.summary,
                    )

                    # Upsert extracted entities with correlation against BIP Ethereum/Solana tables
                    for ent in entities:
                        corr = correlate_entity(
                            conn,
                            chain=ent.chain,
                            entity_type=ent.entity_type,
                            normalized_value=ent.normalized_value,
                        )
                        existing_ent = conn.execute(
                            select(schema.web_intel_entities.c.id).where(
                                schema.web_intel_entities.c.document_id == doc_id,
                                schema.web_intel_entities.c.entity_type == ent.entity_type,
                                schema.web_intel_entities.c.normalized_value
                                == ent.normalized_value,
                            )
                        ).first()
                        if existing_ent is None:
                            conn.execute(
                                insert(schema.web_intel_entities).values(
                                    document_id=doc_id,
                                    entity_type=ent.entity_type,
                                    chain=ent.chain,
                                    value=ent.value,
                                    normalized_value=ent.normalized_value,
                                    context_snippet=ent.context_snippet[:500],
                                    extraction_method=ent.extraction_method,
                                    confidence=float(ent.confidence),
                                    verification_status="unverified",
                                    correlated_wallet_id=corr.correlated_wallet_id,
                                    correlated_entity_id=corr.correlated_entity_id,
                                    on_watchlist=corr.on_watchlist,
                                    corroboration_notes=corr.corroboration_notes,
                                    created_at=now,
                                )
                            )
                            entities_extracted += 1
                        else:
                            conn.execute(
                                update(schema.web_intel_entities)
                                .where(schema.web_intel_entities.c.id == existing_ent.id)
                                .values(
                                    correlated_wallet_id=corr.correlated_wallet_id,
                                    correlated_entity_id=corr.correlated_entity_id,
                                    on_watchlist=corr.on_watchlist,
                                    corroboration_notes=corr.corroboration_notes,
                                )
                            )

                    # Entities no longer present in the changed content are removed so the
                    # document's entity list reflects the current version.
                    if existing_doc is not None:
                        current = {(e.entity_type, e.normalized_value) for e in entities}
                        stale_ids = [
                            int(r.id)
                            for r in conn.execute(
                                select(
                                    schema.web_intel_entities.c.id,
                                    schema.web_intel_entities.c.entity_type,
                                    schema.web_intel_entities.c.normalized_value,
                                ).where(schema.web_intel_entities.c.document_id == doc_id)
                            ).all()
                            if (r.entity_type, r.normalized_value) not in current
                        ]
                        if stale_ids:
                            conn.execute(
                                delete(schema.web_intel_entities).where(
                                    schema.web_intel_entities.c.id.in_(stale_ids)
                                )
                            )

                    res = self._derive_and_store_claims(
                        conn,
                        doc_id=doc_id,
                        source=source,
                        source_url=raw_url,
                        content_hash=content_hash,
                        fetched_at=now,
                        title=title,
                        text_content=text_content,
                        entities=entities,
                        links=list(extracted.links),
                        tables=extracted.tables,
                    )
                    claims_inserted += res["inserted"]
                    claims_superseded += res["superseded"]

            final_status = "completed"
            if pages_fetched == 0 and pages_blocked > 0:
                final_status = "blocked"
            elif pages_blocked > 0 and pages_fetched > 0:
                final_status = "partial"

            finished_at = datetime.now(UTC)
            stored_failure_logs = trim_failure_logs(
                failure_logs,
                int(self._wi.max_failure_logs_per_run),
                int(self._wi.max_failure_message_chars),
            )
            if pages_skipped_irrelevant:
                notes.append(f"relevance_skipped:{pages_skipped_irrelevant}")
            if pages_duplicate_in_run:
                notes.append(f"duplicate_canonical_in_run:{pages_duplicate_in_run}")
            if feed_fallbacks:
                notes.append(f"feed_content_fallback:{feed_fallbacks}")
            if claims_inserted or claims_superseded or claims_backfilled_documents:
                notes.append(
                    f"external_claims_inserted:{claims_inserted}"
                    f"|superseded:{claims_superseded}"
                    f"|backfilled_docs:{claims_backfilled_documents}"
                )
            with self._engine.begin() as conn:
                conn.execute(
                    update(schema.web_intel_crawl_runs)
                    .where(schema.web_intel_crawl_runs.c.id == run_id)
                    .values(
                        engine=engine_used,
                        status=final_status,
                        pages_fetched=pages_fetched,
                        pages_unchanged=pages_unchanged,
                        pages_changed=pages_changed,
                        pages_blocked=pages_blocked,
                        entities_extracted=entities_extracted,
                        error_summary="; ".join(notes) if notes else None,
                        failure_logs_json=json.dumps(stored_failure_logs),
                        finished_at=finished_at,
                    )
                )
                conn.execute(
                    update(schema.web_intel_sources)
                    .where(schema.web_intel_sources.c.id == int(source["id"]))
                    .values(last_crawled_at=finished_at, updated_at=finished_at)
                )
                self.enforce_run_retention(conn, now=finished_at)
            return {
                "run_id": run_id,
                "source_key": source_key,
                "engine": engine_used,
                "status": final_status,
                "pages_fetched": pages_fetched,
                "pages_unchanged": pages_unchanged,
                "pages_changed": pages_changed,
                "pages_blocked": pages_blocked,
                "entities_extracted": entities_extracted,
                "notes": notes,
                "pages_skipped_irrelevant": pages_skipped_irrelevant,
                "pages_duplicate_in_run": pages_duplicate_in_run,
                "external_claims_inserted": claims_inserted,
                "external_claims_superseded": claims_superseded,
                "failure_count": len(failure_logs),
                "failure_logs": stored_failure_logs,
                "failure_logs_truncated": len(failure_logs) > len(stored_failure_logs),
                "started_at": started_at.isoformat(),
                "finished_at": finished_at.isoformat(),
            }
        except Exception as exc:
            finished_at = datetime.now(UTC)
            with self._engine.begin() as conn:
                conn.execute(
                    update(schema.web_intel_crawl_runs)
                    .where(schema.web_intel_crawl_runs.c.id == run_id)
                    .values(
                        status="failed",
                        error_summary=f"{type(exc).__name__}: {exc}",
                        finished_at=finished_at,
                    )
                )
            raise

    # ------------------------------------------------------------- external claims

    def _claims_need_backfill(self, conn: Any, doc_id: int, content_hash: str) -> bool:
        """True when an unchanged document has no claims for its current content/extractor."""
        if not claims_table_exists(conn):
            return True
        row = conn.execute(
            text(
                "SELECT 1 FROM web_intel_claims WHERE document_id=:d AND content_hash=:h "
                "AND extractor_version=:v LIMIT 1"
            ),
            {"d": doc_id, "h": content_hash, "v": EXTRACTOR_VERSION},
        ).first()
        return row is None

    def _touch_claims(self, conn: Any, doc_id: int, now: datetime) -> None:
        if claims_table_exists(conn):
            conn.execute(
                text(
                    "UPDATE web_intel_claims SET last_seen_at=:n WHERE document_id=:d "
                    "AND review_status != 'superseded'"
                ),
                {"n": now.isoformat(), "d": doc_id},
            )

    def _derive_and_store_claims(
        self,
        conn: Any,
        *,
        doc_id: int,
        source: dict[str, Any],
        source_url: str,
        content_hash: str,
        fetched_at: datetime,
        title: str | None,
        text_content: str,
        entities: list[Any] | None,
        links: list[dict[str, str]],
        tables: list[dict[str, Any]],
    ) -> dict[str, int]:
        """Derive external classification claims for a stored document and persist them.

        Claims are always external_claim/claimed/unverified/proposed. Correlation only records
        whether BIP already knows the address; it never changes a claim's verification.
        """
        if entities is None:
            entities = extract_crypto_entities(text_content, tables)
        stored_keys = {(e.entity_type, e.normalized_value) for e in entities}
        subjects: list[Any] = list(entities)
        for extra in extract_link_entities(links):
            key = (extra.entity_type, extra.normalized_value)
            if key not in stored_keys:
                subjects.append(extra)
                stored_keys.add(key)
        subjects.extend(extract_claim_subjects(text_content, links=links))
        subjects = refine_solana_entity_types(subjects)
        ent_dicts = [
            {
                "entity_type": e.entity_type,
                "chain": e.chain,
                "value": e.value,
                "normalized_value": e.normalized_value,
                "context_snippet": e.context_snippet,
            }
            for e in subjects
        ]
        claims = derive_claims(
            title=title,
            text_value=text_content,
            source_category=str(source.get("category") or "general"),
            entities=ent_dicts,
        )
        extraction_conf = {
            (e.entity_type, e.normalized_value): float(e.confidence) for e in subjects
        }
        correlations: dict[tuple[str, str], tuple[int | None, int | None, bool]] = {}
        for e in subjects:
            if e.entity_type in {"eth_address", "contract_address", "sol_address", "sol_program"}:
                c = correlate_entity(
                    conn,
                    chain=e.chain,
                    entity_type="sol_address" if e.entity_type == "sol_program" else e.entity_type,
                    normalized_value=e.normalized_value,
                )
                correlations[(e.entity_type, e.normalized_value)] = (
                    c.correlated_wallet_id,
                    c.correlated_entity_id,
                    c.on_watchlist,
                )
        return store_claims(
            conn,
            document_id=doc_id,
            source=source,
            source_url=source_url,
            content_hash=content_hash,
            fetched_at=fetched_at,
            claims=claims,
            extraction_conf=extraction_conf,
            correlations=correlations,
        )

    def list_claims(
        self,
        *,
        chain: str | None = None,
        subject_value: str | None = None,
        candidate_label: str | None = None,
        taxonomy_domain: str | None = None,
        subject_kind: str | None = None,
        review_status: str | None = "proposed",
        source_key: str | None = None,
        min_confidence: float | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """List external classification claims with provenance. Never returns verified labels."""
        with self._engine.begin() as conn:
            ensure_claims_table(conn)
        clauses = ["1=1"]
        params: dict[str, Any] = {"lim": max(1, min(int(limit), 500))}
        if chain:
            clauses.append("c.chain = :chain")
            params["chain"] = chain
        if subject_value:
            clauses.append("c.subject_value = :sv")
            params["sv"] = (
                subject_value.strip().lower()
                if subject_value.strip().lower().startswith("0x")
                else subject_value.strip()
            )
        if candidate_label:
            clauses.append("c.candidate_label = :cl")
            params["cl"] = candidate_label
        if taxonomy_domain:
            clauses.append("c.taxonomy_domain = :dom")
            params["dom"] = taxonomy_domain
        if subject_kind:
            clauses.append("c.subject_kind = :sk")
            params["sk"] = subject_kind
        if review_status:
            clauses.append("c.review_status = :rs")
            params["rs"] = review_status
        if source_key:
            clauses.append("s.source_key = :src")
            params["src"] = source_key
        if min_confidence is not None:
            clauses.append("c.confidence >= :mc")
            params["mc"] = float(min_confidence)
        sql = (
            "SELECT c.*, s.source_key, d.title FROM web_intel_claims c "  # noqa: S608
            "JOIN web_intel_sources s ON s.id = c.source_id "
            "JOIN web_intel_documents d ON d.id = c.document_id WHERE "
            + " AND ".join(clauses)
            + " ORDER BY c.confidence DESC, c.last_seen_at DESC LIMIT :lim"
        )
        with self._engine.connect() as conn:
            rows = conn.execute(text(sql), params).mappings().all()
        out: list[dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            item["on_watchlist"] = bool(item.get("on_watchlist"))
            item["evidence_class"] = "external_claim"
            item["display_as"] = "external claim (unverified, not an established classification)"
            out.append(item)
        return out

    def claims_for_address(self, chain: str, address: str) -> dict[str, Any]:
        """External claims about one address, grouped by candidate label, kept separate from
        BIP's own labels and on-chain observations."""
        norm = address.strip().lower() if is_evm_chain(chain) else address.strip()
        claims = self.list_claims(chain=chain, subject_value=norm, review_status=None, limit=500)
        grouped: dict[str, dict[str, Any]] = {}
        for c in claims:
            if c["review_status"] == "superseded":
                continue
            g = grouped.setdefault(
                c["candidate_label"],
                {
                    "candidate_label": c["candidate_label"],
                    "taxonomy_domain": c["taxonomy_domain"],
                    "sources": set(),
                    "max_confidence": 0.0,
                    "claim_count": 0,
                },
            )
            g["sources"].add(c["source_key"])
            g["max_confidence"] = max(g["max_confidence"], float(c["confidence"]))
            g["claim_count"] += 1
        with self._engine.connect() as conn:
            corr = correlate_entity(
                conn,
                chain=chain,
                entity_type="eth_address" if is_evm_chain(chain) else "sol_address",
                normalized_value=norm,
            )
            bip_labels = [
                {"label": r.label, "status": r.status}
                for r in conn.execute(
                    select(schema.wallet_labels.c.label, schema.wallet_labels.c.status).where(
                        schema.wallet_labels.c.chain == chain,
                        schema.wallet_labels.c.address == norm,
                    )
                ).all()
            ]
        return {
            "chain": chain,
            "address": address,
            "normalized_address": norm,
            "separation_policy": (
                "external_claims are web-sourced claims and are never merged into BIP labels or "
                "on-chain observations automatically."
            ),
            "external_claims": [
                {**g, "sources": sorted(g["sources"]), "evidence_class": "external_claim"}
                for g in sorted(grouped.values(), key=lambda g: -g["max_confidence"])
            ],
            "bip_labels_separate": bip_labels,
            "bip_correlation": {
                "correlated_wallet_id": corr.correlated_wallet_id,
                "correlated_entity_id": corr.correlated_entity_id,
                "on_watchlist": corr.on_watchlist,
            },
            "claims": claims,
        }

    def claims_summary(self) -> dict[str, Any]:
        with self._engine.begin() as conn:
            ensure_claims_table(conn)
            by_domain = conn.execute(
                text(
                    "SELECT taxonomy_domain, review_status, COUNT(*) AS n FROM web_intel_claims "
                    "GROUP BY taxonomy_domain, review_status ORDER BY taxonomy_domain"
                )
            ).all()
            by_label = conn.execute(
                text(
                    "SELECT candidate_label, COUNT(*) AS n, "
                    "COUNT(DISTINCT subject_value) AS subjects "
                    "FROM web_intel_claims WHERE review_status='proposed' "
                    "GROUP BY candidate_label ORDER BY n DESC LIMIT 50"
                )
            ).all()
        return {
            "evidence_class": "external_claim",
            "by_domain": [
                {
                    "taxonomy_domain": r.taxonomy_domain,
                    "review_status": r.review_status,
                    "count": r.n,
                }
                for r in by_domain
            ],
            "by_candidate_label": [
                {
                    "candidate_label": r.candidate_label,
                    "count": r.n,
                    "distinct_subjects": r.subjects,
                }
                for r in by_label
            ],
        }

    def source_reliability_overview(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for s in self.list_sources():
            out.append(
                {
                    "source_key": s["source_key"],
                    "category": s["category"],
                    "enabled": s["enabled"],
                    "reliability_prior": source_reliability(s),
                }
            )
        return out

    def _feed_fallback_item(
        self, item: dict[str, Any], source: dict[str, Any]
    ) -> dict[str, Any] | None:
        """Build a feed-entry document item from a failed feed article fetch, unless the
        article (or an earlier fallback for it) is already stored."""
        from html import escape

        from bip.web_intel.extractors import feed_entry_synthetic_url

        meta = dict(item.get("feed_meta") or {})
        summary = str(meta.get("summary") or "")
        if not summary.strip():
            return None
        article_canon = canonicalize_url(str(item.get("canonical_url") or item.get("url")))
        feeds = list(source.get("feed_urls") or [])
        feed_url = str(feeds[0]) if feeds else str(source.get("base_url") or "")
        synth = feed_entry_synthetic_url(feed_url, meta)
        synth_canon = canonicalize_url(synth)
        d = schema.web_intel_documents
        with self._engine.connect() as conn:
            exists = conn.execute(
                select(d.c.id).where(d.c.canonical_url.in_([article_canon, synth_canon]))
            ).first()
        if exists is not None:
            return None
        return {
            "url": synth,
            "canonical_url": synth_canon,
            "http_status": 200,
            "content_type": "application/xml+feed",
            "headers": {},
            "body": (
                f"<html><head><title>{escape(str(meta.get('title') or ''))}</title></head>"
                f"<body>{summary}</body></html>"
            ),
            "fetched_at": item.get("fetched_at"),
            "depth": 0,
            "source_kind": "feed_entry",
            "feed_meta": meta,
        }

    # ------------------------------------------------------------- query & search

    def list_runs(self, *, source_key: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        self._ensure_failure_logs_column()
        r = schema.web_intel_crawl_runs
        s = schema.web_intel_sources
        stmt = (
            select(r, s.c.source_key)
            .join(s, r.c.source_id == s.c.id)
            .order_by(desc(r.c.started_at))
            .limit(limit)
        )
        if source_key:
            stmt = stmt.where(s.c.source_key == source_key)
        with self._engine.connect() as conn:
            rows = conn.execute(stmt).all()
        return [
            {
                "id": row.id,
                "source_key": row.source_key,
                "engine": row.engine,
                "status": row.status,
                "pages_fetched": row.pages_fetched,
                "pages_unchanged": row.pages_unchanged,
                "pages_changed": row.pages_changed,
                "pages_blocked": row.pages_blocked,
                "entities_extracted": row.entities_extracted,
                "error_summary": row.error_summary,
                "failure_logs": json.loads(row.failure_logs_json) if row.failure_logs_json else [],
                "started_at": row.started_at.isoformat() if row.started_at else None,
                "finished_at": row.finished_at.isoformat() if row.finished_at else None,
            }
            for row in rows
        ]

    def get_run_failures(self, run_id: int) -> dict[str, Any] | None:
        self._ensure_failure_logs_column()
        r = schema.web_intel_crawl_runs
        s = schema.web_intel_sources
        with self._engine.connect() as conn:
            row = conn.execute(
                select(r, s.c.source_key).join(s, r.c.source_id == s.c.id).where(r.c.id == run_id)
            ).first()
        if row is None:
            return None
        logs = json.loads(row.failure_logs_json) if row.failure_logs_json else []
        return {
            "run_id": row.id,
            "source_key": row.source_key,
            "engine": row.engine,
            "status": row.status,
            "failure_count": len(logs),
            "failure_logs": logs,
        }

    def search_documents(
        self,
        *,
        q: str | None = None,
        source_key: str | None = None,
        category: str | None = None,
        access_status: str | None = None,
        entity_value: str | None = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        d = schema.web_intel_documents
        s = schema.web_intel_sources
        e = schema.web_intel_entities

        fts_ids: list[int] | None = None
        if q and q.strip():
            with self._engine.connect() as conn:
                try:
                    safe_q = " ".join(tok for tok in q.strip().replace('"', "").split() if tok)
                    rows_fts = (
                        conn.execute(
                            text(
                                "SELECT document_id FROM web_intel_documents_fts "
                                "WHERE web_intel_documents_fts MATCH :query LIMIT :lim"
                            ),
                            {"query": safe_q, "lim": limit * 4},
                        )
                        .scalars()
                        .all()
                    )
                    fts_ids = [int(i) for i in rows_fts]
                except Exception:
                    fts_ids = None

        stmt = select(d, s.c.source_key, s.c.category).join(s, d.c.source_id == s.c.id)
        conditions = []
        if source_key:
            conditions.append(s.c.source_key == source_key)
        if category:
            conditions.append(s.c.category == category)
        if access_status:
            conditions.append(d.c.access_status == access_status)
        if entity_value:
            ev = entity_value.strip()
            sub = select(e.c.document_id).where(e.c.normalized_value.in_([ev, ev.lower()]))
            conditions.append(d.c.id.in_(sub))
        if q and q.strip():
            if fts_ids is not None:
                if not fts_ids:
                    return []
                conditions.append(d.c.id.in_(fts_ids))
            else:
                pat = f"%{q.strip()}%"
                conditions.append(
                    d.c.title.ilike(pat) | d.c.text_content.ilike(pat) | d.c.ai_summary.ilike(pat)
                )
        if conditions:
            stmt = stmt.where(and_(*conditions))
        stmt = stmt.order_by(desc(d.c.last_fetched_at)).limit(limit)

        with self._engine.connect() as conn:
            rows = conn.execute(stmt).all()
        return [
            {
                "id": row.id,
                "source_key": row.source_key,
                "category": row.category,
                "url": row.url,
                "canonical_url": row.canonical_url,
                "http_status": row.http_status,
                "access_status": row.access_status,
                "title": row.title,
                "description": row.description,
                "author": row.author,
                "published_at": row.published_at,
                "content_hash": row.content_hash,
                "version_count": row.version_count,
                "ai_summary": row.ai_summary,
                "ai_provider": row.ai_provider,
                "first_seen_at": row.first_seen_at.isoformat() if row.first_seen_at else None,
                "last_fetched_at": row.last_fetched_at.isoformat() if row.last_fetched_at else None,
                "last_changed_at": row.last_changed_at.isoformat() if row.last_changed_at else None,
            }
            for row in rows
        ]

    def get_document(self, document_id: int) -> dict[str, Any] | None:
        d = schema.web_intel_documents
        s = schema.web_intel_sources
        v = schema.web_intel_document_versions
        e = schema.web_intel_entities
        with self._engine.connect() as conn:
            row = conn.execute(
                select(d, s.c.source_key, s.c.category)
                .join(s, d.c.source_id == s.c.id)
                .where(d.c.id == document_id)
            ).first()
            if row is None:
                return None
            versions = conn.execute(
                select(v).where(v.c.document_id == document_id).order_by(desc(v.c.version_number))
            ).all()
            entities = conn.execute(
                select(e).where(e.c.document_id == document_id).order_by(e.c.entity_type, e.c.value)
            ).all()
        return {
            "id": row.id,
            "source_key": row.source_key,
            "category": row.category,
            "url": row.url,
            "canonical_url": row.canonical_url,
            "content_type": row.content_type,
            "http_status": row.http_status,
            "access_status": row.access_status,
            "title": row.title,
            "description": row.description,
            "author": row.author,
            "published_at": row.published_at,
            "text_content": row.text_content,
            "metadata": json.loads(row.metadata_json),
            "links": json.loads(row.links_json),
            "tables": json.loads(row.tables_json),
            "raw_evidence_excerpt": row.raw_evidence_excerpt,
            "content_hash": row.content_hash,
            "version_count": row.version_count,
            "ai_summary": row.ai_summary,
            "ai_provider": row.ai_provider,
            "first_seen_at": row.first_seen_at.isoformat() if row.first_seen_at else None,
            "last_fetched_at": row.last_fetched_at.isoformat() if row.last_fetched_at else None,
            "last_changed_at": row.last_changed_at.isoformat() if row.last_changed_at else None,
            "versions": [
                {
                    "id": vr.id,
                    "version_number": vr.version_number,
                    "content_hash": vr.content_hash,
                    "title": vr.title,
                    "diff_summary": vr.diff_summary,
                    "captured_at": vr.captured_at.isoformat() if vr.captured_at else None,
                }
                for vr in versions
            ],
            "entities": [
                {
                    "id": er.id,
                    "entity_type": er.entity_type,
                    "chain": er.chain,
                    "value": er.value,
                    "normalized_value": er.normalized_value,
                    "context_snippet": er.context_snippet,
                    "extraction_method": er.extraction_method,
                    "confidence": float(er.confidence),
                    "verification_status": er.verification_status,
                    "correlated_wallet_id": er.correlated_wallet_id,
                    "correlated_entity_id": er.correlated_entity_id,
                    "on_watchlist": bool(er.on_watchlist),
                    "corroboration_notes": er.corroboration_notes,
                }
                for er in entities
            ],
        }

    def list_entities(
        self,
        *,
        chain: str | None = None,
        entity_type: str | None = None,
        verification_status: str | None = None,
        on_watchlist: bool | None = None,
        correlated_only: bool = False,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        e = schema.web_intel_entities
        d = schema.web_intel_documents
        stmt = (
            select(e, d.c.url, d.c.title)
            .join(d, e.c.document_id == d.c.id)
            .order_by(desc(e.c.created_at))
            .limit(limit)
        )
        if chain:
            stmt = stmt.where(e.c.chain == chain)
        if entity_type:
            stmt = stmt.where(e.c.entity_type == entity_type)
        if verification_status:
            stmt = stmt.where(e.c.verification_status == verification_status)
        if on_watchlist is not None:
            stmt = stmt.where(e.c.on_watchlist.is_(on_watchlist))
        if correlated_only:
            stmt = stmt.where(
                e.c.correlated_wallet_id.is_not(None) | e.c.correlated_entity_id.is_not(None)
            )
        with self._engine.connect() as conn:
            rows = conn.execute(stmt).all()
        return [
            {
                "id": r.id,
                "document_id": r.document_id,
                "document_url": r.url,
                "document_title": r.title,
                "entity_type": r.entity_type,
                "chain": r.chain,
                "value": r.value,
                "normalized_value": r.normalized_value,
                "context_snippet": r.context_snippet,
                "extraction_method": r.extraction_method,
                "confidence": float(r.confidence),
                "verification_status": r.verification_status,
                "correlated_wallet_id": r.correlated_wallet_id,
                "correlated_entity_id": r.correlated_entity_id,
                "on_watchlist": bool(r.on_watchlist),
                "corroboration_notes": r.corroboration_notes,
                "created_at": r.created_at.isoformat() if r.created_at else None,
            }
            for r in rows
        ]

    def correlate_address(self, chain: str, address: str) -> dict[str, Any]:
        norm = address.strip().lower() if is_evm_chain(chain) else address.strip()
        e = schema.web_intel_entities
        d = schema.web_intel_documents
        s = schema.web_intel_sources
        with self._engine.connect() as conn:
            corr = correlate_entity(
                conn,
                chain=chain,
                entity_type="eth_address" if is_evm_chain(chain) else "sol_address",
                normalized_value=norm,
            )
            mentions = conn.execute(
                select(
                    e,
                    d.c.url,
                    d.c.title,
                    d.c.ai_summary,
                    d.c.last_fetched_at,
                    s.c.source_key,
                    s.c.category,
                )
                .join(d, e.c.document_id == d.c.id)
                .join(s, d.c.source_id == s.c.id)
                .where(e.c.chain == chain, e.c.normalized_value == norm)
                .order_by(desc(d.c.last_fetched_at))
                .limit(50)
            ).all()
        return {
            "chain": chain,
            "address": address,
            "normalized_address": norm,
            "verification_policy": "All web intelligence mentions remain unverified until independently corroborated on-chain.",
            "bip_correlation": {
                "correlated_wallet_id": corr.correlated_wallet_id,
                "correlated_entity_id": corr.correlated_entity_id,
                "on_watchlist": corr.on_watchlist,
                "corroboration_notes": corr.corroboration_notes,
            },
            "mention_count": len(mentions),
            "mentions": [
                {
                    "entity_id": m.id,
                    "document_id": m.document_id,
                    "source_key": m.source_key,
                    "category": m.category,
                    "url": m.url,
                    "title": m.title,
                    "entity_type": m.entity_type,
                    "verification_status": m.verification_status,
                    "confidence": float(m.confidence),
                    "context_snippet": m.context_snippet,
                    "ai_summary": m.ai_summary,
                    "last_fetched_at": m.last_fetched_at.isoformat() if m.last_fetched_at else None,
                }
                for m in mentions
            ],
        }

    def crawl_due_sources(self, *, max_sources: int = 5) -> dict[str, Any]:
        """Scheduled background job entry point: crawl enabled sources whose schedule is due."""
        now = datetime.now(UTC)
        sources = self.list_sources(enabled_only=True)
        # Oldest (or never) crawled first, so that with more sources than
        # max_sources no source is starved by alphabetical ordering.
        sources.sort(
            key=lambda s: (s.get("last_crawled_at") is not None, s.get("last_crawled_at") or "")
        )
        ran: list[dict[str, Any]] = []
        for src in sources:
            if len(ran) >= max_sources:
                break
            last = src.get("last_crawled_at")
            if last:
                last_dt = datetime.fromisoformat(last)
                if now - last_dt < timedelta(minutes=int(src["schedule_minutes"])):
                    continue
            ran.append(self.crawl_source(src["source_key"]))
        return {"sources_crawled": len(ran), "runs": ran}

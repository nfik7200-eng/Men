"""Source registry loader & helpers for BIP Web Intelligence."""

from __future__ import annotations

import json
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, insert, select

from bip.db import schema

DEFAULT_SOURCES_PATH = Path(__file__).with_name("sources.toml")


def load_default_source_specs(path: Path = DEFAULT_SOURCES_PATH) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    raw = tomllib.loads(path.read_text(encoding="utf-8"))
    sources = raw.get("sources")
    return list(sources) if isinstance(sources, list) else []


def serialize_source_row(row: Any) -> dict[str, Any]:
    return {
        "id": row.id,
        "source_key": row.source_key,
        "name": row.name,
        "category": row.category,
        "base_url": row.base_url,
        "seed_urls": json.loads(row.seed_urls_json),
        "feed_urls": json.loads(row.feed_urls_json),
        "sitemap_urls": json.loads(row.sitemap_urls_json),
        "allowed_domains": json.loads(row.allowed_domains_json),
        "allow_patterns": json.loads(row.allow_patterns_json),
        "deny_patterns": json.loads(row.deny_patterns_json),
        "selectors": json.loads(row.selectors_json),
        "render_mode": row.render_mode,
        "respect_robots_txt": bool(row.respect_robots_txt),
        "rate_limit_rps": float(row.rate_limit_rps),
        "max_depth": int(row.max_depth),
        "request_budget": int(row.request_budget),
        "schedule_minutes": int(row.schedule_minutes),
        "enabled": bool(row.enabled),
        "last_crawled_at": row.last_crawled_at.isoformat() if row.last_crawled_at else None,
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def seed_default_sources(engine: Engine, path: Path = DEFAULT_SOURCES_PATH) -> int:
    """Idempotently seed curated default public sources (all disabled by default)."""
    specs = load_default_source_specs(path)
    if not specs:
        return 0
    now = datetime.now(UTC)
    inserted = 0
    with engine.begin() as conn:
        existing_keys = set(
            conn.execute(select(schema.web_intel_sources.c.source_key)).scalars().all()
        )
        for spec in specs:
            key = str(spec["source_key"]).strip()
            if key in existing_keys:
                continue
            conn.execute(
                insert(schema.web_intel_sources).values(
                    source_key=key,
                    name=str(spec["name"]),
                    category=str(spec.get("category", "general")),
                    base_url=str(spec["base_url"]),
                    seed_urls_json=json.dumps(list(spec.get("seed_urls", []))),
                    feed_urls_json=json.dumps(list(spec.get("feed_urls", []))),
                    sitemap_urls_json=json.dumps(list(spec.get("sitemap_urls", []))),
                    allowed_domains_json=json.dumps(list(spec.get("allowed_domains", []))),
                    allow_patterns_json=json.dumps(list(spec.get("allow_patterns", []))),
                    deny_patterns_json=json.dumps(list(spec.get("deny_patterns", []))),
                    selectors_json=json.dumps(dict(spec.get("selectors", {}))),
                    render_mode=str(spec.get("render_mode", "scrapy")),
                    respect_robots_txt=bool(spec.get("respect_robots_txt", True)),
                    rate_limit_rps=float(spec.get("rate_limit_rps", 0.5)),
                    max_depth=int(spec.get("max_depth", 2)),
                    request_budget=int(spec.get("request_budget", 25)),
                    schedule_minutes=int(spec.get("schedule_minutes", 360)),
                    enabled=bool(spec.get("enabled", False)),
                    last_crawled_at=None,
                    created_at=now,
                    updated_at=now,
                )
            )
            inserted += 1
    return inserted

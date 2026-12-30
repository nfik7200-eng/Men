"""Crawler dispatcher supporting Scrapy (primary), compliant HTTP fallback, and optional Playwright."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin
from urllib.request import Request, urlopen

from bip.config.settings import WebIntelSettings
from bip.web_intel.compliance import (
    DomainRateLimiter,
    RobotsCache,
    canonicalize_url,
    resolve_feed_link,
    url_matches_rules,
    validate_scrape_url,
)
from bip.web_intel.extractors import (
    extract_html,
    feed_entry_synthetic_url,
    parse_feed,
    parse_sitemap,
)
from bip.web_intel.renderer import render_with_playwright


@dataclass(slots=True)
class CrawlExecutionResult:
    engine_used: str
    items: list[dict[str, Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


_TRANSIENT_HTTP_CODES = frozenset({408, 500, 502, 503, 504, 522, 524})


def _fetch_http_with_retry(
    url: str,
    *,
    user_agent: str,
    timeout_s: float,
    max_bytes: int,
    max_retries: int = 2,
    backoff_base_s: float = 0.2,
) -> tuple[int | None, str | None, dict[str, str], str, str | None, int]:
    """Fetch URL with bounded exponential backoff on transient 5xx/network errors.

    NEVER retries 401/403/404/429 or access-restricted/CAPTCHA responses.
    """
    last_result: tuple[int | None, str | None, dict[str, str], str, str | None] = (
        None,
        None,
        {},
        "",
        "no_attempt",
    )
    attempts = 0
    for attempt in range(max_retries + 1):
        attempts = attempt + 1
        status, ctype, headers, body, err = _fetch_http_once(
            url,
            user_agent=user_agent,
            timeout_s=timeout_s,
            max_bytes=max_bytes,
        )
        last_result = (status, ctype, headers, body, err)
        should_retry = attempt < max_retries and (
            (status is not None and status in _TRANSIENT_HTTP_CODES)
            or (status is None and err is not None)
        )
        if not should_retry:
            break
        time.sleep(backoff_base_s * (2**attempt))
    return (*last_result, attempts)


def _fetch_http_once(
    url: str,
    *,
    user_agent: str,
    timeout_s: float,
    max_bytes: int,
) -> tuple[int | None, str | None, dict[str, str], str, str | None]:
    req = Request(
        url,
        headers={"User-Agent": user_agent, "Accept": "text/html,application/xml;q=0.9,*/*;q=0.8"},
    )
    try:
        with urlopen(req, timeout=timeout_s) as resp:  # noqa: S310 - validated before fetch
            status = int(getattr(resp, "status", 200))
            ctype = resp.headers.get("Content-Type", "")
            headers = {k.lower(): v for k, v in resp.headers.items()}
            body = resp.read(max_bytes).decode("utf-8", errors="replace")
            return status, ctype, headers, body, None
    except HTTPError as exc:
        body = ""
        try:
            body = exc.read(min(max_bytes, 65_536)).decode("utf-8", errors="replace")
        except Exception:
            pass
        headers = {k.lower(): v for k, v in exc.headers.items()} if exc.headers else {}
        return int(exc.code), headers.get("content-type"), headers, body, f"http_{exc.code}"
    except URLError as exc:
        return None, None, {}, "", f"url_error:{exc.reason}"
    except Exception as exc:
        return None, None, {}, "", f"fetch_error:{type(exc).__name__}"


def _feed_entry_item(
    synth_url: str, canon: str, status: int | None, fitem: dict[str, Any]
) -> dict[str, Any]:
    from html import escape

    return {
        "url": synth_url,
        "canonical_url": canon,
        "http_status": status,
        "content_type": "application/xml+feed",
        "headers": {},
        "body": (
            f"<html><head><title>{escape(str(fitem['title']))}</title></head>"
            f"<body><p>{fitem.get('summary') or ''}</p></body></html>"
        ),
        "fetched_at": datetime.now(UTC).isoformat(),
        "depth": 0,
        "source_kind": "feed_entry",
        "feed_meta": fitem,
    }


def run_http_crawl(
    source: dict[str, Any],
    settings: WebIntelSettings,
    *,
    allow_private_hosts: bool = False,
    use_playwright: bool = False,
) -> CrawlExecutionResult:
    """Built-in compliant HTTP crawler (also used as graceful fallback for optional Playwright)."""
    user_agent = settings.user_agent
    robots = RobotsCache(user_agent=user_agent, timeout_s=min(settings.request_timeout_s, 10.0))
    limiter = DomainRateLimiter()
    respect_robots = bool(source.get("respect_robots_txt", True))
    rate_limit_rps = float(source.get("rate_limit_rps", settings.default_rate_limit_rps))
    max_depth = int(source.get("max_depth", settings.default_max_depth))
    budget = int(source.get("request_budget", settings.default_request_budget))
    synthetic_count = 0
    selectors = source.get("selectors")
    feed_mode = (
        cast(dict[str, Any], selectors).get("feed_mode", "") if isinstance(selectors, dict) else ""
    )
    feed_content_only = str(feed_mode).lower() == "content"
    allowed_domains = list(source.get("allowed_domains") or [])
    allow_patterns = list(source.get("allow_patterns") or [])
    deny_patterns = list(source.get("deny_patterns") or [])

    notes: list[str] = []
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    queue: deque[tuple[str, int, str, dict[str, Any] | None]] = deque()

    def _enqueue(url: str, depth: int, kind: str, feed_meta: dict[str, Any] | None = None) -> None:
        try:
            clean = validate_scrape_url(url, allow_private_hosts=allow_private_hosts)
        except Exception:
            return
        canon = canonicalize_url(clean)
        if canon in seen:
            return
        if not url_matches_rules(
            clean,
            allowed_domains=allowed_domains,
            allow_patterns=allow_patterns,
            deny_patterns=deny_patterns,
        ):
            return
        seen.add(canon)
        queue.append((clean, depth, kind, feed_meta))

    # 1. Sitemaps
    for sm_url in source.get("sitemap_urls") or []:
        try:
            clean_sm = validate_scrape_url(sm_url, allow_private_hosts=allow_private_hosts)
        except Exception:
            continue
        if respect_robots and not robots.is_allowed(clean_sm):
            continue
        limiter.wait(clean_sm, rate_limit_rps, robots.crawl_delay(clean_sm))
        status, _, _, body, _ = _fetch_http_once(
            clean_sm,
            user_agent=user_agent,
            timeout_s=settings.request_timeout_s,
            max_bytes=settings.max_response_bytes,
        )
        if status == 200 and body:
            page_urls, _ = parse_sitemap(body)
            for u in page_urls:
                _enqueue(u, 0, "sitemap_page")

    # 2. RSS/Atom feeds
    for feed_url in source.get("feed_urls") or []:
        try:
            clean_feed = validate_scrape_url(feed_url, allow_private_hosts=allow_private_hosts)
        except Exception:
            continue
        if respect_robots and not robots.is_allowed(clean_feed):
            continue
        limiter.wait(clean_feed, rate_limit_rps, robots.crawl_delay(clean_feed))
        status, _, _, body, _ = _fetch_http_once(
            clean_feed,
            user_agent=user_agent,
            timeout_s=settings.request_timeout_s,
            max_bytes=settings.max_response_bytes,
        )
        if status == 200 and body:
            for fitem in parse_feed(body):
                feed_link = (
                    resolve_feed_link(
                        str(fitem["url"]),
                        allowed_domains=allowed_domains,
                        allow_patterns=allow_patterns,
                        deny_patterns=deny_patterns,
                    )
                    if fitem.get("url")
                    else None
                )
                if feed_content_only:
                    # Use the feed-provided article body; do not request article pages.
                    if fitem.get("title") and synthetic_count < budget:
                        synth_url = feed_entry_synthetic_url(clean_feed, fitem)
                        canon = canonicalize_url(synth_url)
                        if canon not in seen:
                            seen.add(canon)
                            synthetic_count += 1
                            items.append(_feed_entry_item(synth_url, canon, status, fitem))
                    continue
                if feed_link:
                    _enqueue(feed_link, 0, "feed_item", fitem)
                elif fitem.get("url"):
                    # Has its own link but outside this source's rules: keep the summary only if
                    # budget remains (never bypass the request budget).
                    if fitem.get("title") and synthetic_count < budget:
                        synth_url = feed_entry_synthetic_url(clean_feed, fitem)
                        canon = canonicalize_url(synth_url)
                        if canon not in seen:
                            seen.add(canon)
                            synthetic_count += 1
                            items.append(_feed_entry_item(synth_url, canon, status, fitem))
                elif fitem.get("title"):
                    synth_url = feed_entry_synthetic_url(clean_feed, fitem)
                    canon = canonicalize_url(synth_url)
                    if canon in seen:
                        continue
                    seen.add(canon)
                    items.append(
                        {
                            "url": synth_url,
                            "canonical_url": canon,
                            "http_status": status,
                            "content_type": "application/xml+feed",
                            "headers": {},
                            "body": (
                                f"<html><head><title>{fitem['title']}</title></head>"
                                f"<body><p>{fitem.get('summary') or ''}</p></body></html>"
                            ),
                            "fetched_at": datetime.now(UTC).isoformat(),
                            "depth": 0,
                            "source_kind": "feed_entry",
                            "feed_meta": fitem,
                        }
                    )

    # 3. Seed URLs
    for seed in source.get("seed_urls") or []:
        _enqueue(seed, 0, "page")

    fetched_count = 0
    pw_fallback_recorded = False
    while queue and fetched_count < budget:
        url, depth, kind, feed_meta = queue.popleft()
        if respect_robots and not robots.is_allowed(url):
            items.append(
                {
                    "url": url,
                    "canonical_url": canonicalize_url(url),
                    "http_status": None,
                    "content_type": None,
                    "headers": {},
                    "body": "",
                    "fetched_at": datetime.now(UTC).isoformat(),
                    "depth": depth,
                    "source_kind": kind,
                    "access_override": "robots_disallowed",
                    "error": "disallowed_by_robots_txt",
                }
            )
            continue

        limiter.wait(url, rate_limit_rps, robots.crawl_delay(url))
        fetched_count += 1

        status: int | None = None
        ctype: str | None = None
        headers: dict[str, str] = {}
        body = ""
        err: str | None = None
        attempts = 1

        if use_playwright:
            rr = render_with_playwright(
                url,
                playwright_enabled=settings.playwright_enabled,
                user_agent=user_agent,
                timeout_s=settings.request_timeout_s,
            )
            if rr.ok:
                status = rr.http_status
                ctype = rr.content_type
                body = rr.html
                url = rr.final_url or url
            else:
                if not pw_fallback_recorded and rr.fallback_reason:
                    notes.append(f"playwright_fallback:{rr.fallback_reason}")
                    pw_fallback_recorded = True
                status, ctype, headers, body, err, attempts = _fetch_http_with_retry(
                    url,
                    user_agent=user_agent,
                    timeout_s=settings.request_timeout_s,
                    max_bytes=settings.max_response_bytes,
                    backoff_base_s=0.1 if allow_private_hosts else 1.0,
                )
        else:
            status, ctype, headers, body, err, attempts = _fetch_http_with_retry(
                url,
                user_agent=user_agent,
                timeout_s=settings.request_timeout_s,
                max_bytes=settings.max_response_bytes,
                backoff_base_s=0.1 if allow_private_hosts else 1.0,
            )

        items.append(
            {
                "url": url,
                "canonical_url": canonicalize_url(url),
                "http_status": status,
                "content_type": ctype,
                "headers": headers,
                "body": body,
                "fetched_at": datetime.now(UTC).isoformat(),
                "depth": depth,
                "source_kind": kind,
                "feed_meta": feed_meta,
                "error": err,
                "attempts": attempts,
            }
        )

        if status == 200 and ctype and "html" in ctype.lower() and depth < max_depth:
            doc = extract_html(body, url)
            for link in doc.links:
                next_url = urljoin(url, link["url"])
                _enqueue(next_url, depth + 1, "page")

    engine_name = "playwright" if (use_playwright and not pw_fallback_recorded) else "http"
    return CrawlExecutionResult(engine_used=engine_name, items=items, notes=notes)


SCRAPY_SUBPROCESS_TIMEOUT_MIN_S = 120.0
SCRAPY_SUBPROCESS_TIMEOUT_MAX_S = 300.0


def scrapy_subprocess_timeout_s(request_budget: int | float) -> float:
    """Wall-clock cap for the isolated Scrapy subprocess.

    ``max(120, budget * 5 + 30)`` seconds, capped at 300s, leaves room for polite
    per-domain rate limits (e.g. 0.25 rps) plus Scrapy startup overhead.
    """
    budget = max(0.0, float(request_budget))
    return min(
        SCRAPY_SUBPROCESS_TIMEOUT_MAX_S,
        max(SCRAPY_SUBPROCESS_TIMEOUT_MIN_S, budget * 5.0 + 30.0),
    )


def run_scrapy_crawl(
    source: dict[str, Any],
    settings: WebIntelSettings,
    *,
    allow_private_hosts: bool = False,
) -> CrawlExecutionResult:
    """Run the primary Scrapy spider in an isolated subprocess."""
    # Validate all configured URLs before launching Scrapy
    for key in ("seed_urls", "feed_urls", "sitemap_urls"):
        for u in source.get(key) or []:
            validate_scrape_url(u, allow_private_hosts=allow_private_hosts)

    cfg = {
        "seed_urls": list(source.get("seed_urls") or []),
        "feed_urls": list(source.get("feed_urls") or []),
        "sitemap_urls": list(source.get("sitemap_urls") or []),
        "allowed_domains": list(source.get("allowed_domains") or []),
        "selectors": dict(source.get("selectors") or {}),
        "allow_patterns": list(source.get("allow_patterns") or []),
        "deny_patterns": list(source.get("deny_patterns") or []),
        "respect_robots_txt": bool(source.get("respect_robots_txt", True)),
        "rate_limit_rps": float(source.get("rate_limit_rps", settings.default_rate_limit_rps)),
        "max_depth": int(source.get("max_depth", settings.default_max_depth)),
        "request_budget": int(source.get("request_budget", settings.default_request_budget)),
        "user_agent": settings.user_agent,
        "timeout_s": settings.request_timeout_s,
        "max_response_bytes": settings.max_response_bytes,
        "fast_local_test": allow_private_hosts,
    }

    with tempfile.TemporaryDirectory(prefix="bip_scrapy_") as tmpdir:
        cfg_path = Path(tmpdir) / "config.json"
        out_path = Path(tmpdir) / "out.jsonl"
        cfg_path.write_text(json.dumps(cfg), encoding="utf-8")

        timeout_s = scrapy_subprocess_timeout_s(
            int(source.get("request_budget", settings.default_request_budget))
        )
        notes: list[str] = []
        timed_out = False
        returncode: int | None = None
        stderr_text = ""
        try:
            proc = subprocess.run(  # noqa: S603
                [sys.executable, "-m", "bip.web_intel.scrapy_runner", str(cfg_path), str(out_path)],
                capture_output=True,
                text=True,
                timeout=timeout_s,
                check=False,
            )
            returncode = proc.returncode
            stderr_text = proc.stderr or ""
        except subprocess.TimeoutExpired as exc:
            # Keep whatever the spider already wrote instead of failing the whole run and
            # discarding fetched pages (live runs of trail_of_bits_blog timed out this way).
            timed_out = True
            notes.append(f"scrapy_timeout_after_{timeout_s:.0f}s_partial_results_kept")
            raw_err = exc.stderr
            if isinstance(raw_err, bytes):
                stderr_text = raw_err.decode("utf-8", errors="replace")
            elif raw_err:
                stderr_text = str(raw_err)
        items: list[dict[str, Any]] = []
        if out_path.exists():
            for line in out_path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    items.append(json.loads(line))
                except ValueError:
                    continue  # truncated final line after a kill
        if timed_out:
            notes.append(f"scrapy_partial_items:{len(items)}")
        elif returncode != 0:
            err_tail = stderr_text.strip()[-400:]
            notes.append(f"scrapy_exit_{returncode}:{err_tail}")
        return CrawlExecutionResult(engine_used="scrapy", items=items, notes=notes)


def execute_crawl(
    source: dict[str, Any],
    settings: WebIntelSettings,
    *,
    engine_override: str | None = None,
    allow_private_hosts: bool = False,
) -> CrawlExecutionResult:
    """Execute a crawl using Scrapy (primary), HTTP fallback, or optional Playwright."""
    engine = engine_override or str(source.get("render_mode") or settings.default_engine)
    if engine == "playwright":
        return run_http_crawl(
            source,
            settings,
            allow_private_hosts=allow_private_hosts,
            use_playwright=True,
        )
    if engine == "http":
        return run_http_crawl(
            source,
            settings,
            allow_private_hosts=allow_private_hosts,
            use_playwright=False,
        )
    return run_scrapy_crawl(source, settings, allow_private_hosts=allow_private_hosts)

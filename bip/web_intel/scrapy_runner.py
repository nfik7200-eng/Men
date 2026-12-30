"""Isolated Scrapy subprocess runner for BIP Web Intelligence.

Running Scrapy via CrawlerProcess in a short-lived subprocess guarantees Twisted's reactor
never collides with FastAPI/uvicorn's asyncio event loop while still using Scrapy's real
asynchronous downloader, ROBOTSTXT_OBEY (Protego), per-domain throttling, depth limits,
and page-count budgets.
"""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from urllib.parse import urljoin

import scrapy
from scrapy.crawler import CrawlerProcess
from scrapy.exceptions import IgnoreRequest
from scrapy.http import Request, Response

from bip.web_intel.compliance import canonicalize_url, resolve_feed_link, url_matches_rules
from bip.web_intel.extractors import feed_entry_synthetic_url, parse_feed, parse_sitemap


class BipWebIntelSpider(scrapy.Spider):
    name = "bip_web_intel"

    def __init__(self, config: dict[str, Any], out_path: str, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.cfg = config
        self.out_path = Path(out_path)
        self.allowed_domains = list(config.get("allowed_domains") or [])
        self.allow_patterns = list(config.get("allow_patterns") or [])
        self.deny_patterns = list(config.get("deny_patterns") or [])
        self.max_depth = int(config.get("max_depth", 2))
        self.request_budget = int(config.get("request_budget", 25))
        self.max_response_bytes = int(config.get("max_response_bytes", 2_000_000))
        self._scheduled_pages = 0
        self._seen_canonical: set[str] = set()
        selectors = config.get("selectors")
        feed_mode = (
            cast(dict[str, Any], selectors).get("feed_mode", "")
            if isinstance(selectors, dict)
            else ""
        )
        self._feed_content_only = str(feed_mode).lower() == "content"
        self._synthetic_emitted = 0

    def _emit(self, record: dict[str, Any]) -> None:
        with self.out_path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    def _can_schedule_page(self, url: str) -> bool:
        canon = canonicalize_url(url)
        if canon in self._seen_canonical:
            return False
        if self._scheduled_pages >= self.request_budget:
            return False
        if not url_matches_rules(
            url,
            allowed_domains=self.allowed_domains,
            allow_patterns=self.allow_patterns,
            deny_patterns=self.deny_patterns,
        ):
            return False
        self._seen_canonical.add(canon)
        self._scheduled_pages += 1
        return True

    async def start(self):  # type: ignore[override]
        for req in self._initial_requests():
            yield req

    def start_requests(self):  # compatibility fallback
        yield from self._initial_requests()

    def _initial_requests(self):
        for sm_url in self.cfg.get("sitemap_urls") or []:
            yield Request(
                sm_url,
                callback=self.parse_sitemap_response,
                errback=self.handle_error,
                meta={"source_kind": "sitemap", "depth": 0},
                dont_filter=True,
            )
        for feed_url in self.cfg.get("feed_urls") or []:
            yield Request(
                feed_url,
                callback=self.parse_feed_response,
                errback=self.handle_error,
                meta={"source_kind": "feed", "depth": 0},
                dont_filter=True,
            )
        for seed_url in self.cfg.get("seed_urls") or []:
            if self._can_schedule_page(seed_url):
                yield Request(
                    seed_url,
                    callback=self.parse_page,
                    errback=self.handle_error,
                    meta={"source_kind": "page", "depth": 0},
                )

    def handle_error(self, failure: Any) -> None:
        req = getattr(failure, "request", None)
        url = req.url if req is not None else ""
        if failure.check(IgnoreRequest):
            msg = str(failure.value).lower()
            access_status = "robots_disallowed" if "robots" in msg else "error"
            self._emit(
                {
                    "url": url,
                    "canonical_url": canonicalize_url(url) if url else "",
                    "http_status": None,
                    "content_type": None,
                    "headers": {},
                    "body": "",
                    "fetched_at": datetime.now(UTC).isoformat(),
                    "depth": req.meta.get("depth", 0) if req is not None else 0,
                    "source_kind": req.meta.get("source_kind", "page")
                    if req is not None
                    else "page",
                    "access_override": access_status,
                    "error": str(failure.value),
                    "attempts": int(req.meta.get("retry_times", 0)) + 1 if req is not None else 1,
                }
            )
        else:
            self._emit(
                {
                    "url": url,
                    "canonical_url": canonicalize_url(url) if url else "",
                    "http_status": None,
                    "content_type": None,
                    "headers": {},
                    "body": "",
                    "fetched_at": datetime.now(UTC).isoformat(),
                    "depth": req.meta.get("depth", 0) if req is not None else 0,
                    "source_kind": req.meta.get("source_kind", "page")
                    if req is not None
                    else "page",
                    "access_override": "error",
                    "error": str(failure.value),
                    "attempts": int(req.meta.get("retry_times", 0)) + 1 if req is not None else 1,
                }
            )

    def parse_sitemap_response(self, response: Response):
        if response.status >= 400:
            return
        body = response.body[: self.max_response_bytes].decode("utf-8", errors="replace")
        page_urls, child_sitemaps = parse_sitemap(body)
        for child_sm in child_sitemaps[:5]:
            yield Request(
                child_sm,
                callback=self.parse_sitemap_response,
                errback=self.handle_error,
                meta={"source_kind": "sitemap", "depth": 0},
            )
        for page_url in page_urls:
            if self._can_schedule_page(page_url):
                yield Request(
                    page_url,
                    callback=self.parse_page,
                    errback=self.handle_error,
                    meta={"source_kind": "sitemap_page", "depth": 0},
                )

    def parse_feed_response(self, response: Response):
        if response.status >= 400:
            return
        body = response.body[: self.max_response_bytes].decode("utf-8", errors="replace")
        feed_items = parse_feed(body)
        for item in feed_items:
            link = item.get("url")
            if self._feed_content_only:
                # Publisher ships the article body inside the feed (e.g. Medium content:encoded)
                # and blocks article pages for bots; store the feed-provided content instead of
                # requesting pages that would be refused. Still bounded by request_budget.
                if item.get("title") and self._synthetic_emitted < self.request_budget:
                    self._synthetic_emitted += 1
                    self._emit_feed_entry(response, item)
                continue
            if link:
                link = resolve_feed_link(
                    str(link),
                    allowed_domains=list(self.allowed_domains),
                    allow_patterns=self.allow_patterns,
                    deny_patterns=self.deny_patterns,
                )
            if link and self._can_schedule_page(link):
                yield Request(
                    link,
                    callback=self.parse_page,
                    errback=self.handle_error,
                    meta={"source_kind": "feed_item", "feed_meta": item, "depth": 0},
                )
            elif item.get("url"):
                # The entry has its own link but it was not scheduled: either the request budget
                # is exhausted or the link is outside this source's rules. Previously every such
                # entry was stored as a synthetic summary document, which bypassed the budget
                # (a 654-item feed stored ~650 summaries in one run).
                if item.get("title") and link is None:
                    self._emit_feed_entry(response, item)
            elif item.get("title"):
                # Store feed entry directly when it has no crawlable link
                synth_url = feed_entry_synthetic_url(response.url, item)
                self._emit(
                    {
                        "url": synth_url,
                        "canonical_url": canonicalize_url(synth_url),
                        "http_status": response.status,
                        "content_type": "application/xml+feed",
                        "headers": {},
                        "body": f"<html><head><title>{item['title']}</title></head><body><p>{item.get('summary') or ''}</p></body></html>",
                        "fetched_at": datetime.now(UTC).isoformat(),
                        "depth": 0,
                        "source_kind": "feed_entry",
                        "feed_meta": item,
                    }
                )

    def _emit_feed_entry(self, response: Response, item: dict[str, Any]) -> None:
        synth_url = feed_entry_synthetic_url(response.url, item)
        self._emit(
            {
                "url": synth_url,
                "canonical_url": canonicalize_url(synth_url),
                "http_status": response.status,
                "content_type": "application/xml+feed",
                "headers": {},
                "body": (
                    f"<html><head><title>{item['title']}</title></head>"
                    f"<body><p>{item.get('summary') or ''}</p></body></html>"
                ),
                "fetched_at": datetime.now(UTC).isoformat(),
                "depth": 0,
                "source_kind": "feed_entry",
                "feed_meta": item,
            }
        )

    def parse_page(self, response: Response):
        ctype = response.headers.get(b"Content-Type", b"").decode("latin-1", errors="ignore")
        body = response.body[: self.max_response_bytes].decode("utf-8", errors="replace")
        depth = int(response.meta.get("depth", 0))
        headers = {
            k.decode("latin-1", errors="ignore").lower(): b",".join(v).decode(
                "latin-1", errors="ignore"
            )
            for k, v in response.headers.items()
        }
        self._emit(
            {
                "url": response.url,
                "canonical_url": canonicalize_url(response.url),
                "http_status": int(response.status),
                "content_type": ctype,
                "headers": headers,
                "body": body,
                "fetched_at": datetime.now(UTC).isoformat(),
                "depth": depth,
                "source_kind": response.meta.get("source_kind", "page"),
                "feed_meta": response.meta.get("feed_meta"),
                "attempts": int(response.meta.get("retry_times", 0)) + 1,
            }
        )

        # Stop following links on non-200 or non-HTML responses or at max_depth
        if response.status != 200 or "html" not in ctype.lower() or depth >= self.max_depth:
            return

        for href in response.css("a[href]::attr(href)").getall():
            raw = href.strip()
            if not raw or raw.startswith(("javascript:", "mailto:", "tel:", "#")):
                continue
            next_url = urljoin(response.url, raw)
            if self._can_schedule_page(next_url):
                yield Request(
                    next_url,
                    callback=self.parse_page,
                    errback=self.handle_error,
                    meta={"source_kind": "page", "depth": depth + 1},
                )


def run_scrapy_config(config_path: str, out_path: str) -> int:
    cfg = json.loads(Path(config_path).read_text(encoding="utf-8"))
    Path(out_path).write_text("", encoding="utf-8")

    rate_rps = max(float(cfg.get("rate_limit_rps", 0.5)), 0.05)
    download_delay = max(0.02, 1.0 / rate_rps)
    if cfg.get("fast_local_test"):
        download_delay = 0.0

    settings = {
        "LOG_LEVEL": "ERROR",
        "ROBOTSTXT_OBEY": bool(cfg.get("respect_robots_txt", True)),
        "USER_AGENT": str(cfg.get("user_agent", "BIP-WebIntel/1.0")),
        "DOWNLOAD_DELAY": download_delay,
        "CONCURRENT_REQUESTS": 4,
        "CONCURRENT_REQUESTS_PER_DOMAIN": 1,
        "DEPTH_LIMIT": int(cfg.get("max_depth", 2)),
        "CLOSESPIDER_PAGECOUNT": int(cfg.get("request_budget", 25)) + 10,
        "DOWNLOAD_TIMEOUT": float(cfg.get("timeout_s", 15.0)),
        "DOWNLOAD_MAXSIZE": int(cfg.get("max_response_bytes", 2_000_000)),
        "RETRY_ENABLED": True,
        "RETRY_TIMES": 2,
        "RETRY_HTTP_CODES": [408, 500, 502, 503, 504, 522, 524],
        "COOKIES_ENABLED": False,
        "HTTPERROR_ALLOW_ALL": True,
        "TELNETCONSOLE_ENABLED": False,
        "REQUEST_FINGERPRINTER_IMPLEMENTATION": "2.7",
    }

    logging.getLogger("scrapy").setLevel(logging.ERROR)
    process = CrawlerProcess(settings=settings, install_root_handler=False)
    process.crawl(BipWebIntelSpider, config=cfg, out_path=out_path)
    process.start()
    return 0


def main() -> int:
    if len(sys.argv) != 3:
        sys.stderr.write("usage: python -m bip.web_intel.scrapy_runner <config.json> <out.jsonl>\n")
        return 2
    return run_scrapy_config(sys.argv[1], sys.argv[2])


if __name__ == "__main__":
    raise SystemExit(main())

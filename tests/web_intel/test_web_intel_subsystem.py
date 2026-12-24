"""End-to-end tests for BIP Web Intelligence Scraper using a real local HTTP fixture server."""

from __future__ import annotations

import threading
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import insert, select

from bip.api.app import create_app
from bip.config import load_settings
from bip.db import schema
from bip.db.engine import create_db_engine
from bip.db.repository import Repository
from bip.research.llm import LLMStatus
from bip.web_intel.service import WebIntelService

ETH_WALLET = "0x1111111111111111111111111111111111111111"
ETH_CONTRACT = "0x1f9840a85d5af5bf1d1762f925bdaddc4201f984"
ETH_TX = "0x" + "ab" * 32
SOL_WALLET = "So11111111111111111111111111111111111111112"


class _FixtureSite:
    """Mutable local HTTP fixture website for Scrapy, HTTP, robots.txt, and change-monitoring tests."""

    def __init__(self) -> None:
        self.advisory_version = 1
        self.private_hits = 0
        self.gated_hits = 0
        self.flaky_hits = 0
        self.broken_hits = 0
        site = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send(self, status: int, ctype: str, body: str) -> None:
                raw = body.encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                host = self.headers.get("Host", "127.0.0.1")
                base = f"http://{host}"
                path = self.path.split("?", 1)[0]

                if path == "/robots.txt":
                    self._send(
                        200,
                        "text/plain",
                        "User-agent: *\nDisallow: /private/\nAllow: /docs/\nAllow: /advisories/\n",
                    )
                    return

                if path == "/sitemap.xml":
                    self._send(
                        200,
                        "application/xml",
                        f"""<?xml version="1.0" encoding="UTF-8"?>
<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <url><loc>{base}/docs/protocol.html</loc></url>
  <url><loc>{base}/advisories/incident-1.html</loc></url>
</urlset>""",
                    )
                    return

                if path == "/feed.xml":
                    self._send(
                        200,
                        "application/rss+xml",
                        f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Fixture Security Advisories</title>
    <item>
      <title>Bridge Advisory #1</title>
      <link>{base}/advisories/incident-1.html</link>
      <description>Uniswap and Wormhole incident report.</description>
      <pubDate>Thu, 24 Dec 2026 08:00:00 GMT</pubDate>
    </item>
  </channel>
</rss>""",
                    )
                    return

                if path == "/docs/protocol.html":
                    self._send(
                        200,
                        "text/html; charset=utf-8",
                        f"""<!doctype html>
<html>
<head>
  <title>Uniswap Protocol Deployment Docs</title>
  <meta name="description" content="Official public contract table for Uniswap on Ethereum." />
  <meta name="author" content="Protocol Docs Team" />
</head>
<body>
  <h1>Uniswap Protocol Deployments</h1>
  <p>Public contract addresses for Ethereum mainnet integration.</p>
  <table>
    <thead><tr><th>Contract</th><th>Address</th><th>Chain</th></tr></thead>
    <tbody>
      <tr><td>UNI Token Contract</td><td>{ETH_CONTRACT}</td><td>Ethereum</td></tr>
    </tbody>
  </table>
  <a href="/private/secret.html">Private Area (robots disallowed)</a>
  <a href="/advisories/incident-1.html">Security Advisory</a>
</body>
</html>""",
                    )
                    return

                if path == "/advisories/incident-1.html":
                    extra = (
                        ""
                        if site.advisory_version == 1
                        else "<p>Post-mortem update v2: funds were partially recovered via Aave governance.</p>"
                    )
                    self._send(
                        200,
                        "text/html; charset=utf-8",
                        f"""<!doctype html>
<html>
<head>
  <title>Security Advisory: Cross-Chain Exploit Analysis</title>
  <meta name="description" content="Unverified incident analysis covering Ethereum and Solana addresses." />
  <meta name="author" content="Security Research" />
  <meta property="article:published_time" content="2026-12-24T08:00:00Z" />
</head>
<body>
  <h1>Security Advisory #1</h1>
  <p>Investigators flagged Ethereum wallet {ETH_WALLET} and transaction {ETH_TX} interacting with Uniswap.</p>
  <p>A related Solana wallet {SOL_WALLET} was observed moving funds near Raydium.</p>
  {extra}
</body>
</html>""",
                    )
                    return

                if path == "/private/secret.html":
                    site.private_hits += 1
                    self._send(
                        200,
                        "text/html",
                        "<html><title>Secret</title><body>Do not crawl</body></html>",
                    )
                    return

                if path == "/gated/login.html":
                    site.gated_hits += 1
                    self._send(
                        403,
                        "text/html",
                        "<html><title>Attention Required</title><body>Please complete CAPTCHA verification (cf-browser-verification)</body></html>",
                    )
                    return

                if path == "/flaky/retry-once.html":
                    site.flaky_hits += 1
                    if site.flaky_hits == 1:
                        self._send(503, "text/plain", "temporary service unavailable")
                    else:
                        self._send(
                            200,
                            "text/html; charset=utf-8",
                            "<html><head><title>Recovered Flaky Page</title></head>"
                            "<body><p>Recovered after 503 retry for Uniswap.</p></body></html>",
                        )
                    return

                if path == "/broken/always-500.html":
                    site.broken_hits += 1
                    self._send(500, "text/plain", "internal server error")
                    return

                self._send(404, "text/plain", "not found")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = int(self.server.server_address[1])
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self) -> _FixtureSite:
        self._thread.start()
        return self

    def __exit__(self, *args: object) -> None:
        self.server.shutdown()
        self.server.server_close()


class _FakeLLM:
    def __init__(self, *, available: bool = True) -> None:
        self._available = available

    def status(self) -> LLMStatus:
        return LLMStatus(
            provider="ollama",
            available=self._available,
            model="qwen2.5:7b" if self._available else None,
            reason=None if self._available else "offline",
        )

    def generate(self, system: str, user: str, *, timeout_s: float, max_bytes: int) -> str:
        return '{"summary": "AI summary: public advisory referencing Ethereum and Solana addresses.", "protocols": ["Wormhole"]}'


def _seed_bip_entities(repo: Repository) -> tuple[int, int]:
    now = datetime.now(UTC)
    with repo.engine.begin() as conn:
        eth_wid = int(
            conn.execute(
                insert(schema.wallets)
                .values(
                    chain="ethereum",
                    address=ETH_WALLET,
                    first_observed_at=now,
                    last_observed_at=now,
                    first_provenance_json="{}",
                    created_at=now,
                )
                .returning(schema.wallets.c.id)
            ).scalar_one()
        )
        sol_wid = int(
            conn.execute(
                insert(schema.wallets)
                .values(
                    chain="solana",
                    address=SOL_WALLET,
                    first_observed_at=now,
                    last_observed_at=now,
                    first_provenance_json="{}",
                    created_at=now,
                )
                .returning(schema.wallets.c.id)
            ).scalar_one()
        )
        wl_id = int(
            conn.execute(
                insert(schema.watchlists)
                .values(name="test-watch", description="fixture", created_at=now, updated_at=now)
                .returning(schema.watchlists.c.id)
            ).scalar_one()
        )
        conn.execute(
            insert(schema.watchlist_entries).values(
                watchlist_id=wl_id,
                chain="ethereum",
                address=ETH_WALLET,
                note="monitored",
                added_at=now,
            )
        )
    return eth_wid, sol_wid


def test_scrapy_crawl_compliance_dedup_change_monitoring_and_correlation(tmp_path: Path) -> None:
    settings = load_settings(data_root=tmp_path / "data", env="test")
    engine = create_db_engine(settings)
    repo = Repository(engine)
    eth_wid, sol_wid = _seed_bip_entities(repo)

    svc = WebIntelService(
        repo, settings, llm_provider=_FakeLLM(available=True), allow_private_hosts=True
    )

    with _FixtureSite() as site:
        src = svc.upsert_source(
            {
                "source_key": "local_fixture_scrapy",
                "name": "Local Fixture Site",
                "category": "security_advisory",
                "base_url": site.base_url,
                "seed_urls": [
                    f"{site.base_url}/docs/protocol.html",
                    f"{site.base_url}/gated/login.html",
                ],
                "feed_urls": [f"{site.base_url}/feed.xml"],
                "sitemap_urls": [f"{site.base_url}/sitemap.xml"],
                "allowed_domains": ["127.0.0.1"],
                "allow_patterns": [f"^{site.base_url}/.*"],
                "deny_patterns": [],
                "render_mode": "scrapy",
                "respect_robots_txt": True,
                "rate_limit_rps": 5.0,
                "max_depth": 2,
                "request_budget": 10,
                "schedule_minutes": 60,
                "enabled": True,
            }
        )
        assert src["source_key"] == "local_fixture_scrapy"

        # 1st crawl via real Scrapy subprocess
        run1 = svc.crawl_source("local_fixture_scrapy", engine_override="scrapy")
        assert run1["engine"] == "scrapy"
        assert run1["pages_fetched"] >= 2
        assert run1["pages_blocked"] >= 1
        assert run1["entities_extracted"] >= 5
        # robots.txt must prevent fetching /private/secret.html
        assert site.private_hits == 0

        # Verify gated page recorded as captcha_blocked without bypass
        blocked_docs = svc.search_documents(
            source_key="local_fixture_scrapy", access_status="captcha_blocked"
        )
        assert len(blocked_docs) == 1
        assert "/gated/login.html" in blocked_docs[0]["url"]

        # Verify HTML table extraction on /docs/protocol.html
        docs = svc.search_documents(q="Uniswap", source_key="local_fixture_scrapy")
        assert len(docs) >= 1
        proto_doc_summary = next(d for d in docs if "/docs/protocol.html" in d["url"])
        proto_doc = svc.get_document(proto_doc_summary["id"])
        assert proto_doc is not None
        assert len(proto_doc["tables"]) == 1
        assert proto_doc["tables"][0]["headers"] == ["Contract", "Address", "Chain"]
        assert proto_doc["ai_provider"] == "ollama:qwen2.5:7b"

        # Verify ALL extracted entities are stamped unverified & correlated against BIP wallets
        entities = svc.list_entities(limit=100)
        assert entities
        assert all(e["verification_status"] == "unverified" for e in entities)
        types = {e["entity_type"] for e in entities}
        assert {
            "eth_address",
            "contract_address",
            "eth_tx_hash",
            "sol_address",
            "protocol_name",
        } <= types

        eth_corr = svc.correlate_address("ethereum", ETH_WALLET)
        assert eth_corr["bip_correlation"]["correlated_wallet_id"] == eth_wid
        assert eth_corr["bip_correlation"]["on_watchlist"] is True
        assert eth_corr["mention_count"] >= 1

        sol_corr = svc.correlate_address("solana", SOL_WALLET)
        assert sol_corr["bip_correlation"]["correlated_wallet_id"] == sol_wid
        assert sol_corr["mention_count"] >= 1

        # Verify BIP wallet_labels table was NEVER mutated by unverified web claims
        with engine.connect() as conn:
            label_count = len(conn.execute(select(schema.wallet_labels.c.id)).all())
        assert label_count == 0

        # 2nd identical crawl -> duplicate detection (pages_unchanged >= 2, pages_changed == 0)
        run2 = svc.crawl_source("local_fixture_scrapy", engine_override="scrapy")
        assert run2["pages_unchanged"] >= 2
        assert run2["pages_changed"] == 0

        # 3rd crawl after mutating advisory -> change monitoring + version diff
        site.advisory_version = 2
        run3 = svc.crawl_source("local_fixture_scrapy", engine_override="scrapy")
        assert run3["pages_changed"] == 1

        adv_summary = next(
            d
            for d in svc.search_documents(source_key="local_fixture_scrapy")
            if "/advisories/incident-1.html" in d["url"]
        )
        adv_detail = svc.get_document(adv_summary["id"])
        assert adv_detail is not None
        assert adv_detail["version_count"] == 2
        assert len(adv_detail["versions"]) == 2
        assert adv_detail["versions"][0]["diff_summary"]

    engine.dispose()


def test_playwright_optional_graceful_fallback_and_offline_ai_fallback(tmp_path: Path) -> None:
    settings = load_settings(data_root=tmp_path / "data", env="test")
    engine = create_db_engine(settings)
    repo = Repository(engine)
    svc = WebIntelService(
        repo, settings, llm_provider=_FakeLLM(available=False), allow_private_hosts=True
    )

    with _FixtureSite() as site:
        svc.upsert_source(
            {
                "source_key": "local_pw_fallback",
                "name": "Playwright Fallback Test",
                "category": "docs",
                "base_url": site.base_url,
                "seed_urls": [f"{site.base_url}/docs/protocol.html"],
                "allowed_domains": ["127.0.0.1"],
                "render_mode": "playwright",
                "respect_robots_txt": True,
                "rate_limit_rps": 5.0,
                "max_depth": 0,
                "request_budget": 5,
                "enabled": True,
            }
        )
        run = svc.crawl_source("local_pw_fallback", engine_override="playwright")
        assert run["engine"] == "http"
        assert run["pages_fetched"] == 1
        assert any("playwright_fallback:playwright_disabled" in n for n in run["notes"])

        docs = svc.search_documents(source_key="local_pw_fallback")
        assert len(docs) == 1
        assert docs[0]["ai_provider"] == "deterministic_fallback"
        assert docs[0]["ai_summary"]

    engine.dispose()


def test_web_intel_fastapi_endpoints(tmp_path: Path) -> None:
    settings = load_settings(data_root=tmp_path / "data", env="test")
    engine = create_db_engine(settings)
    app = create_app(settings, engine=engine)

    with _FixtureSite() as site, TestClient(app) as client:
        # 1. Default curated sources seeded automatically
        r = client.get("/api/v1/web-intel/sources")
        assert r.status_code == 200
        assert r.json()["count"] >= 5

        # 2. Register local fixture source via API
        r = client.post(
            "/api/v1/web-intel/sources",
            json={
                "source_key": "api_fixture",
                "name": "API Fixture Source",
                "category": "security_advisory",
                "base_url": site.base_url,
                "seed_urls": [f"{site.base_url}/advisories/incident-1.html"],
                "allowed_domains": ["127.0.0.1"],
                "render_mode": "http",
                "respect_robots_txt": True,
                "rate_limit_rps": 5.0,
                "max_depth": 0,
                "request_budget": 5,
                "enabled": True,
            },
        )
        assert r.status_code == 200
        assert r.json()["source"]["source_key"] == "api_fixture"

        # 3. Patch source
        r = client.patch("/api/v1/web-intel/sources/api_fixture", json={"request_budget": 8})
        assert r.status_code == 200
        assert r.json()["source"]["request_budget"] == 8

        # 4. Trigger crawl
        r = client.post("/api/v1/web-intel/crawl/api_fixture", json={"engine": "http"})
        assert r.status_code == 200
        assert r.json()["run"]["pages_fetched"] == 1

        # 5. List runs, search docs, fetch doc detail, list entities, correlate address
        assert client.get("/api/v1/web-intel/runs").json()["count"] >= 1

        docs_resp = client.get("/api/v1/web-intel/documents", params={"q": "Exploit"}).json()
        assert docs_resp["count"] == 1
        doc_id = docs_resp["documents"][0]["id"]

        detail = client.get(f"/api/v1/web-intel/documents/{doc_id}").json()["document"]
        assert detail["id"] == doc_id
        assert len(detail["entities"]) >= 3

        ents = client.get("/api/v1/web-intel/entities", params={"chain": "ethereum"}).json()
        assert ents["count"] >= 2

        corr = client.get(f"/api/v1/web-intel/correlate/ethereum/{ETH_WALLET}").json()
        assert corr["mention_count"] >= 1

    engine.dispose()


def test_retry_handling_and_structured_failure_logs(tmp_path: Path) -> None:
    """Verify transient 503 retries succeed, persistent 500 exhausts retries into structured failure logs,
    and 403/CAPTCHA is never retried (tested on both HTTP and Scrapy engines + API)."""
    settings = load_settings(data_root=tmp_path / "data", env="test")
    engine = create_db_engine(settings)
    app = create_app(settings, engine=engine)

    with _FixtureSite() as site, TestClient(app) as client:
        # 1. HTTP engine: 503 -> 200 retry recovery, persistent 500 -> failure log (3 attempts), 403 -> no retry (1 attempt)
        r = client.post(
            "/api/v1/web-intel/sources",
            json={
                "source_key": "retry_http_fixture",
                "name": "Retry HTTP Fixture",
                "category": "general",
                "base_url": site.base_url,
                "seed_urls": [
                    f"{site.base_url}/flaky/retry-once.html",
                    f"{site.base_url}/broken/always-500.html",
                    f"{site.base_url}/gated/login.html",
                ],
                "allowed_domains": ["127.0.0.1"],
                "render_mode": "http",
                "respect_robots_txt": True,
                "rate_limit_rps": 5.0,
                "max_depth": 0,
                "request_budget": 10,
                "enabled": True,
            },
        )
        assert r.status_code == 200
        run_http = client.post(
            "/api/v1/web-intel/crawl/retry_http_fixture", json={"engine": "http"}
        ).json()["run"]
        assert run_http["pages_fetched"] == 1  # /flaky/retry-once.html recovered on retry
        assert run_http["pages_blocked"] == 2  # /broken/always-500.html + /gated/login.html
        assert site.flaky_hits == 2
        assert site.broken_hits == 3
        assert site.gated_hits == 1  # NEVER retried

        failures_resp = client.get(f"/api/v1/web-intel/runs/{run_http['run_id']}/failures")
        assert failures_resp.status_code == 200
        fdata = failures_resp.json()
        assert fdata["failure_count"] == 2
        by_url = {entry["url"]: entry for entry in fdata["failure_logs"]}
        broken_log = next(v for k, v in by_url.items() if "/broken/always-500.html" in k)
        assert broken_log["http_status"] == 500
        assert broken_log["attempts"] == 3
        assert broken_log["error_type"] == "error"
        assert broken_log["timestamp"]
        assert broken_log["message"]

        gated_log = next(v for k, v in by_url.items() if "/gated/login.html" in k)
        assert gated_log["http_status"] == 403
        assert gated_log["attempts"] == 1
        assert gated_log["error_type"] == "captcha_blocked"

        # 2. Scrapy engine: reset counters and verify Scrapy RetryMiddleware handles 503->200, 500->3 attempts, 403->1 attempt
        site.flaky_hits = 0
        site.broken_hits = 0
        site.gated_hits = 0
        run_scrapy = client.post(
            "/api/v1/web-intel/crawl/retry_http_fixture",
            json={"engine": "scrapy"},
        ).json()["run"]
        assert run_scrapy["engine"] == "scrapy"
        assert run_scrapy["pages_fetched"] == 1
        assert run_scrapy["pages_blocked"] == 2
        assert site.flaky_hits == 2
        assert site.broken_hits == 3
        assert site.gated_hits == 1
        scrapy_failures = client.get(
            f"/api/v1/web-intel/runs/{run_scrapy['run_id']}/failures"
        ).json()
        assert scrapy_failures["failure_count"] == 2

    engine.dispose()

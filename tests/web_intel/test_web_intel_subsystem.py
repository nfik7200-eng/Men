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

        # Verify gated page recorded as captcha_blocked without bypass, and NOT stored
        # as an empty placeholder document (failures live only in the run failure logs)
        blocked_docs = svc.search_documents(
            source_key="local_fixture_scrapy", access_status="captcha_blocked"
        )
        assert blocked_docs == []
        run1_failures = svc.get_run_failures(run1["run_id"])
        assert run1_failures is not None
        gated_failures = [
            f for f in run1_failures["failure_logs"] if "/gated/login.html" in f["url"]
        ]
        assert len(gated_failures) == 1
        assert gated_failures[0]["error_type"] == "captcha_blocked"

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


# ---------------------------------------------------------------------------
# Relevance filter & bounded storage retention
# ---------------------------------------------------------------------------

from sqlalchemy import func  # noqa: E402

from bip.web_intel.relevance import assess_relevance  # noqa: E402
from bip.web_intel.retention import prune_storage, storage_summary  # noqa: E402

_BOILERPLATE = """<!doctype html>
<html><head><title>About Our Company</title>
<meta name="description" content="Contact, careers, and cookie information." /></head>
<body>
<nav><a href="/">Home</a> <a href="/about">About</a> <a href="/contact">Contact</a></nav>
<h1>About Our Company</h1>
<p>We are a family business founded in 1998 selling handmade wooden furniture.</p>
<p>Visit our showroom Monday to Friday. Read our privacy policy and cookie notice.</p>
<footer>All rights reserved. Terms of service. Subscribe to our newsletter.</footer>
</body></html>"""


def _install_extra_pages(site: _FixtureSite) -> dict[str, int]:
    """Add boilerplate, long relevant, and frequently-changing relevant pages to the fixture."""
    state = {"changing_version": 1}
    original = site.server.RequestHandlerClass

    class ExtraHandler(original):  # type: ignore[misc, valid-type]
        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0]
            if path == "/about/company.html":
                self._send(200, "text/html; charset=utf-8", _BOILERPLATE)
                return
            if path == "/docs/long.html":
                filler = " ".join(
                    f"Paragraph {i}: the Ethereum smart contract and validator details."
                    for i in range(1500)
                )
                self._send(
                    200,
                    "text/html; charset=utf-8",
                    "<html><head><title>Ethereum Protocol Reference</title></head><body>"
                    f"<h1>Ethereum Protocol Reference</h1><p>{filler}</p>"
                    "<p>Contract 0x1f9840a85d5af5bf1d1762f925bdaddc4201f984 on Uniswap.</p>"
                    "</body></html>",
                )
                return
            if path == "/advisories/changing.html":
                v = state["changing_version"]
                self._send(
                    200,
                    "text/html; charset=utf-8",
                    "<html><head><title>Bridge Exploit Advisory Updates</title></head><body>"
                    f"<h1>Bridge exploit advisory</h1><p>Revision {v}: attacker wallet "
                    f"{ETH_WALLET} moved drained funds through Uniswap.</p></body></html>",
                )
                return
            super().do_GET()

    site.server.RequestHandlerClass = ExtraHandler
    return state


def _core_counts(engine: Any) -> dict[str, int]:
    out: dict[str, int] = {}
    with engine.connect() as conn:
        for t in (
            schema.wallets,
            schema.watchlist_entries,
            schema.wallet_labels,
            schema.entities,
        ):
            out[t.name] = int(conn.execute(select(func.count()).select_from(t)).scalar_one())
    return out


def _source_payload(key: str, base: str, seeds: list[str]) -> dict[str, Any]:
    return {
        "source_key": key,
        "name": key,
        "category": "general",
        "base_url": base,
        "seed_urls": [f"{base}{s}" for s in seeds],
        "allowed_domains": ["127.0.0.1"],
        "render_mode": "http",
        "respect_robots_txt": True,
        "rate_limit_rps": 5.0,
        "max_depth": 0,
        "request_budget": 10,
        "enabled": True,
    }


def test_relevance_gate_rules() -> None:
    assert not assess_relevance(
        title="About Our Company",
        description="Contact and careers",
        text="We sell handmade wooden furniture. Privacy policy and cookie notice.",
    ).relevant
    assert not assess_relevance(
        title="Cookie notice", description=None, text="This site uses cookies. Ethereum."
    ).relevant  # a single stray keyword is not enough
    assert assess_relevance(
        title="Advisory", description=None, text="The bridge exploit drained funds."
    ).relevant
    assert assess_relevance(
        title="x", description=None, text="nothing here", entities=[object()]
    ).relevant
    assert assess_relevance(
        title="Team",
        description=None,
        text="Profile of northwind labs team",
        watch_terms=("northwind labs",),
    ).relevant


def test_irrelevant_pages_skipped_and_relevant_pages_capped(tmp_path: Path) -> None:
    settings = load_settings(data_root=tmp_path / "data", env="test")
    assert settings.web_intel.require_relevance is True
    engine = create_db_engine(settings)
    repo = Repository(engine)
    svc = WebIntelService(
        repo, settings, llm_provider=_FakeLLM(available=False), allow_private_hosts=True
    )
    with _FixtureSite() as site:
        _install_extra_pages(site)
        svc.upsert_source(
            _source_payload(
                "relevance_fixture",
                site.base_url,
                ["/about/company.html", "/docs/long.html", "/docs/protocol.html"],
            )
        )
        run = svc.crawl_source("relevance_fixture", engine_override="http")
        assert run["pages_skipped_irrelevant"] == 1
        assert "relevance_skipped:1" in run["notes"]

        with engine.connect() as conn:
            urls = [
                r[0] for r in conn.execute(select(schema.web_intel_documents.c.canonical_url)).all()
            ]
            assert not any("/about/company.html" in u for u in urls)
            assert any("/docs/long.html" in u for u in urls)
            rows = conn.execute(
                select(
                    schema.web_intel_documents.c.url,
                    schema.web_intel_documents.c.text_content,
                    schema.web_intel_documents.c.raw_evidence_excerpt,
                )
            ).all()
            for row in rows:
                assert len(row.text_content) <= settings.web_intel.max_body_text_chars
                assert (
                    len(row.raw_evidence_excerpt) <= settings.web_intel.max_evidence_excerpt_chars
                )
                assert "<html" not in row.raw_evidence_excerpt.lower()
                assert "<p>" not in row.raw_evidence_excerpt.lower()
            long_row = next(r for r in rows if "/docs/long.html" in r.url)
            assert len(long_row.text_content) == settings.web_intel.max_body_text_chars
            excerpts = conn.execute(select(schema.web_intel_document_versions.c.text_excerpt)).all()
            assert excerpts
            assert all(len(e[0]) <= settings.web_intel.max_text_excerpt_chars for e in excerpts)
    engine.dispose()


def test_version_history_bounded_and_prune_storage_safe(tmp_path: Path) -> None:
    settings = load_settings(data_root=tmp_path / "data", env="test")
    engine = create_db_engine(settings)
    repo = Repository(engine)
    _seed_bip_entities(repo)
    svc = WebIntelService(
        repo, settings, llm_provider=_FakeLLM(available=False), allow_private_hosts=True
    )
    max_versions = settings.web_intel.max_versions_per_document
    with _FixtureSite() as site:
        state = _install_extra_pages(site)
        svc.upsert_source(
            _source_payload("versions_fixture", site.base_url, ["/advisories/changing.html"])
        )
        for v in range(1, max_versions + 4):
            state["changing_version"] = v
            run = svc.crawl_source("versions_fixture", engine_override="http")
            assert run["pages_fetched"] == 1

    with engine.connect() as conn:
        doc = conn.execute(select(schema.web_intel_documents)).first()
        assert doc is not None
        assert doc.version_count == max_versions + 3
        versions = conn.execute(
            select(schema.web_intel_document_versions.c.version_number).where(
                schema.web_intel_document_versions.c.document_id == doc.id
            )
        ).all()
        nums = sorted(int(v[0]) for v in versions)
        assert len(nums) == max_versions
        assert nums == list(range(max_versions + 4 - max_versions, max_versions + 4))

    core_before = _core_counts(engine)
    assert core_before["wallets"] == 2

    # Insert excess history directly: old versions + old/excess runs + oversized failure logs.
    from datetime import timedelta

    now = datetime.now(UTC)
    with engine.begin() as conn:
        src_id = int(conn.execute(select(schema.web_intel_sources.c.id)).first()[0])
        for i in range(8):
            conn.execute(
                insert(schema.web_intel_document_versions).values(
                    document_id=int(doc.id),
                    crawl_run_id=None,
                    version_number=100 + i,
                    content_hash="f" * 64,
                    title="dup",
                    text_excerpt="x" * 5000,
                    diff_summary="dup",
                    captured_at=now,
                )
            )
        for i in range(5):
            conn.execute(
                insert(schema.web_intel_crawl_runs).values(
                    source_id=src_id,
                    engine="http",
                    status="completed",
                    pages_fetched=0,
                    pages_unchanged=0,
                    pages_changed=0,
                    pages_blocked=0,
                    entities_extracted=0,
                    error_summary=None,
                    failure_logs_json='[{"message": "' + "m" * 1000 + '"}]',
                    started_at=now - timedelta(days=90 + i),
                    finished_at=now - timedelta(days=90 + i),
                )
            )
    # stale temp file
    tmp_dir = Path(settings.resolved_temp_dir)
    tmp_dir.mkdir(parents=True, exist_ok=True)
    stale = tmp_dir / "stale-download.tmp"
    stale.write_bytes(b"z" * 2048)
    import os

    old_ts = (now - timedelta(days=30)).timestamp()
    os.utime(stale, (old_ts, old_ts))
    fresh = tmp_dir / "fresh.tmp"
    fresh.write_bytes(b"y" * 10)

    summary = storage_summary(engine, settings)
    assert summary["web_intel_rows"]["web_intel_documents"] == 1

    dry = prune_storage(engine, settings, dry_run=True)
    assert dry["dry_run"] is True
    assert dry["actions"]["document_versions_excess"]["rows"] >= 8
    assert dry["actions"]["crawl_runs_expired"]["rows"] == 5
    assert dry["actions"]["temp_files_expired"]["rows"] == 1
    assert dry["protected_core_unchanged"] is True
    assert stale.exists()
    with engine.connect() as conn:
        assert (
            int(
                conn.execute(
                    select(func.count()).select_from(schema.web_intel_document_versions)
                ).scalar_one()
            )
            == max_versions + 8
        )

    applied = prune_storage(engine, settings, dry_run=False)
    assert applied["dry_run"] is False
    assert applied["protected_core_unchanged"] is True
    assert _core_counts(engine) == core_before
    assert not stale.exists()
    assert fresh.exists()
    with engine.connect() as conn:
        versions = conn.execute(
            select(
                schema.web_intel_document_versions.c.version_number,
                schema.web_intel_document_versions.c.text_excerpt,
            )
        ).all()
        assert len(versions) == max_versions
        assert sorted(int(v[0]) for v in versions) == list(range(103, 108))
        assert all(len(v[1]) <= settings.web_intel.max_text_excerpt_chars for v in versions)
        old_runs = conn.execute(
            select(func.count())
            .select_from(schema.web_intel_crawl_runs)
            .where(schema.web_intel_crawl_runs.c.started_at < now - timedelta(days=60))
        ).scalar_one()
        assert int(old_runs) == 0
        assert (
            int(
                conn.execute(
                    select(func.count()).select_from(schema.web_intel_documents)
                ).scalar_one()
            )
            == 1
        )

    again = prune_storage(engine, settings, dry_run=True)
    assert again["rows_affected"] == 0
    engine.dispose()


def test_storage_endpoints_via_api(tmp_path: Path) -> None:
    settings = load_settings(data_root=tmp_path / "data", env="test")
    engine = create_db_engine(settings)
    app = create_app(settings, engine=engine)
    with TestClient(app) as client:
        r = client.get("/api/v1/web-intel/storage")
        assert r.status_code == 200
        body = r.json()
        assert "top_tables" in body and body["retention_policy"]["max_versions_per_document"] == 5
        r = client.post("/api/v1/web-intel/storage/prune")
        assert r.status_code == 200
        assert r.json()["dry_run"] is True
    engine.dispose()


# ---------------------------------------------------------------------------
# Live-crawl bug fixes: feed item fragments, no placeholder docs, crawl locking, timeout
# ---------------------------------------------------------------------------

from datetime import timedelta  # noqa: E402

from sqlalchemy import text as sql_text  # noqa: E402

from bip.web_intel.compliance import canonicalize_url  # noqa: E402
from bip.web_intel.crawler import scrapy_subprocess_timeout_s  # noqa: E402
from bip.web_intel.extractors import feed_entry_synthetic_url, parse_feed  # noqa: E402

_LINKLESS_FEED = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Incident Feed</title>
<item><title>Bridge Exploit Drains Ethereum Vault</title>
<description>Attacker exploited the bridge smart contract and moved funds.</description>
<guid>incident-bridge-1</guid><pubDate>Mon, 21 Dec 2026 00:00:00 GMT</pubDate></item>
<item><title>Validator Key Compromise Incident</title>
<description>A validator signing key leak led to slashing and stolen rewards.</description>
<guid>incident-validator-2</guid><pubDate>Tue, 22 Dec 2026 00:00:00 GMT</pubDate></item>
<item><title>DeFi Protocol Hack Post-Mortem</title>
<description>Post-mortem of the exploit: attacker wallet drained liquidity pool.</description>
<guid>incident-defi-3</guid><pubDate>Wed, 23 Dec 2026 00:00:00 GMT</pubDate></item>
</channel></rss>"""


def _install_bugfix_routes(site: _FixtureSite) -> None:
    original = site.server.RequestHandlerClass

    class BugfixHandler(original):  # type: ignore[misc, valid-type]
        def do_GET(self) -> None:
            path = self.path.split("?", 1)[0]
            if path == "/linkless-feed.xml":
                self._send(200, "application/rss+xml", _LINKLESS_FEED)
                return
            if path == "/limited/page.html":
                self._send(429, "text/plain", "too many requests")
                return
            super().do_GET()

    site.server.RequestHandlerClass = BugfixHandler


def _doc_rows(engine: Any) -> list[Any]:
    with engine.connect() as conn:
        return list(
            conn.execute(
                select(
                    schema.web_intel_documents.c.id,
                    schema.web_intel_documents.c.canonical_url,
                    schema.web_intel_documents.c.access_status,
                    schema.web_intel_documents.c.title,
                )
            ).all()
        )


def test_feed_item_fragments_preserved_and_stored_as_distinct_documents(tmp_path: Path) -> None:
    feed = "https://rekt.news/rss/feed.xml"
    a = canonicalize_url(f"{feed}#item-1863358881697934970")
    b = canonicalize_url(f"{feed}#item-204059844868470485")
    assert a != b
    assert a.endswith("#item-1863358881697934970")
    assert b.endswith("#item-204059844868470485")
    # Ordinary page anchors are still stripped
    assert canonicalize_url("https://ethereum.org/developers/docs/#section") == (
        "https://ethereum.org/developers/docs"
    )
    assert canonicalize_url("https://example.org/page#item-") == "https://example.org/page"

    items = parse_feed(_LINKLESS_FEED)
    assert len(items) == 3
    assert all(not i["url"] for i in items)
    synth = [feed_entry_synthetic_url(feed, i) for i in items]
    assert len({canonicalize_url(u) for u in synth}) == 3
    assert synth == [feed_entry_synthetic_url(feed, i) for i in parse_feed(_LINKLESS_FEED)]

    for engine_name in ("scrapy", "http"):
        settings = load_settings(data_root=tmp_path / f"data_{engine_name}", env="test")
        engine = create_db_engine(settings)
        repo = Repository(engine)
        svc = WebIntelService(
            repo, settings, llm_provider=_FakeLLM(available=False), allow_private_hosts=True
        )
        with _FixtureSite() as site:
            _install_bugfix_routes(site)
            payload = _source_payload(f"linkless_{engine_name}", site.base_url, [])
            payload["feed_urls"] = [f"{site.base_url}/linkless-feed.xml"]
            payload["render_mode"] = engine_name
            svc.upsert_source(payload)
            run1 = svc.crawl_source(f"linkless_{engine_name}", engine_override=engine_name)
            assert run1["status"] == "completed", run1
            rows = _doc_rows(engine)
            assert len(rows) == 3, rows
            assert len({r.canonical_url for r in rows}) == 3
            assert all("#item-" in r.canonical_url for r in rows)
            titles = {r.title for r in rows}
            assert titles == {
                "Bridge Exploit Drains Ethereum Vault",
                "Validator Key Compromise Incident",
                "DeFi Protocol Hack Post-Mortem",
            }
            # Re-crawl: same stable synthetic ids -> no duplicates, nothing changed
            run2 = svc.crawl_source(f"linkless_{engine_name}", engine_override=engine_name)
            assert run2["pages_unchanged"] == 3, run2
            assert len(_doc_rows(engine)) == 3
        engine.dispose()


def test_blocked_and_failed_fetches_do_not_create_documents(tmp_path: Path) -> None:
    for engine_name in ("scrapy", "http"):
        settings = load_settings(data_root=tmp_path / f"data_{engine_name}", env="test")
        engine = create_db_engine(settings)
        repo = Repository(engine)
        svc = WebIntelService(
            repo, settings, llm_provider=_FakeLLM(available=False), allow_private_hosts=True
        )
        with _FixtureSite() as site:
            _install_bugfix_routes(site)
            key = f"blocked_{engine_name}"
            svc.upsert_source(
                _source_payload(
                    key,
                    site.base_url,
                    ["/gated/login.html", "/limited/page.html", "/broken/always-500.html"],
                )
            )
            run = svc.crawl_source(key, engine_override=engine_name)
            assert run["pages_blocked"] == 3, run
            assert run["status"] == "blocked"
            assert run["failure_count"] == 3
            statuses = {f["http_status"] for f in run["failure_logs"]}
            assert {403, 429, 500} <= statuses
            assert _doc_rows(engine) == []
            with engine.connect() as conn:
                assert (
                    conn.execute(
                        sql_text("SELECT count(*) FROM web_intel_document_versions")
                    ).scalar_one()
                    == 0
                )
                fts = conn.execute(
                    sql_text("SELECT count(*) FROM web_intel_documents_fts")
                ).scalar_one()
                assert fts == 0

            # Legacy placeholder rows (from before the fix) are removed by prune_storage
            src = svc.get_source(key)
            assert src is not None
            now = datetime.now(UTC)
            with engine.begin() as conn:
                conn.execute(
                    insert(schema.web_intel_documents).values(
                        source_id=int(src["id"]),
                        url=f"{site.base_url}/limited/page.html",
                        canonical_url=f"{site.base_url}/limited/page.html",
                        content_type=None,
                        http_status=429,
                        access_status="access_restricted",
                        title="[access_restricted] limited",
                        description="http_429_rate_limited",
                        author=None,
                        published_at=None,
                        text_content="",
                        metadata_json="{}",
                        links_json="[]",
                        tables_json="[]",
                        raw_evidence_excerpt="",
                        content_hash="0" * 64,
                        version_count=1,
                        ai_summary=None,
                        ai_provider=None,
                        first_seen_at=now,
                        last_fetched_at=now,
                        last_changed_at=now,
                    )
                )
            dry = prune_storage(engine, settings, dry_run=True)
            assert dry["actions"]["placeholder_documents_removed"]["rows"] == 1
            assert len(_doc_rows(engine)) == 1
            applied = prune_storage(engine, settings, dry_run=False)
            assert applied["actions"]["placeholder_documents_removed"]["rows"] == 1
            assert applied["protected_core_unchanged"] is True
            assert _doc_rows(engine) == []
        engine.dispose()


def test_concurrent_crawl_guard_skips_when_source_already_running(tmp_path: Path) -> None:
    settings = load_settings(data_root=tmp_path / "data", env="test")
    engine = create_db_engine(settings)
    repo = Repository(engine)
    svc = WebIntelService(
        repo, settings, llm_provider=_FakeLLM(available=False), allow_private_hosts=True
    )
    with _FixtureSite() as site:
        svc.upsert_source(_source_payload("lock_fixture", site.base_url, ["/docs/protocol.html"]))
        src = svc.get_source("lock_fixture")
        assert src is not None

        # 1. Another process/worker has an active running run recorded in the DB
        with engine.begin() as conn:
            active_id = int(
                conn.execute(
                    insert(schema.web_intel_crawl_runs)
                    .values(
                        source_id=int(src["id"]),
                        engine="http",
                        status="running",
                        pages_fetched=0,
                        pages_unchanged=0,
                        pages_changed=0,
                        pages_blocked=0,
                        entities_extracted=0,
                        error_summary=None,
                        started_at=datetime.now(UTC),
                        finished_at=None,
                    )
                    .returning(schema.web_intel_crawl_runs.c.id)
                ).scalar_one()
            )
        skipped = svc.crawl_source("lock_fixture", engine_override="http")
        assert skipped["status"] == "skipped_already_running"
        assert skipped["active_run_id"] == active_id
        assert skipped["run_id"] is None
        assert _doc_rows(engine) == []

        # 2. A stale 'running' run (crashed > 10 min ago) never deadlocks the source
        with engine.begin() as conn:
            conn.execute(
                schema.web_intel_crawl_runs.update()
                .where(schema.web_intel_crawl_runs.c.id == active_id)
                .values(started_at=datetime.now(UTC) - timedelta(minutes=30))
            )
        ok = svc.crawl_source("lock_fixture", engine_override="http")
        assert ok["status"] == "completed", ok
        with engine.connect() as conn:
            st = conn.execute(
                select(schema.web_intel_crawl_runs.c.status).where(
                    schema.web_intel_crawl_runs.c.id == active_id
                )
            ).scalar_one()
        assert st == "failed"

        # 3. In-process lock: concurrent thread holding the source lock -> clean skip
        from bip.web_intel.service import _source_crawl_lock

        lock = _source_crawl_lock("lock_fixture")
        assert lock.acquire(blocking=False)
        try:
            skipped2 = svc.crawl_source("lock_fixture", engine_override="http")
        finally:
            lock.release()
        assert skipped2["status"] == "skipped_already_running"
        assert skipped2["skip_reason"] == "in_process_lock_held"

        # Lock released afterwards
        again = svc.crawl_source("lock_fixture", engine_override="http")
        assert again["status"] == "completed"
    engine.dispose()


def test_scrapy_subprocess_timeout_formula() -> None:
    assert scrapy_subprocess_timeout_s(15) >= 105
    assert scrapy_subprocess_timeout_s(15) >= 120
    assert scrapy_subprocess_timeout_s(1) == 120
    assert scrapy_subprocess_timeout_s(30) == 180
    assert scrapy_subprocess_timeout_s(200) == 300

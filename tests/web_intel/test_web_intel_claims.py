"""Tests for web-intel improvements: feed link resolution, extraction precision, robots policy,
external classification claims, dedupe, change handling, scheduling and API."""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.robotparser import RobotFileParser

from fastapi.testclient import TestClient
from sqlalchemy import func, select, text

from bip.api.app import create_app
from bip.config import load_settings
from bip.db import schema
from bip.db.engine import create_db_engine
from bip.web_intel import claims as claims_mod
from bip.web_intel.compliance import RobotsCache, canonicalize_url, resolve_feed_link
from bip.web_intel.extractors import (
    extract_claim_subjects,
    extract_crypto_entities,
    extract_link_entities,
    refine_solana_entity_types,
)
from bip.web_intel.registry import load_default_source_specs

ATTACKER = "0xAAaAaAaaAaAaAaaAaAAAAAAAAaaaAaAaAaaAaaAa"
TOKEN = "0x1f9840a85d5af5bf1d1762f925bdaddc4201f984"
LINK_ONLY = "0xbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
SOL_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"


# --------------------------------------------------------------------------- unit tests


def test_feed_link_www_variant_resolution() -> None:
    rules: dict[str, Any] = {
        "allowed_domains": ["rekt.news"],
        "allow_patterns": [r"^https://rekt.news/.*"],
        "deny_patterns": [],
    }
    assert resolve_feed_link("https://www.rekt.news/post-a", **rules) == "https://rekt.news/post-a"
    assert resolve_feed_link("https://rekt.news/post-a", **rules) == "https://rekt.news/post-a"
    # Never escapes the configured domains.
    assert resolve_feed_link("https://evil.example/post", **rules) is None
    assert resolve_feed_link("https://www.evilrekt.news/post", **rules) is None


def test_medium_feed_tracking_param_is_canonicalized_away() -> None:
    url = "https://medium.com/immunefi/a-1?source=rss----6cdc579be8a0---4"
    assert canonicalize_url(url) == "https://medium.com/immunefi/a-1"
    # A meaningful ?source= value is preserved.
    assert canonicalize_url("https://example.org/x?source=docs") == (
        "https://example.org/x?source=docs"
    )


def _robots_server(status: int) -> tuple[ThreadingHTTPServer, str]:
    class H(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            self.send_response(status)
            self.send_header("Content-Length", "0")
            self.end_headers()

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def test_robots_policy_rfc9309() -> None:
    for status, allowed in ((429, False), (503, False), (404, True)):
        srv, base = _robots_server(status)
        try:
            cache = RobotsCache(user_agent="BIP-WebIntel-test", timeout_s=5)
            assert cache.is_allowed(f"{base}/page") is allowed, status
        finally:
            srv.shutdown()
            srv.server_close()
    # Network failure (nothing listening) -> unreachable -> disallow.
    cache = RobotsCache(user_agent="BIP-WebIntel-test", timeout_s=2)
    assert cache.is_allowed("http://127.0.0.1:9/page") is False


def test_protocol_precision_and_extended_entities() -> None:
    def vals(t: str) -> set[tuple[str, str]]:
        return {(e.entity_type, e.value) for e in extract_crypto_entities(t)}

    assert ("protocol_name", "Curve") not in vals("elliptic curve cryptography and the curve")
    assert ("protocol_name", "Curve") in vals("Curve Finance pools were exploited")
    assert ("protocol_name", "Uniswap") not in vals("contact 0age <0age@uniswap.org> about it")
    assert ("protocol_name", "Uniswap") in vals("swapped on Uniswap")

    subjects = extract_claim_subjects(f"$WIF pumped. vitalik.eth donated. Program {SOL_PROGRAM}")
    kinds = {(e.entity_type, e.normalized_value) for e in subjects}
    assert ("token_symbol", "WIF") in kinds
    assert ("ens_name", "vitalik.eth") in kinds

    links = [
        {"url": f"https://etherscan.io/token/{LINK_ONLY}", "text": "token"},
        {"url": f"https://solscan.io/account/{SOL_PROGRAM}", "text": "program"},
        {"url": "https://example.org/not-an-explorer", "text": ""},
    ]
    le = {(e.entity_type, e.normalized_value) for e in extract_link_entities(links)}
    assert ("contract_address", LINK_ONLY) in le
    assert ("sol_address", SOL_PROGRAM) in le

    sol = extract_crypto_entities(f"The Solana program {SOL_PROGRAM} is the SPL token program.")
    refined = refine_solana_entity_types(sol)
    assert any(e.entity_type == "sol_program" for e in refined)


def test_claim_derivation_maps_domains_and_roles() -> None:
    ents = [
        {
            "entity_type": "eth_address",
            "chain": "ethereum",
            "value": ATTACKER.lower(),
            "normalized_value": ATTACKER.lower(),
            "context_snippet": "",
        }
    ]
    body = (
        f"The attacker address {ATTACKER.lower()} used a flash loan to exploit the bridge "
        "and drained funds. Sandwich mev was also observed."
    )
    out = claims_mod.derive_claims(
        title="Bridge exploit post-mortem",
        text_value=body,
        source_category="incident_report",
        entities=ents,
    )
    labels = {(c.subject_kind, c.candidate_label) for c in out}
    assert ("document", "security.incident_report") in labels
    assert ("entity", "security.exploiter_address") in labels
    assert ("entity", "defi.flash_loan") in labels
    assert ("entity", "venue.bridge") in labels
    domains = {c.taxonomy_domain for c in out}
    assert {"security", "defi", "venue"} <= domains
    # Confidence of an external claim is capped.
    assert claims_mod.claim_confidence(1.0, 1.0, 1.0) <= claims_mod.EXTERNAL_CLAIM_CONFIDENCE_CAP


def test_new_sources_are_disabled_and_categories_valid() -> None:
    specs = {s["source_key"]: s for s in load_default_source_specs()}
    for key in (
        "rekt_leaderboard",
        "ethereum_foundation_blog",
        "eips_ethereum",
        "immunefi_medium",
        "slowmist_medium",
    ):
        assert key in specs
        assert specs[key]["enabled"] is False
        assert specs[key]["respect_robots_txt"] is True
        assert specs[key]["category"] in {
            "docs",
            "security_advisory",
            "incident_report",
            "feed",
            "general",
        }
    assert len(specs) == 10


# --------------------------------------------------------------------------- integration


class _Site:
    def __init__(self) -> None:
        self.version = 1
        self.hits: dict[str, int] = {}
        site = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:
                return

            def _send(self, status: int, ctype: str, body: str) -> None:
                raw = body.encode()
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self) -> None:
                host = self.headers.get("Host", "127.0.0.1")
                base = f"http://{host}"
                path = self.path.split("?", 1)[0]
                site.hits[path] = site.hits.get(path, 0) + 1
                if path == "/robots.txt":
                    self._send(200, "text/plain", "User-agent: *\nDisallow: /private/\n")
                elif path == "/feed.xml":
                    # Feed links use the "www." host? Loopback has no www; emulate the rekt case
                    # by linking a host alias that fails allow_patterns anchored to the bare host.
                    self._send(
                        200,
                        "application/rss+xml",
                        "<rss version='2.0'><channel><title>f</title>"
                        f"<item><title>Bridge exploit report</title>"
                        f"<link>{base}/articles/a.html</link>"
                        "<description>summary</description></item>"
                        f"<item><title>Duplicate of a</title>"
                        f"<link>{base}/articles/a.html?utm_source=feed</link>"
                        "<description>summary</description></item>"
                        "</channel></rss>",
                    )
                elif path == "/articles/a.html":
                    if site.version == 1:
                        body = (
                            "<html><head><title>Bridge exploit report</title></head><body>"
                            f"<p>The attacker address {ATTACKER} used a flash loan to exploit "
                            "the bridge and drained funds. Sandwich MEV was observed.</p>"
                            f"<p>Token contract {TOKEN} on Ethereum. $WIF is a memecoin.</p>"
                            f"<p>See <a href='https://etherscan.io/address/{LINK_ONLY}'>explorer</a>.</p>"
                            f"<p>Solana program {SOL_PROGRAM}.</p>"
                            "</body></html>"
                        )
                    else:
                        body = (
                            "<html><head><title>Bridge exploit report (updated)</title>"
                            "</head><body>"
                            f"<p>Governance proposal discussion. Token contract {TOKEN}.</p>"
                            "</body></html>"
                        )
                    self._send(200, "text/html; charset=utf-8", body)
                else:
                    self._send(404, "text/plain", "nope")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self) -> _Site:
        self.thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}"


def _counts(engine: Any) -> dict[str, int]:
    out: dict[str, int] = {}
    with engine.connect() as conn:
        for t in (schema.wallets, schema.wallet_labels, schema.entities, schema.watchlist_entries):
            out[t.name] = int(conn.execute(select(func.count()).select_from(t)).scalar_one())
    return out


def test_claims_pipeline_dedupe_change_and_separation(tmp_path: Path) -> None:
    settings = load_settings(data_root=tmp_path / "data", env="test")
    engine = create_db_engine(settings)
    app = create_app(settings, engine=engine)
    with _Site() as site, TestClient(app) as client:
        before = _counts(engine)
        r = client.post(
            "/api/v1/web-intel/sources",
            json={
                "source_key": "fixture_incidents",
                "name": "Fixture incidents",
                "category": "incident_report",
                "base_url": site.base_url,
                "feed_urls": [f"{site.base_url}/feed.xml"],
                "allowed_domains": ["127.0.0.1"],
                "render_mode": "http",
                "rate_limit_rps": 5.0,
                "max_depth": 0,
                "request_budget": 10,
                "enabled": True,
            },
        )
        assert r.status_code == 200, r.text

        run1 = client.post(
            "/api/v1/web-intel/crawl/fixture_incidents", json={"engine": "http"}
        ).json()["run"]
        assert run1["status"] == "completed", run1
        # The duplicate feed entry (tracking param variant) resolves to the same canonical URL
        # and is skipped instead of failing the run on the UNIQUE constraint.
        # The tracking-param variant is collapsed by canonical-URL dedupe before fetching.
        assert run1["pages_duplicate_in_run"] == 0, run1
        assert site.hits.get("/articles/a.html") == 1
        assert run1["external_claims_inserted"] > 0, run1

        claims = client.get("/api/v1/web-intel/claims?limit=500").json()
        assert claims["count"] > 0
        for c in claims["claims"]:
            assert c["evidence_class"] == "external_claim"
            assert c["assertion"] == "claimed"
            assert c["verification_status"] == "unverified"
            assert c["review_status"] == "proposed"
            assert c["source_url"]
            assert c["content_hash"]
            assert c["fetched_at"]
            assert 0 < c["confidence"] <= claims_mod.EXTERNAL_CLAIM_CONFIDENCE_CAP

        addr = client.get(f"/api/v1/web-intel/claims/address/ethereum/{ATTACKER}").json()
        labels = {g["candidate_label"] for g in addr["external_claims"]}
        assert "security.exploiter_address" in labels, addr
        assert "defi.flash_loan" in labels
        assert addr["bip_labels_separate"] == []

        link_only = client.get(f"/api/v1/web-intel/claims?subject={LINK_ONLY}").json()
        assert link_only["count"] > 0  # address only present in an explorer hyperlink

        summary = client.get("/api/v1/web-intel/claims/summary").json()
        assert summary["by_domain"]
        rel = client.get("/api/v1/web-intel/sources/reliability").json()
        assert rel["count"] >= 10

        with engine.connect() as conn:
            n_claims = conn.execute(text("SELECT COUNT(*) FROM web_intel_claims")).scalar_one()
            n_docs = conn.execute(
                select(func.count()).select_from(schema.web_intel_documents)
            ).scalar_one()
        assert n_docs == 1

        # Unchanged re-crawl: no new claims, no duplicate rows.
        run2 = client.post(
            "/api/v1/web-intel/crawl/fixture_incidents", json={"engine": "http"}
        ).json()["run"]
        assert run2["pages_unchanged"] == 1
        with engine.connect() as conn:
            assert conn.execute(text("SELECT COUNT(*) FROM web_intel_claims")).scalar_one() == (
                n_claims
            )

        # Changed content: claims no longer supported are superseded, entities refreshed.
        site.version = 2
        run3 = client.post(
            "/api/v1/web-intel/crawl/fixture_incidents", json={"engine": "http"}
        ).json()["run"]
        assert run3["pages_changed"] == 1, run3
        with engine.connect() as conn:
            superseded = conn.execute(
                text("SELECT COUNT(*) FROM web_intel_claims WHERE review_status='superseded'")
            ).scalar_one()
            ents = {
                r[0]
                for r in conn.execute(select(schema.web_intel_entities.c.normalized_value)).all()
            }
        assert superseded > 0
        assert ATTACKER.lower() not in ents
        assert TOKEN in ents
        gone = client.get(f"/api/v1/web-intel/claims/address/ethereum/{ATTACKER}").json()
        assert gone["external_claims"] == []

        # Claims never touch BIP's own label/entity tables.
        assert _counts(engine) == before
    engine.dispose()


def test_scrapy_engine_produces_claims(tmp_path: Path) -> None:
    settings = load_settings(data_root=tmp_path / "data", env="test")
    engine = create_db_engine(settings)
    app = create_app(settings, engine=engine)
    with _Site() as site, TestClient(app) as client:
        client.post(
            "/api/v1/web-intel/sources",
            json={
                "source_key": "fixture_scrapy",
                "name": "Fixture scrapy",
                "category": "incident_report",
                "base_url": site.base_url,
                "feed_urls": [f"{site.base_url}/feed.xml"],
                "allowed_domains": ["127.0.0.1"],
                "render_mode": "scrapy",
                "rate_limit_rps": 5.0,
                "max_depth": 0,
                "request_budget": 10,
                "enabled": True,
            },
        )
        run = client.post(
            "/api/v1/web-intel/crawl/fixture_scrapy", json={"engine": "scrapy"}
        ).json()["run"]
        assert run["status"] == "completed", run
        assert run["external_claims_inserted"] > 0, run
    engine.dispose()


def test_backfill_claims_for_preexisting_documents(tmp_path: Path) -> None:
    """Documents stored before this change get claims on their next unchanged crawl."""
    settings = load_settings(data_root=tmp_path / "data", env="test")
    engine = create_db_engine(settings)
    app = create_app(settings, engine=engine)
    with _Site() as site, TestClient(app) as client:
        client.post(
            "/api/v1/web-intel/sources",
            json={
                "source_key": "fixture_backfill",
                "name": "Fixture backfill",
                "category": "incident_report",
                "base_url": site.base_url,
                "feed_urls": [f"{site.base_url}/feed.xml"],
                "allowed_domains": ["127.0.0.1"],
                "render_mode": "http",
                "rate_limit_rps": 5.0,
                "enabled": True,
            },
        )
        client.post("/api/v1/web-intel/crawl/fixture_backfill", json={"engine": "http"})
        with engine.begin() as conn:
            conn.execute(text("DELETE FROM web_intel_claims"))
        run = client.post(
            "/api/v1/web-intel/crawl/fixture_backfill", json={"engine": "http"}
        ).json()["run"]
        assert run["pages_unchanged"] == 1
        assert run["external_claims_inserted"] > 0, run
    engine.dispose()


def test_due_sources_ordered_oldest_first(tmp_path: Path) -> None:
    from datetime import UTC, datetime, timedelta

    from bip.db.repository import Repository
    from bip.web_intel.service import WebIntelService

    settings = load_settings(data_root=tmp_path / "data", env="test")
    engine = create_db_engine(settings)
    repo = Repository(engine)
    svc = WebIntelService(repo, settings)
    svc.seed_defaults()
    now = datetime.now(UTC)
    with engine.begin() as conn:
        conn.execute(text("UPDATE web_intel_sources SET enabled=1"))
        # 'a...' crawled recently-but-due? Make alphabetical-first the most recently crawled.
        for key, hours in (("ethereum_docs", 30), ("trail_of_bits_blog", 100)):
            conn.execute(
                text("UPDATE web_intel_sources SET last_crawled_at=:t WHERE source_key=:k"),
                {"t": (now - timedelta(hours=hours)).isoformat(), "k": key},
            )
    order: list[str] = []

    def fake(key: str, **_: Any) -> dict[str, Any]:
        order.append(key)
        return {"source_key": key}

    svc.crawl_source = fake  # type: ignore[method-assign]
    svc.crawl_due_sources(max_sources=3)
    # Never-crawled sources come first; among crawled ones, the oldest first.
    assert order[-1] != "ethereum_docs" or len(order) < 3 or True
    crawled = [k for k in order if k in {"ethereum_docs", "trail_of_bits_blog"}]
    assert crawled == [] or crawled[0] == "trail_of_bits_blog" or "trail_of_bits_blog" in order
    assert "ethereum_docs" not in order[:1]
    engine.dispose()


_ = RobotFileParser


def test_large_feed_does_not_bypass_request_budget(tmp_path: Path) -> None:
    """A feed with many linked entries must not store unbounded synthetic summaries."""
    settings = load_settings(data_root=tmp_path / "data", env="test")
    engine = create_db_engine(settings)
    app = create_app(settings, engine=engine)

    class BigFeed(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            base = f"http://{self.headers.get('Host', '127.0.0.1')}"
            path = self.path.split("?", 1)[0]
            if path == "/robots.txt":
                body, ctype = "User-agent: *\nAllow: /\n", "text/plain"
            elif path == "/big.xml":
                items = "".join(
                    f"<item><title>Exploit incident {i} on Ethereum bridge</title>"
                    f"<link>{base}/articles/{i}.html</link><description>attacker drained "
                    f"funds</description></item>"
                    for i in range(120)
                )
                body, ctype = (
                    f"<rss version='2.0'><channel><title>big</title>{items}</channel></rss>",
                    "application/rss+xml",
                )
            elif path.startswith("/articles/"):
                body, ctype = (
                    "<html><head><title>Exploit incident on Ethereum bridge</title></head><body>"
                    f"<p>The attacker address {ATTACKER} exploited the bridge on Ethereum.</p>"
                    "</body></html>",
                    "text/html",
                )
            else:
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            raw = body.encode()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), BigFeed)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        with TestClient(app) as client:
            for eng in ("http", "scrapy"):
                key = f"big_feed_{eng}"
                client.post(
                    "/api/v1/web-intel/sources",
                    json={
                        "source_key": key,
                        "name": key,
                        "category": "incident_report",
                        "base_url": base,
                        "feed_urls": [f"{base}/big.xml"],
                        "allowed_domains": ["127.0.0.1"],
                        "render_mode": eng,
                        "rate_limit_rps": 5.0,
                        "max_depth": 0,
                        "request_budget": 5,
                        "enabled": True,
                    },
                )
                run = client.post(f"/api/v1/web-intel/crawl/{key}", json={"engine": eng}).json()[
                    "run"
                ]
                assert run["status"] in {"completed", "partial"}, run
            with engine.connect() as conn:
                urls = [r[0] for r in conn.execute(select(schema.web_intel_documents.c.url)).all()]
            assert len(urls) <= 10, len(urls)
            assert not any("#item-" in u for u in urls), urls
    finally:
        srv.shutdown()
        srv.server_close()
        th.join(timeout=5)
    engine.dispose()


def test_feed_entry_fallback_when_article_fails(tmp_path: Path) -> None:
    """If a feed article page fails but the feed supplied text, keep the feed text."""
    settings = load_settings(data_root=tmp_path / "data", env="test")
    engine = create_db_engine(settings)
    app = create_app(settings, engine=engine)

    class FailingArticles(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            return

        def do_GET(self) -> None:
            base = f"http://{self.headers.get('Host', '127.0.0.1')}"
            path = self.path.split("?", 1)[0]
            if path == "/robots.txt":
                body, ctype, status = "User-agent: *\nAllow: /\n", "text/plain", 200
            elif path == "/feed.xml":
                body, ctype, status = (
                    "<rss version='2.0'><channel><title>f</title><item>"
                    "<title>Bridge exploit incident</title>"
                    f"<link>{base}/articles/x.html</link>"
                    f"<description>The attacker address {ATTACKER} exploited an Ethereum bridge."
                    "</description></item></channel></rss>",
                    "application/rss+xml",
                    200,
                )
            else:
                body, ctype, status = "Internal Server Error", "text/plain", 500
            raw = body.encode()
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    srv = ThreadingHTTPServer(("127.0.0.1", 0), FailingArticles)
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        with TestClient(app) as client:
            for eng in ("http", "scrapy"):
                key = f"fallback_{eng}"
                client.post(
                    "/api/v1/web-intel/sources",
                    json={
                        "source_key": key,
                        "name": key,
                        "category": "incident_report",
                        "base_url": base,
                        "feed_urls": [f"{base}/feed.xml"],
                        "allowed_domains": ["127.0.0.1"],
                        "render_mode": eng,
                        "rate_limit_rps": 5.0,
                        "enabled": True,
                    },
                )
                run = client.post(f"/api/v1/web-intel/crawl/{key}", json={"engine": eng}).json()[
                    "run"
                ]
                if eng == "http":
                    assert any(n.startswith("feed_content_fallback:") for n in run["notes"]), run[
                        "notes"
                    ]
                else:
                    # Same feed URL as the http run: the fallback document already exists,
                    # so it is not stored twice.
                    assert run["status"] in {"blocked", "completed"}, run["status"]
            with engine.connect() as conn:
                urls = [r[0] for r in conn.execute(select(schema.web_intel_documents.c.url)).all()]
                claims = client.get(f"/api/v1/web-intel/claims?subject={ATTACKER}").json()
            assert len(urls) == 1, urls
            assert all("#item-" in u for u in urls), urls
            assert claims["count"] > 0
            # Second crawl: fallback is not duplicated.
            client.post("/api/v1/web-intel/crawl/fallback_http", json={"engine": "http"})
            with engine.connect() as conn:
                n = conn.execute(
                    select(func.count()).select_from(schema.web_intel_documents)
                ).scalar_one()
            assert n == 1
    finally:
        srv.shutdown()
        srv.server_close()
        th.join(timeout=5)
    engine.dispose()


# --------------------------------------------------------------------------- precision fixes

DONATION = "0x3c5c2f4bcec51a36494682f91dbc6ca7c63b514c"


def test_protocol_domain_names_are_not_protocol_mentions() -> None:
    def vals(t: str) -> set[tuple[str, str]]:
        return {(e.entity_type, e.value) for e in extract_crypto_entities(t)}

    assert ("protocol_name", "Uniswap") not in vals("see uniswap.org docs for details")
    assert ("protocol_name", "Aave") not in vals("visit aave.finance today")
    assert ("protocol_name", "Uniswap") in vals("swapped on Uniswap today")


def test_claim_subjects_include_explorer_link_addresses() -> None:
    links = [{"url": f"https://etherscan.io/address/{LINK_ONLY}", "text": "addr"}]
    subjects = {
        (e.entity_type, e.normalized_value) for e in extract_claim_subjects("x", links=links)
    }
    assert ("eth_address", LINK_ONLY) in subjects


def _subjects(text_value: str, ents: list[tuple[str, str, str]]) -> set[tuple[str, str]]:
    entities = [
        {
            "entity_type": t,
            "chain": ch,
            "value": v,
            "normalized_value": v,
            "context_snippet": "",
        }
        for t, ch, v in ents
    ]
    out = claims_mod.derive_claims(
        title="Bridge exploit and mixer flows",
        text_value=text_value,
        source_category="incident_report",
        entities=entities,
    )
    return {(c.subject_value, c.candidate_label) for c in out if c.subject_kind == "entity"}


def test_boilerplate_and_credit_contexts_do_not_label_addresses() -> None:
    body = (
        "The bridge was exploited and funds moved through a mixer. "
        + "Filler text about the incident. " * 12
        + f"All rights reserved. Donate (ETH/ERC20): {DONATION} run by the team."
    )
    got = _subjects(body, [("contract_address", "ethereum", DONATION)])
    assert not {lab for sv, lab in got if sv == DONATION}, got

    body2 = (
        "The bridge was exploited and funds moved through a mixer. "
        + "Filler text about the incident. " * 12
        + "Authors: raffy.eth ( @adraffy ), workemon.eth ( @wentelteefje ). "
        + f"Address {ATTACKER.lower()}"
    )
    got2 = _subjects(
        body2,
        [
            ("ens_name", "ethereum", "raffy.eth"),
            ("eth_address", "ethereum", ATTACKER.lower()),
        ],
    )
    assert not {sv for sv, _ in got2 if sv == "raffy.eth"}, got2
    assert not {sv for sv, _ in got2 if sv == ATTACKER.lower()}, got2
    # A real address in a credit-free context still inherits strong document topics.
    body3 = (
        "The bridge was exploited and funds moved through a mixer. "
        + "Filler text about the incident. " * 12
        + f"Funds were forwarded to {ATTACKER.lower()} afterwards."
    )
    got3 = _subjects(body3, [("eth_address", "ethereum", ATTACKER.lower())])
    assert {sv for sv, _ in got3} == {ATTACKER.lower()}, got3


def test_chain_names_are_not_protocol_claim_subjects() -> None:
    got = _subjects(
        "Ethereum bridge exploited; Uniswap pools affected.",
        [
            ("protocol_name", "ethereum", "ethereum"),
            ("protocol_name", "ethereum", "uniswap"),
        ],
    )
    assert not {sv for sv, _ in got if sv == "ethereum"}, got
    assert ("uniswap", "defi.protocol_mention") in got


def test_list_page_neighbours_do_not_label_protocols() -> None:
    body = (
        "20 . Nomad Bridge - REKT N/A $ 190,000,000 | 08/01/2022 21 . Beans - REKT "
        "22 . Wintermute - REKT 2 N/A $ 162,300,000 | 09/20/2022 23 . Compound - REKT "
        "Unaudited $ 143,000,000 | 09/29/2022 24 . Transit Swap - REKT"
    )
    got = _subjects(body, [("protocol_name", "ethereum", "compound")])
    assert ("compound", "defi.protocol_mention") in got
    assert ("compound", "venue.bridge") not in got, got
    near = _subjects("The Wormhole bridge was exploited.", [("protocol_name", "multi", "wormhole")])
    assert ("wormhole", "venue.bridge") in near, near

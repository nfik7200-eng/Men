"""Compliance, robots.txt, rate limiting, URL canonicalization, and access-restriction checks.

BIP's Web Intelligence Scraper NEVER bypasses CAPTCHAs, authentication, or access controls.
When a site returns 401/403/429 or a bot-challenge/login wall, we record the access status
cleanly and stop.
"""

from __future__ import annotations

import re
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass
from urllib.error import HTTPError
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen
from urllib.robotparser import RobotFileParser

from bip.core.exceptions import UnsafeURLError
from bip.security.url_validation import validate_url

_TRACKING_PARAMS = frozenset(
    {
        "utm_source",
        "utm_medium",
        "utm_campaign",
        "utm_term",
        "utm_content",
        "fbclid",
        "gclid",
        "ref",
    }
)

_CAPTCHA_MARKERS = (
    "cf-browser-verification",
    "challenge-platform",
    "g-recaptcha",
    "h-captcha",
    "hcaptcha",
    "recaptcha",
    "turnstile",
    "verify you are human",
    "captcha",
    "attention required! | cloudflare",
    "attention required",
    "just a moment...",
)

_AUTH_WALL_MARKERS = (
    "please log in to continue",
    "sign in to continue",
    "authentication required",
    "access denied",
    "unauthorized access",
)


def _is_feed_tracking_param(key: str, value: str) -> bool:
    """Medium-style RSS attribution (``?source=rss----<id>---<n>``) is tracking, not identity."""
    return key.lower() == "source" and value.lower().startswith("rss")


_FEED_ITEM_FRAGMENT_RE = re.compile(r"item-[A-Za-z0-9._~%-]+\Z")


def canonicalize_url(raw_url: str) -> str:
    """Normalize URL for deduplication: lowercase scheme/host, strip fragments & tracking params.

    Exception: synthetic feed-entry fragments of the form ``#item-<id>`` are preserved so
    RSS/Atom entries that have no individual link keep distinct canonical URLs.
    """
    parts = urlsplit(raw_url.strip())
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    port = parts.port
    default_port = (scheme == "http" and port == 80) or (scheme == "https" and port == 443)
    netloc = host if (port is None or default_port) else f"{host}:{port}"
    path = parts.path or "/"
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/")
    query_pairs = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=False)
        if k.lower() not in _TRACKING_PARAMS and not _is_feed_tracking_param(k, v)
    ]
    query_pairs.sort()
    query = urlencode(query_pairs)
    # Synthetic RSS/Atom entry identifiers (feed items without their own <link>) are the
    # only thing distinguishing those entries, so keep them; ordinary page anchors are dropped.
    fragment = parts.fragment if _FEED_ITEM_FRAGMENT_RE.match(parts.fragment or "") else ""
    return urlunsplit((scheme, netloc, path, query, fragment))


def validate_scrape_url(url: str, *, allow_private_hosts: bool = False) -> str:
    """Validate URL safety. Production requires public HTTPS/HTTP; tests may allow loopback."""
    parts = urlsplit(url.strip())
    if parts.scheme.lower() not in {"http", "https"}:
        raise UnsafeURLError(f"unsupported scheme for web intel: {parts.scheme!r}")
    if allow_private_hosts:
        if not parts.hostname:
            raise UnsafeURLError("URL must include a hostname")
        return url.strip()
    validate_url(url.strip(), allowed_schemes=frozenset({"https", "http"}))
    return url.strip()


def url_matches_rules(
    url: str,
    *,
    allowed_domains: Sequence[str],
    allow_patterns: Sequence[str],
    deny_patterns: Sequence[str],
) -> bool:
    """Check domain allowlist plus allow/deny regex rules."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if not host:
        return False
    if allowed_domains:
        domain_ok = any(
            host == d.lower() or host.endswith("." + d.lower())
            for d in allowed_domains
            if d.strip()
        )
        if not domain_ok:
            return False
    for pat in deny_patterns:
        if pat and re.search(pat, url):
            return False
    if allow_patterns:
        if not any(re.search(pat, url) for pat in allow_patterns if pat):
            return False
    return True


@dataclass(slots=True)
class AccessCheck:
    access_status: str  # 'ok' | 'access_restricted' | 'captcha_blocked' | 'error'
    reason: str | None = None


def detect_access_restriction(
    http_status: int | None,
    headers: dict[str, str] | None,
    body_text: str,
) -> AccessCheck:
    """Detect HTTP 401/403/429, CAPTCHA challenges, or login walls without bypassing them."""
    lower_body = (body_text or "")[:16_384].lower()
    if http_status == 429:
        return AccessCheck("access_restricted", "http_429_rate_limited")
    if http_status in {401, 403}:
        if any(m in lower_body for m in _CAPTCHA_MARKERS):
            return AccessCheck("captcha_blocked", f"http_{http_status}_captcha_challenge")
        return AccessCheck("access_restricted", f"http_{http_status}_access_restricted")
    if http_status is None or http_status >= 400:
        return AccessCheck("error", f"http_{http_status or 'network_error'}")

    if any(m in lower_body for m in _CAPTCHA_MARKERS) and len(body_text or "") < 40_000:
        return AccessCheck("captcha_blocked", "captcha_challenge_detected")
    if any(m in lower_body for m in _AUTH_WALL_MARKERS) and len(body_text or "") < 8_000:
        return AccessCheck("access_restricted", "authentication_wall_detected")
    return AccessCheck("ok", None)


class RobotsCache:
    """Thread-safe per-origin robots.txt fetcher and compliance checker."""

    def __init__(self, user_agent: str, timeout_s: float = 10.0) -> None:
        self._user_agent = user_agent
        self._timeout_s = timeout_s
        self._lock = threading.Lock()
        self._cache: dict[str, RobotFileParser] = {}

    def _origin(self, url: str) -> str:
        parts = urlsplit(url)
        return f"{parts.scheme}://{parts.netloc}"

    def _load(self, origin: str) -> RobotFileParser:
        parser = RobotFileParser()
        robots_url = f"{origin}/robots.txt"
        parser.set_url(robots_url)
        try:
            req = Request(robots_url, headers={"User-Agent": self._user_agent})
            with urlopen(req, timeout=self._timeout_s) as resp:  # noqa: S310
                status = getattr(resp, "status", 200)
                if status in {401, 403, 429}:
                    # 401/403: access restricted. 429: the host is rate limiting us, so do not
                    # assume permission; skip this origin for the rest of the crawl.
                    parser.disallow_all = True
                elif status >= 500:
                    # RFC 9309: unreachable robots.txt (5xx) means assume complete disallow.
                    parser.disallow_all = True
                elif status >= 400:
                    parser.allow_all = True
                else:
                    raw = resp.read(256_000).decode("utf-8", errors="replace")
                    parser.parse(raw.splitlines())
        except HTTPError as exc:
            code = int(exc.code)
            if code in {401, 403, 429} or code >= 500:
                parser.disallow_all = True
            else:
                # Other 4xx (e.g. 404 no robots.txt): RFC 9309 "unavailable" -> allow.
                parser.allow_all = True
        except Exception:
            # Network failure fetching robots.txt: RFC 9309 "unreachable" -> assume disallow.
            parser.disallow_all = True
        return parser

    def is_allowed(self, url: str) -> bool:
        origin = self._origin(url)
        with self._lock:
            parser = self._cache.get(origin)
        if parser is None:
            parser = self._load(origin)
            with self._lock:
                self._cache[origin] = parser
        return bool(parser.can_fetch(self._user_agent, url))

    def crawl_delay(self, url: str) -> float | None:
        origin = self._origin(url)
        with self._lock:
            parser = self._cache.get(origin)
        if parser is None:
            return None
        delay = parser.crawl_delay(self._user_agent)
        return float(delay) if delay is not None else None


class DomainRateLimiter:
    """Simple per-domain rate limiter enforcing minimum inter-request delay."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._last_request: dict[str, float] = {}

    def wait(self, url: str, rate_limit_rps: float, min_delay_s: float | None = None) -> None:
        host = (urlsplit(url).hostname or "").lower()
        delay = 1.0 / max(rate_limit_rps, 0.05)
        if min_delay_s is not None:
            delay = max(delay, min_delay_s)
        with self._lock:
            now = time.monotonic()
            prev = self._last_request.get(host)
            sleep_for = 0.0 if prev is None else max(0.0, (prev + delay) - now)
            self._last_request[host] = now + sleep_for
        if sleep_for > 0:
            time.sleep(min(sleep_for, 10.0))


def resolve_feed_link(
    link: str,
    *,
    allowed_domains: Sequence[str],
    allow_patterns: Sequence[str],
    deny_patterns: Sequence[str],
) -> str | None:
    """Return a crawlable URL for a feed item link, or None.

    Feeds often link the ``www.`` host while the source is configured for the apex host (or
    vice versa), and allow-patterns are frequently anchored to one of them, e.g.
    ``^https://rekt.news/.*`` never matches ``https://www.rekt.news/...``. When the link as
    given fails the source rules, the www/apex variant is tried, but only if that variant's
    host is itself within ``allowed_domains``. Nothing outside the configured domains is
    ever returned.
    """
    # Drop tracking parameters (e.g. Medium ``?source=rss-...``) before fetching: Medium's
    # robots.txt disallows ``/*/*source=``, so the raw feed link would be refused.
    link = canonicalize_url(link)
    candidates = [link]
    parts = urlsplit(link)
    host = (parts.hostname or "").lower()
    if host.startswith("www."):
        alt_host = host[4:]
    elif host:
        alt_host = "www." + host
    else:
        alt_host = ""
    if alt_host:
        netloc = alt_host if parts.port is None else f"{alt_host}:{parts.port}"
        candidates.append(
            urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))
        )
    for cand in candidates:
        if url_matches_rules(
            cand,
            allowed_domains=allowed_domains,
            allow_patterns=allow_patterns,
            deny_patterns=deny_patterns,
        ):
            return cand
    return None

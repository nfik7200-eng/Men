"""Zero-API-key market, DeFi, governance, and off-chain catalyst data providers.

All endpoints are free public APIs requiring zero credentials:
- DefiLlama (api.llama.fi, coins.llama.fi, yields.llama.fi, stablecoins.llama.fi)
- DexScreener (api.dexscreener.com) & GeckoTerminal (api.geckoterminal.com)
- Alternative.me Fear & Greed Index (api.alternative.me/fng/)
- Snapshot GraphQL (hub.snapshot.org/graphql)
- GitHub Atom release feeds (github.com/<owner>/<repo>/releases.atom) & RSS/Atom feeds

Uses TTL response caching and singleflight request coalescing to stay fast and polite.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

import urllib.error
import urllib.request

from bip.acquisition.feeds import parse_feed
from bip.core.logging import get_logger

log = get_logger("bip.sources.free_data")

USER_AGENT = 'BIP-FreeData/1.0 (+local-research; polite-cache)'

HttpFetcher = Callable[[str, str, dict[str, Any] | None, float], tuple[int, str, dict[str, str]]]


class FreeDataError(RuntimeError):
    """Raised when a free public data endpoint returns an error or invalid payload."""


def _default_http_fetch(
    method: str,
    url: str,
    json_body: dict[str, Any] | None,
    timeout_s: float,
) -> tuple[int, str, dict[str, str]]:
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json, application/atom+xml, application/xml, text/xml"}
    data = None
    if method.upper() == "POST" and json_body is not None:
        data = json.dumps(json_body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            return int(resp.status), resp.read().decode("utf-8", errors="replace"), dict(resp.headers.items())
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace") if hasattr(exc, "read") else ""
        return int(exc.code), body, dict(exc.headers.items()) if exc.headers else {}


@dataclass(slots=True)
class _CacheSlot:
    value: Any
    expires_at: float


@dataclass(slots=True)
class _Flight:
    event: threading.Event = field(default_factory=threading.Event)
    value: Any = None
    error: BaseException | None = None


class FreeDataHub:
    """Unified zero-key market, DeFi, governance, and release feed client with caching."""

    def __init__(
        self,
        *,
        fetcher: HttpFetcher | None = None,
        timeout_s: float = 12.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._fetcher = fetcher or _default_http_fetch
        self._timeout_s = timeout_s
        self._clock = clock
        self._lock = threading.Lock()
        self._cache: dict[str, _CacheSlot] = {}
        self._inflight: dict[str, _Flight] = {}
        self._stats = {'requests': 0, 'cache_hits': 0, 'coalesced': 0, 'errors': 0}

    def stats(self) -> dict[str, int]:
        with self._lock:
            return {**self._stats, 'cache_entries': len(self._cache)}

    def _cached_fetch(
        self,
        key_parts: Sequence[Any],
        ttl_s: float,
        loader: Callable[[], Any],
    ) -> Any:
        key = hashlib.sha256(json.dumps(list(key_parts), sort_keys=True).encode()).hexdigest()
        now = self._clock()
        flight: _Flight | None = None
        leader = False
        with self._lock:
            slot = self._cache.get(key)
            if slot is not None and slot.expires_at > now:
                self._stats['cache_hits'] += 1
                return slot.value
            existing = self._inflight.get(key)
            if existing is not None:
                self._stats['coalesced'] += 1
                flight = existing
            else:
                flight = _Flight()
                self._inflight[key] = flight
                leader = True

        if not leader and flight is not None:
            flight.event.wait(timeout=self._timeout_s * 2)
            if flight.error is not None:
                raise flight.error
            return flight.value

        assert flight is not None
        try:
            with self._lock:
                self._stats['requests'] += 1
            val = loader()
            with self._lock:
                if ttl_s > 0:
                    self._cache[key] = _CacheSlot(val, self._clock() + ttl_s)
                flight.value = val
                self._inflight.pop(key, None)
                flight.event.set()
            return val
        except BaseException as exc:
            with self._lock:
                self._stats['errors'] += 1
                flight.error = exc
                self._inflight.pop(key, None)
                flight.event.set()
            raise

    def _get_json(self, url: str) -> Any:
        status, body, _ = self._fetcher("GET", url, None, self._timeout_s)
        if status >= 400:
            raise FreeDataError(f"GET {url} returned HTTP {status}")
        try:
            return json.loads(body)
        except json.JSONDecodeError as exc:
            raise FreeDataError(f"invalid JSON from {url}: {exc}") from None

    def _post_json(self, url: str, payload: dict[str, Any]) -> Any:
        status, body, _ = self._fetcher("POST", url, payload, self._timeout_s)
        if status >= 400:
            raise FreeDataError(f"POST {url} returned HTTP {status}")
        try:
            return json.loads(body)
        except json.JSONDecodeError as exc:
            raise FreeDataError(f"invalid JSON from {url}: {exc}") from None

    # ---------------------------------------------------------------- DefiLlama

    def get_defillama_protocols(self, *, limit: int = 25, ttl_s: float = 300.0) -> list[dict[str, Any]]:
        def _load() -> list[dict[str, Any]]:
            data = self._get_json("https://api.llama.fi/protocols")
            if not isinstance(data, list):
                raise FreeDataError("DefiLlama protocols response was not a list")
            ordered = sorted(data, key=lambda x: float(x.get('tvl') or 0.0), reverse=True)
            return [
                {
                    "name": p.get("name"),
                    "slug": p.get("slug"),
                    "category": p.get("category"),
                    "chains": p.get("chains") or [],
                    "tvl": p.get("tvl"),
                    "change_1d": p.get("change_1d"),
                    "change_7d": p.get("change_7d"),
                }
                for p in ordered[: max(1, limit)]
            ]

        return self._cached_fetch(["defillama_protocols", limit], ttl_s, _load)

    def get_defillama_prices(self, coins: Sequence[str], *, ttl_s: float = 60.0) -> dict[str, dict[str, Any]]:
        """Fetch current token prices via coins.llama.fi (e.g. ['ethereum:0x...', 'coingecko:ethereum'])."""
        normalized = sorted({c.strip() for c in coins if c.strip()})
        if not normalized:
            return {}

        def _load() -> dict[str, dict[str, Any]]:
            joined = ",".join(quote(c, safe=":") for c in normalized)
            data = self._get_json(f"https://coins.llama.fi/prices/current/{joined}")
            raw_coins = data.get("coins") if isinstance(data, dict) else None
            return dict(raw_coins) if isinstance(raw_coins, dict) else {}

        return self._cached_fetch(["defillama_prices", normalized], ttl_s, _load)

    def get_defillama_yields(self, *, chain: str | None = None, limit: int = 20, ttl_s: float = 300.0) -> list[dict[str, Any]]:
        def _load() -> list[dict[str, Any]]:
            data = self._get_json("https://yields.llama.fi/pools")
            pools = data.get("data") if isinstance(data, dict) else None
            if not isinstance(pools, list):
                raise FreeDataError("DefiLlama yields response missing data list")
            if chain:
                want = chain.lower()
                pools = [p for p in pools if str(p.get("chain") or "").lower() == want]
            pools.sort(key=lambda p: float(p.get('tvlUsd') or 0.0), reverse=True)
            return [
                {
                    "pool": p.get("pool"),
                    "project": p.get("project"),
                    "chain": p.get("chain"),
                    "symbol": p.get("symbol"),
                    "tvl_usd": p.get("tvlUsd"),
                    "apy": p.get("apy"),
                }
                for p in pools[: max(1, limit)]
            ]

        return self._cached_fetch(["defillama_yields", chain, limit], ttl_s, _load)

    def get_defillama_stablecoins(self, *, limit: int = 15, ttl_s: float = 300.0) -> list[dict[str, Any]]:
        def _load() -> list[dict[str, Any]]:
            data = self._get_json("https://stablecoins.llama.fi/stablecoins?includePrices=true")
            assets = data.get("peggedAssets") if isinstance(data, dict) else None
            if not isinstance(assets, list):
                raise FreeDataError("DefiLlama stablecoins response missing peggedAssets")
            out = []
            for a in assets[: max(1, limit)]:
                circ = a.get("circulating") or {}
                out.append(
                    {
                        "name": a.get("name"),
                        "symbol": a.get("symbol"),
                        "peg_type": a.get("pegType"),
                        "price": a.get("price"),
                        "circulating_usd": circ.get("peggedUSD"),
                    }
                )
            return out

        return self._cached_fetch(["defillama_stablecoins", limit], ttl_s, _load)

    # ---------------------------------------------------------------- DexScreener & GeckoTerminal

    def get_dexscreener_token(self, token_address: str, *, ttl_s: float = 60.0) -> list[dict[str, Any]]:
        addr = token_address.strip()

        def _load() -> list[dict[str, Any]]:
            data = self._get_json(f"https://api.dexscreener.com/latest/dex/tokens/{quote(addr)}")
            pairs = data.get("pairs") if isinstance(data, dict) else None
            if not isinstance(pairs, list):
                return []
            return [
                {
                    "chain_id": p.get("chainId"),
                    "dex_id": p.get("dexId"),
                    "pair_address": p.get("pairAddress"),
                    "base_symbol": (p.get("baseToken") or {}).get("symbol"),
                    "quote_symbol": (p.get("quoteToken") or {}).get("symbol"),
                    "price_usd": p.get("priceUsd"),
                    "liquidity_usd": (p.get("liquidity") or {}).get("usd"),
                    "volume_24h_usd": (p.get("volume") or {}).get("h24"),
                    "price_change_24h": (p.get("priceChange") or {}).get("h24"),
                }
                for p in pairs[:20]
            ]

        return self._cached_fetch(["dexscreener_token", addr.lower()], ttl_s, _load)

    def get_geckoterminal_trending(self, network: str = "eth", *, ttl_s: float = 120.0) -> list[dict[str, Any]]:
        net = network.strip().lower()

        def _load() -> list[dict[str, Any]]:
            data = self._get_json(f"https://api.geckoterminal.com/api/v2/networks/{quote(net)}/trending_pools")
            rows = data.get("data") if isinstance(data, dict) else None
            if not isinstance(rows, list):
                return []
            out = []
            for item in rows[:20]:
                attrs = item.get("attributes") or {}
                out.append(
                    {
                        "id": item.get("id"),
                        "name": attrs.get("name"),
                        "address": attrs.get("address"),
                        "reserve_in_usd": attrs.get("reserve_in_usd"),
                        "volume_24h_usd": (attrs.get("volume_usd") or {}).get("h24"),
                        "price_change_24h": (attrs.get("price_change_percentage") or {}).get("h24"),
                    }
                )
            return out

        return self._cached_fetch(["geckoterminal_trending", net], ttl_s, _load)

    # ---------------------------------------------------------------- Alternative.me Fear & Greed


    def get_dexscreener_boosted_tokens(
        self, *, limit: int = 20, ttl_s: float = 120.0
    ) -> list[dict[str, Any]]:
        """Zero-key DexScreener top boosted / trending tokens."""
        url = "https://api.dexscreener.com/token-boosts/top/v1"
        raw = self._cached_fetch(["dexscreener_boosted", str(limit)], ttl_s, lambda: self._get_json(url))
        items = raw if isinstance(raw, list) else []
        out: list[dict[str, Any]] = []
        for item in items[:limit]:
            if not isinstance(item, dict):
                continue
            out.append(
                {
                    "chain_id": item.get("chainId"),
                    "token_address": item.get("tokenAddress"),
                    "amount": float(item.get("amount") or 0.0),
                    "total_amount": float(item.get("totalAmount") or 0.0),
                    "description": item.get("description"),
                    "url": item.get("url"),
                }
            )
        return out

    def get_geckoterminal_pool_trades(
        self, network: str, pool_address: str, *, limit: int = 30, ttl_s: float = 90.0
    ) -> list[dict[str, Any]]:
        """Zero-key GeckoTerminal recent DEX trades for a pool (includes tx_from_address)."""
        net = network.strip().lower()
        pool = pool_address.strip()
        url = f"https://api.geckoterminal.com/api/v2/networks/{net}/pools/{pool}/trades"
        raw = self._cached_fetch(
            ["geckoterminal_trades", net, pool, str(limit)], ttl_s, lambda: self._get_json(url)
        )
        data = raw.get("data") if isinstance(raw, dict) else []
        out: list[dict[str, Any]] = []
        for item in (data or [])[:limit]:
            if not isinstance(item, dict):
                continue
            attrs = item.get("attributes") or {}
            out.append(
                {
                    "tx_hash": attrs.get("tx_hash"),
                    "tx_from_address": attrs.get("tx_from_address"),
                    "kind": attrs.get("kind"),
                    "volume_in_usd": float(attrs.get("volume_in_usd") or 0.0),
                    "block_timestamp": attrs.get("block_timestamp"),
                    "from_token_address": attrs.get("from_token_address"),
                    "to_token_address": attrs.get("to_token_address"),
                }
            )
        return out

    def get_fear_greed(self, *, limit: int = 7, ttl_s: float = 600.0) -> list[dict[str, Any]]:
        def _load() -> list[dict[str, Any]]:
            data = self._get_json(f"https://api.alternative.me/fng/?limit={max(1, limit)}")
            rows = data.get("data") if isinstance(data, dict) else None
            if not isinstance(rows, list):
                raise FreeDataError("Alternative.me response missing data list")
            return [
                {
                    "value": int(r["value"]) if str(r.get("value", "")).isdigit() else None,
                    "classification": r.get("value_classification"),
                    "timestamp": r.get("timestamp"),
                }
                for r in rows
            ]

        return self._cached_fetch(["fear_greed", limit], ttl_s, _load)

    # ---------------------------------------------------------------- Snapshot GraphQL Governance

    def get_snapshot_proposals(
        self,
        spaces: Sequence[str],
        *,
        first: int = 15,
        state: str = 'all',
        ttl_s: float = 300.0,
    ) -> list[dict[str, Any]]:
        space_list = sorted({s.strip() for s in spaces if s.strip()})
        if not space_list:
            return []

        def _load() -> list[dict[str, Any]]:
            query = """
            query Proposals($spaces: [String!], $first: Int!, $state: String!) {
              proposals(
                first: $first,
                where: { space_in: $spaces, state: $state },
                orderBy: "created",
                orderDirection: desc
              ) {
                id title state created start end votes scores_total
                space { id name }
              }
            }
            """
            payload = {
                "query": query,
                "variables": {"spaces": space_list, "first": max(1, first), "state": state},
            }
            data = self._post_json("https://hub.snapshot.org/graphql", payload)
            proposals = ((data.get("data") or {}).get("proposals")) if isinstance(data, dict) else None
            if not isinstance(proposals, list):
                return []
            return [
                {
                    "id": p.get("id"),
                    "title": p.get("title"),
                    "state": p.get("state"),
                    "space": (p.get("space") or {}).get("id"),
                    "space_name": (p.get("space") or {}).get("name"),
                    "created": p.get("created"),
                    "end": p.get("end"),
                    "votes": p.get("votes"),
                    "scores_total": p.get("scores_total"),
                }
                for p in proposals
            ]

        return self._cached_fetch(["snapshot_proposals", space_list, first, state], ttl_s, _load)

    # ---------------------------------------------------------------- GitHub Atom Releases & RSS

    def get_github_releases(
        self,
        owner: str,
        repo: str,
        *,
        limit: int = 10,
        ttl_s: float = 600.0,
    ) -> list[dict[str, Any]]:
        """Fetch repository releases via GitHub Atom feed (zero API key, avoids REST 60/hr cap)."""
        url = f"https://github.com/{quote(owner.strip())}/{quote(repo.strip())}/releases.atom"
        return self.get_rss_feed(url, limit=limit, ttl_s=ttl_s)

    def get_rss_feed(self, url: str, *, limit: int = 15, ttl_s: float = 600.0) -> list[dict[str, Any]]:
        def _load() -> list[dict[str, Any]]:
            status, body, _ = self._fetcher("GET", url, None, self._timeout_s)
            if status >= 400:
                raise FreeDataError(f"GET {url} returned HTTP {status}")
            items = parse_feed(body.encode("utf-8"), source_url=url, request_id=hashlib.sha256(url.encode()).hexdigest()[:16])
            return [
                {
                    "title": it.title,
                    "link": it.link,
                    "guid": it.guid,
                    "published_at": it.published.isoformat() if hasattr(it.published, 'isoformat') else (str(it.published) if it.published else None),
                    "summary": (getattr(it, "summary", None) or getattr(it, "description", None) or "")[:300],
                    "source_url": url,
                }
                for it in items[: max(1, limit)]
            ]

        return self._cached_fetch(["rss_feed", url, limit], ttl_s, _load)

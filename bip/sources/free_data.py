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


    # ---------------------------------------------------------------- Blockscout REST v2 (free)

    _BLOCKSCOUT_BASES: dict[str, str] = {
        "ethereum": "https://eth.blockscout.com/api/v2",
        "base": "https://base.blockscout.com/api/v2",
        "arbitrum": "https://arbitrum.blockscout.com/api/v2",
        "optimism": "https://optimism.blockscout.com/api/v2",
    }

    _EVM_CHAIN_IDS: dict[str, int] = {
        "ethereum": 1,
        "optimism": 10,
        "bnb": 56,
        "polygon": 137,
        "base": 8453,
        "arbitrum": 42161,
    }

    def _blockscout_base(self, chain: str) -> str:
        key = chain.strip().lower()
        base = self._BLOCKSCOUT_BASES.get(key)
        if not base:
            raise FreeDataError(f"unsupported Blockscout chain: {chain}")
        return base

    def get_blockscout_address(
        self,
        address: str,
        *,
        chain: str = "ethereum",
        ttl_s: float = 300.0,
    ) -> dict[str, Any]:
        """Fetch address metadata & contract verification flags from Blockscout REST v2."""
        addr = address.strip()
        base = self._blockscout_base(chain)

        def _load() -> dict[str, Any]:
            data = self._get_json(f"{base}/addresses/{quote(addr)}")
            if not isinstance(data, dict):
                return {}
            coin_wei = data.get("coin_balance")
            try:
                balance_eth = float(coin_wei) / 1e18 if coin_wei is not None else 0.0
            except (TypeError, ValueError):
                balance_eth = 0.0
            return {
                "address": data.get("hash") or addr,
                "chain": chain.lower(),
                "is_contract": bool(data.get("is_contract", False)),
                "is_verified": bool(data.get("is_verified", False)),
                "is_scam": bool(data.get("is_scam", False)),
                "name": data.get("name"),
                "balance_native": balance_eth,
                "has_token_transfers": bool(data.get("has_token_transfers", False)),
                "has_tokens": bool(data.get("has_tokens", False)),
                "has_logs": bool(data.get("has_logs", False)),
                "creator_address": data.get("creator_address_hash"),
                "implementation_name": data.get("implementation_name"),
            }

        return self._cached_fetch(["blockscout_address", chain.lower(), addr.lower()], ttl_s, _load)

    def get_blockscout_address_counters(
        self,
        address: str,
        *,
        chain: str = "ethereum",
        ttl_s: float = 300.0,
    ) -> dict[str, Any]:
        """Fetch address transaction/transfer/gas counters from Blockscout REST v2."""
        addr = address.strip()
        base = self._blockscout_base(chain)

        def _load() -> dict[str, Any]:
            data = self._get_json(f"{base}/addresses/{quote(addr)}/counters")
            if not isinstance(data, dict):
                return {}
            def _to_int(val: Any) -> int:
                try:
                    return int(val)
                except (TypeError, ValueError):
                    return 0
            return {
                "address": addr,
                "chain": chain.lower(),
                "transactions_count": _to_int(data.get("transactions_count")),
                "token_transfers_count": _to_int(data.get("token_transfers_count")),
                "gas_usage_count": _to_int(data.get("gas_usage_count")),
                "validations_count": _to_int(data.get("validations_count")),
            }

        return self._cached_fetch(["blockscout_counters", chain.lower(), addr.lower()], ttl_s, _load)

    def get_blockscout_address_tokens(
        self,
        address: str,
        *,
        chain: str = "ethereum",
        limit: int = 25,
        ttl_s: float = 300.0,
    ) -> list[dict[str, Any]]:
        """Fetch ERC-20/NFT token balances from Blockscout REST v2."""
        addr = address.strip()
        base = self._blockscout_base(chain)

        def _load() -> list[dict[str, Any]]:
            data = self._get_json(f"{base}/addresses/{quote(addr)}/token-balances")
            items = data if isinstance(data, list) else (data.get("items") if isinstance(data, dict) else [])
            if not isinstance(items, list):
                return []
            out: list[dict[str, Any]] = []
            for row in items[: max(1, limit)]:
                tok = row.get("token") or {}
                out.append(
                    {
                        "token_address": tok.get("address") or tok.get("address_hash"),
                        "symbol": tok.get("symbol"),
                        "name": tok.get("name"),
                        "token_type": tok.get("type"),
                        "decimals": tok.get("decimals"),
                        "value": row.get("value"),
                    }
                )
            return out

        return self._cached_fetch(["blockscout_tokens", chain.lower(), addr.lower(), limit], ttl_s, _load)

    def get_blockscout_address_txs(
        self,
        address: str,
        *,
        chain: str = "ethereum",
        limit: int = 20,
        ttl_s: float = 180.0,
    ) -> list[dict[str, Any]]:
        """Fetch recent transactions for an address from Blockscout REST v2."""
        addr = address.strip()
        base = self._blockscout_base(chain)

        def _load() -> list[dict[str, Any]]:
            data = self._get_json(f"{base}/addresses/{quote(addr)}/transactions")
            items = data.get("items") if isinstance(data, dict) else []
            if not isinstance(items, list):
                return []
            out: list[dict[str, Any]] = []
            for tx in items[: max(1, limit)]:
                out.append(
                    {
                        "hash": tx.get("hash"),
                        "timestamp": tx.get("timestamp"),
                        "status": tx.get("status"),
                        "method": tx.get("method"),
                        "from": (tx.get("from") or {}).get("hash"),
                        "to": (tx.get("to") or {}).get("hash"),
                        "value": tx.get("value"),
                        "fee": (tx.get("fee") or {}).get("value"),
                    }
                )
            return out

        return self._cached_fetch(["blockscout_txs", chain.lower(), addr.lower(), limit], ttl_s, _load)

    # ---------------------------------------------------------------- Ethplorer (freekey)

    def get_ethplorer_address_info(
        self,
        address: str,
        *,
        ttl_s: float = 300.0,
    ) -> dict[str, Any]:
        """Fetch Ethereum address balance, lifetime tx count, contract metadata, and ERC-20 holdings."""
        addr = address.strip()

        def _load() -> dict[str, Any]:
            url = f"https://api.ethplorer.io/getAddressInfo/{quote(addr)}?apiKey=freekey"
            data = self._get_json(url)
            if not isinstance(data, dict):
                return {}
            eth_info = data.get("ETH") or {}
            contract_info = data.get("contractInfo") or {}
            token_info = data.get("tokenInfo") or {}
            tokens = data.get("tokens") or []
            price_obj = eth_info.get("price") if isinstance(eth_info.get("price"), dict) else {}
            eth_bal = float(eth_info.get("balance") or 0.0)
            eth_rate = float(price_obj.get("rate") or 0.0)
            token_usd_total = 0.0
            for t in tokens:
                ti = t.get("tokenInfo") or {}
                tp = ti.get("price") if isinstance(ti.get("price"), dict) else {}
                rate = float(tp.get("rate") or 0.0)
                if rate > 0:
                    try:
                        dec = int(ti.get("decimals") or 0)
                        raw = float(t.get("rawBalance") or t.get("balance") or 0.0)
                        bal = raw / (10 ** dec) if dec > 0 else raw
                        if bal < 1e12:  # guard against spoofed spam token supply
                            token_usd_total += min(bal * rate, 1e9)
                    except (TypeError, ValueError, OverflowError):
                        pass
            is_contract = bool(contract_info) or bool(token_info)
            return {
                "address": data.get("address") or addr,
                "chain": "ethereum",
                "is_contract": is_contract,
                "is_token_contract": bool(token_info),
                "creator_address": contract_info.get("creatorAddress"),
                "creation_timestamp": contract_info.get("timestamp"),
                "eth_balance": eth_bal,
                "eth_usd": round(eth_bal * eth_rate, 2) if eth_rate else 0.0,
                "tx_count": int(data.get("countTxs") or 0),
                "token_holdings_count": len(tokens),
                "token_usd_estimate": round(token_usd_total, 2),
                "token_symbol": token_info.get("symbol"),
                "token_holders": int(token_info.get("holdersCount") or 0) if token_info else 0,
            }

        return self._cached_fetch(["ethplorer_addr", addr.lower()], ttl_s, _load)

    def get_ethplorer_address_transactions(
        self,
        address: str,
        *,
        limit: int = 50,
        ttl_s: float = 300.0,
    ) -> list[dict[str, Any]]:
        """Fetch recent Ethereum transactions for an address via Ethplorer freekey."""
        addr = address.strip()
        bounded = max(1, min(int(limit), 50))

        def _load() -> list[dict[str, Any]]:
            url = f"https://api.ethplorer.io/getAddressTransactions/{quote(addr)}?apiKey=freekey&limit={bounded}"
            data = self._get_json(url)
            if not isinstance(data, list):
                return []
            out: list[dict[str, Any]] = []
            for tx in data:
                if not isinstance(tx, dict):
                    continue
                out.append(
                    {
                        "hash": str(tx.get("hash") or ""),
                        "timestamp": tx.get("timestamp"),
                        "from_address": str(tx.get("from") or "").lower(),
                        "to_address": str(tx.get("to") or "").lower(),
                        "value_eth": float(tx.get("value") or 0.0),
                        "success": bool(tx.get("success", True)),
                        "input": str(tx.get("input") or ""),
                    }
                )
            return out

        return self._cached_fetch(["ethplorer_txs", addr.lower(), str(bounded)], ttl_s, _load)

    def get_ethplorer_address_history(
        self,
        address: str,
        *,
        limit: int = 50,
        ttl_s: float = 300.0,
    ) -> list[dict[str, Any]]:
        """Fetch recent ERC-20 token transfer operations for an address via Ethplorer freekey."""
        addr = address.strip()
        bounded = max(1, min(int(limit), 50))

        def _load() -> list[dict[str, Any]]:
            url = f"https://api.ethplorer.io/getAddressHistory/{quote(addr)}?apiKey=freekey&limit={bounded}"
            data = self._get_json(url)
            if not isinstance(data, dict):
                return []
            ops = data.get("operations") or []
            out: list[dict[str, Any]] = []
            for op in ops:
                if not isinstance(op, dict):
                    continue
                ti = op.get("tokenInfo") or {}
                out.append(
                    {
                        "hash": str(op.get("transactionHash") or ""),
                        "timestamp": op.get("timestamp"),
                        "from_address": str(op.get("from") or "").lower(),
                        "to_address": str(op.get("to") or "").lower(),
                        "token_symbol": ti.get("symbol"),
                        "token_address": str(ti.get("address") or "").lower(),
                        "value_raw": str(op.get("value") or "0"),
                        "decimals": int(ti.get("decimals") or 0) if str(ti.get("decimals") or "").isdigit() else 0,
                    }
                )
            return out

        return self._cached_fetch(["ethplorer_hist", addr.lower(), str(bounded)], ttl_s, _load)

    # ---------------------------------------------------------------- Sourcify v2

    def get_sourcify_contract(
        self,
        address: str,
        *,
        chain: str = "ethereum",
        ttl_s: float = 900.0,
    ) -> dict[str, Any]:
        """Check free contract source verification status on Sourcify v2."""
        addr = address.strip()
        chain_id = self._EVM_CHAIN_IDS.get(chain.strip().lower(), 1)

        def _load() -> dict[str, Any]:
            url = f"https://sourcify.dev/server/v2/contract/{chain_id}/{quote(addr)}"
            status, body, _ = self._fetcher("GET", url, None, self._timeout_s)
            if status == 404:
                return {
                    "address": addr,
                    "chain": chain.lower(),
                    "chain_id": chain_id,
                    "verified": False,
                    "match": None,
                    "verified_at": None,
                }
            if status >= 400:
                raise FreeDataError(f"Sourcify returned HTTP {status}")
            data = json.loads(body) if body else {}
            match_val = data.get("match")
            return {
                "address": addr,
                "chain": chain.lower(),
                "chain_id": chain_id,
                "verified": match_val in {"exact_match", "match", "full_match", "partial_match"},
                "match": match_val,
                "creation_match": data.get("creationMatch"),
                "runtime_match": data.get("runtimeMatch"),
                "verified_at": data.get("verifiedAt"),
            }

        return self._cached_fetch(["sourcify_v2", chain_id, addr.lower()], ttl_s, _load)

    # ---------------------------------------------------------------- GoPlusLabs Security API

    def get_goplus_address_security(
        self,
        address: str,
        *,
        chain: str = "ethereum",
        ttl_s: float = 600.0,
    ) -> dict[str, Any]:
        """Query GoPlusLabs free address security API (phishing, mixer, blacklist, malicious flags)."""
        addr = address.strip()
        chain_id = self._EVM_CHAIN_IDS.get(chain.strip().lower(), 1)

        def _load() -> dict[str, Any]:
            url = f"https://api.gopluslabs.io/api/v1/address_security/{quote(addr)}?chain_id={chain_id}"
            data = self._get_json(url)
            res = (data.get("result") or {}) if isinstance(data, dict) else {}
            flag_keys = (
                "cybercrime",
                "money_laundering",
                "financial_crime",
                "darkweb_transactions",
                "phishing_activities",
                "fake_kyc",
                "blacklist_doubt",
                "stealing_attack",
                "blackmail_activities",
                "sanctioned",
                "malicious_mining_activities",
                "mixer",
                "honeypot_related_address",
            )
            active_flags = [k for k in flag_keys if str(res.get(k, "0")) == "1"]
            return {
                "address": addr,
                "chain": chain.lower(),
                "chain_id": chain_id,
                "is_contract": str(res.get("contract_address", "0")) == "1",
                "risk_flag_count": len(active_flags),
                "risk_flags": active_flags,
                "malicious_score": min(1.0, len(active_flags) / 3.0),
                "data_source": res.get("data_source"),
            }

        return self._cached_fetch(["goplus_addr_sec", chain_id, addr.lower()], ttl_s, _load)

    def get_goplus_token_security(
        self,
        token_address: str,
        *,
        chain: str = "ethereum",
        ttl_s: float = 600.0,
    ) -> dict[str, Any]:
        """Query GoPlusLabs free token security API (honeypot, mintable, tax, proxy, holder risk)."""
        addr = token_address.strip().lower()
        chain_id = self._EVM_CHAIN_IDS.get(chain.strip().lower(), 1)

        def _load() -> dict[str, Any]:
            url = f"https://api.gopluslabs.io/api/v1/token_security/{chain_id}?contract_addresses={quote(addr)}"
            data = self._get_json(url)
            res = ((data.get("result") or {}).get(addr)) if isinstance(data, dict) else None
            if not isinstance(res, dict):
                return {"address": addr, "chain": chain.lower(), "found": False}
            def _f(k: str) -> float:
                try:
                    return float(res.get(k) or 0.0)
                except (TypeError, ValueError):
                    return 0.0
            def _b(k: str) -> bool:
                return str(res.get(k, "0")) == "1"
            return {
                "address": addr,
                "chain": chain.lower(),
                "found": True,
                "token_name": res.get("token_name"),
                "token_symbol": res.get("token_symbol"),
                "is_open_source": _b("is_open_source"),
                "is_proxy": _b("is_proxy"),
                "is_mintable": _b("is_mintable"),
                "is_honeypot": _b("is_honeypot"),
                "can_take_back_ownership": _b("can_take_back_ownership"),
                "owner_change_balance": _b("owner_change_balance"),
                "hidden_owner": _b("hidden_owner"),
                "cannot_sell_all": _b("cannot_sell_all"),
                "buy_tax": _f("buy_tax"),
                "sell_tax": _f("sell_tax"),
                "holder_count": int(_f("holder_count")),
                "lp_holder_count": int(_f("lp_holder_count")),
            }

        return self._cached_fetch(["goplus_tok_sec", chain_id, addr], ttl_s, _load)

    # ---------------------------------------------------------------- RugCheck.xyz (Solana)

    def get_rugcheck_solana_token(
        self,
        mint: str,
        *,
        ttl_s: float = 600.0,
    ) -> dict[str, Any]:
        """Fetch free Solana token rug-risk summary from RugCheck.xyz."""
        m = mint.strip()

        def _load() -> dict[str, Any]:
            url = f"https://api.rugcheck.xyz/v1/tokens/{quote(m)}/report/summary"
            data = self._get_json(url)
            if not isinstance(data, dict):
                return {}
            risks = data.get("risks") or []
            return {
                "mint": m,
                "chain": "solana",
                "token_program": data.get("tokenProgram"),
                "token_type": data.get("tokenType"),
                "score": float(data.get("score") or 0.0),
                "score_normalised": float(data.get("score_normalised") or 0.0),
                "lp_locked_pct": float(data.get("lpLockedPct") or 0.0),
                "risk_count": len(risks) if isinstance(risks, list) else 0,
                "risk_names": [r.get("name") for r in risks[:8] if isinstance(r, dict)],
            }

        return self._cached_fetch(["rugcheck_sol", m], ttl_s, _load)

    # ---------------------------------------------------------------- DefiLlama Chains & CoinGecko Public

    def get_defillama_chains(self, *, limit: int = 50, ttl_s: float = 600.0) -> list[dict[str, Any]]:
        """Fetch chain TVL rankings from DefiLlama (zero API key)."""
        def _load() -> list[dict[str, Any]]:
            data = self._get_json("https://api.llama.fi/v2/chains")
            if not isinstance(data, list):
                return []
            ordered = sorted(data, key=lambda c: float(c.get("tvl") or 0.0), reverse=True)
            return [
                {
                    "name": c.get("name"),
                    "token_symbol": c.get("tokenSymbol"),
                    "gecko_id": c.get("gecko_id"),
                    "tvl": float(c.get("tvl") or 0.0),
                }
                for c in ordered[: max(1, limit)]
            ]

        return self._cached_fetch(["defillama_chains", limit], ttl_s, _load)

    def get_coingecko_markets(
        self,
        *,
        limit: int = 30,
        vs_currency: str = "usd",
        ttl_s: float = 300.0,
    ) -> list[dict[str, Any]]:
        """Fetch free public CoinGecko market data (no API key required)."""
        per_page = max(1, min(limit, 100))

        def _load() -> list[dict[str, Any]]:
            url = (
                f"https://api.coingecko.com/api/v3/coins/markets"
                f"?vs_currency={quote(vs_currency)}&order=market_cap_desc&per_page={per_page}&page=1"
            )
            data = self._get_json(url)
            if not isinstance(data, list):
                return []
            return [
                {
                    "id": c.get("id"),
                    "symbol": c.get("symbol"),
                    "name": c.get("name"),
                    "current_price": float(c.get("current_price") or 0.0),
                    "market_cap": float(c.get("market_cap") or 0.0),
                    "total_volume": float(c.get("total_volume") or 0.0),
                    "price_change_percentage_24h": float(c.get("price_change_percentage_24h") or 0.0),
                    "market_cap_rank": c.get("market_cap_rank"),
                }
                for c in data
            ]

        return self._cached_fetch(["coingecko_markets", vs_currency, per_page], ttl_s, _load)

    # ---------------------------------------------------------------- Unified Non-RPC Address Enricher

    def enrich_evm_address(
        self,
        address: str,
        *,
        chain: str = "ethereum",
        try_blockscout: bool = False,
    ) -> dict[str, Any]:
        """Enrich an EVM address using zero-key non-RPC providers (Ethplorer, Sourcify, GoPlus, optional Blockscout)."""
        addr = address.strip()
        chain_l = chain.strip().lower()
        sources_used: list[str] = []
        raw: dict[str, Any] = {}
        features: dict[str, Any] = {
            "is_contract": None,
            "is_token_contract": 0.0,
            "contract_verified": 0.0,
            "native_balance": 0.0,
            "external_tx_count": 0.0,
            "token_holdings_count": 0.0,
            "token_usd_estimate": 0.0,
            "goplus_risk_flag_count": 0.0,
            "goplus_malicious_score": 0.0,
        }

        if try_blockscout and chain_l in self._BLOCKSCOUT_BASES:
            try:
                bs = self.get_blockscout_address(addr, chain=chain_l)
                raw["blockscout"] = bs
                sources_used.append("blockscout")
                features["is_contract"] = 1.0 if bs.get("is_contract") else 0.0
                features["contract_verified"] = 1.0 if bs.get("is_verified") else 0.0
                features["native_balance"] = float(bs.get("balance_native") or 0.0)
                try:
                    cnt = self.get_blockscout_address_counters(addr, chain=chain_l)
                    raw["blockscout_counters"] = cnt
                    features["external_tx_count"] = float(cnt.get("transactions_count") or 0.0)
                except FreeDataError:
                    pass
            except FreeDataError:
                pass

        if chain_l == "ethereum" and "blockscout" not in sources_used:
            try:
                ep = self.get_ethplorer_address_info(addr)
                if ep:
                    raw["ethplorer"] = ep
                    sources_used.append("ethplorer")
                    features["is_contract"] = 1.0 if ep.get("is_contract") else 0.0
                    features["is_token_contract"] = 1.0 if ep.get("is_token_contract") else 0.0
                    features["native_balance"] = float(ep.get("eth_balance") or 0.0)
                    features["external_tx_count"] = float(ep.get("tx_count") or 0.0)
                    features["token_holdings_count"] = float(ep.get("token_holdings_count") or 0.0)
                    features["token_usd_estimate"] = float(ep.get("token_usd_estimate") or 0.0)
            except FreeDataError:
                pass

        if features["is_contract"] in (1.0, None):
            try:
                sc = self.get_sourcify_contract(addr, chain=chain_l)
                raw["sourcify"] = sc
                sources_used.append("sourcify")
                if sc.get("verified"):
                    features["contract_verified"] = 1.0
                    features["is_contract"] = 1.0
            except FreeDataError:
                pass

        try:
            gp = self.get_goplus_address_security(addr, chain=chain_l)
            raw["goplus"] = gp
            sources_used.append("goplus")
            features["goplus_risk_flag_count"] = float(gp.get("risk_flag_count") or 0.0)
            features["goplus_malicious_score"] = float(gp.get("malicious_score") or 0.0)
            if features["is_contract"] is None and "is_contract" in gp:
                features["is_contract"] = 1.0 if gp.get("is_contract") else 0.0
        except FreeDataError:
            pass

        return {
            "address": addr,
            "chain": chain_l,
            "sources_used": sources_used,
            "features": features,
            "raw": raw,
        }

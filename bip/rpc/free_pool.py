"""Free multi-endpoint EVM RPC failover pool with health scoring, circuit breaking, and caching.

Supports Ethereum, Base, Arbitrum, and BNB Chain using keyless public RPC endpoints so BIP
can operate reliably at zero API cost without stalling on 429 or budget_exhausted errors.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import urllib.error
import urllib.request

from bip.core.logging import get_logger

log = get_logger("bip.rpc.free_pool")

DEFAULT_FREE_RPC_ENDPOINTS: dict[str, tuple[tuple[str, str, float], ...]] = {
    "ethereum": (
        ("publicnode-eth", "https://ethereum-rpc.publicnode.com", 4.0),
        ("llamarpc-eth", "https://eth.llamarpc.com", 4.0),
        ("drpc-public-eth", "https://eth.drpc.org", 4.0),
        ("onerpc-eth", "https://1rpc.io/eth", 3.0),
    ),
    "base": (
        ("base-mainnet-public", "https://mainnet.base.org", 4.0),
        ("publicnode-base", "https://base-rpc.publicnode.com", 4.0),
        ("llamarpc-base", "https://base.llamarpc.com", 4.0),
        ("drpc-public-base", "https://base.drpc.org", 4.0),
    ),
    "arbitrum": (
        ("arbitrum-one-public", "https://arb1.arbitrum.io/rpc", 4.0),
        ("publicnode-arb", "https://arbitrum-one-rpc.publicnode.com", 4.0),
        ("drpc-public-arb", "https://arbitrum.drpc.org", 4.0),
        ("onerpc-arb", "https://1rpc.io/arb", 3.0),
    ),
    "bnb": (
        ("bnb-public", "https://bsc-dataseed.binance.org", 4.0),
        ("publicnode-bnb", "https://bsc-rpc.publicnode.com", 4.0),
        ("drpc-public-bnb", "https://bsc.drpc.org", 4.0),
        ("onerpc-bnb", "https://1rpc.io/bnb", 3.0),
    ),
}

DEFAULT_CACHE_TTL_S: dict[str, float] = {
    "eth_chainId": 3600.0,
    "eth_getCode": 600.0,
    "eth_getTransactionReceipt": 600.0,
    "eth_getTransactionByHash": 300.0,
    "eth_getBlockByNumber": 120.0,
    "eth_blockNumber": 4.0,
}


class FreeRpcPoolError(RuntimeError):
    """Raised when every endpoint in the free RPC pool fails for a request."""


class RateLimitOrBudgetError(RuntimeError):
    """Raised by a transport when an endpoint returns HTTP 429 or budget_exhausted."""

    def __init__(self, message: str, *, retry_after_s: float | None = None) -> None:
        super().__init__(message)
        self.retry_after_s = retry_after_s


@dataclass(slots=True)
class EndpointHealth:
    provider_id: str
    url: str
    max_rps: float = 4.0
    successes: int = 0
    failures: int = 0
    consecutive_failures: int = 0
    rate_limit_hits: int = 0
    ewma_latency_ms: float = 150.0
    circuit_open_until: float = 0.0
    backoff_until: float = 0.0
    last_call_ts: float = 0.0
    last_error: str | None = None

    def is_available(self, now: float) -> bool:
        return now >= self.circuit_open_until and now >= self.backoff_until

    def score(self, now: float) -> float:
        """Higher is better: combines reliability, latency, and penalty for recent errors."""
        total = self.successes + self.failures
        success_rate = (self.successes + 2.0) / (total + 2.0)
        latency_factor = 1.0 / (1.0 + max(1.0, self.ewma_latency_ms) / 500.0)
        penalty = 0.5 ** self.consecutive_failures
        if now < self.circuit_open_until or now < self.backoff_until:
            return 0.0
        return round(success_rate * 0.65 + latency_factor * 0.35, 6) * penalty

    def snapshot(self, now: float) -> dict[str, Any]:
        return {
            "provider_id": self.provider_id,
            "url": self.url,
            "score": round(self.score(now), 4),
            "available": self.is_available(now),
            "successes": self.successes,
            "failures": self.failures,
            "consecutive_failures": self.consecutive_failures,
            "rate_limit_hits": self.rate_limit_hits,
            "ewma_latency_ms": round(self.ewma_latency_ms, 2),
            "circuit_open": now < self.circuit_open_until,
            "last_error": self.last_error,
        }


@dataclass(slots=True)
class _CacheEntry:
    value: Any
    expires_at: float
    provider_id: str


@dataclass(slots=True)
class _InFlight:
    event: threading.Event = field(default_factory=threading.Event)
    value: Any = None
    provider_id: str = ''
    error: BaseException | None = None


RpcTransport = Callable[[str, dict[str, Any], float], dict[str, Any]]


def _default_http_transport(url: str, payload: dict[str, Any], timeout_s: float) -> dict[str, Any]:
    body = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json", "User-Agent": "BIP-FreeRpcPool/1.0"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        if exc.code == 429:
            retry_raw = exc.headers.get("Retry-After") if exc.headers else None
            retry_s = float(retry_raw) if retry_raw and retry_raw.isdigit() else None
            raise RateLimitOrBudgetError("HTTP 429 rate limited", retry_after_s=retry_s) from None
        raise
    if not isinstance(data, dict):
        raise RuntimeError("JSON-RPC response was not a JSON object")
    if "error" in data and data["error"] is not None:
        err = data["error"]
        msg = str(err.get("message", err)) if isinstance(err, dict) else str(err)
        if any(tok in msg.lower() for tok in ("rate limit", "too many", "budget_exhausted", "quota", "429")):
            raise RateLimitOrBudgetError(msg)
        raise RuntimeError(f'JSON-RPC error: {msg}')
    return data


class FreeRpcPool:
    """Health-scored round-robin + circuit-breaker failover pool for free EVM RPCs."""

    def __init__(
        self,
        endpoints_by_chain: dict[str, tuple[tuple[str, str, float], ...]] | None = None,
        *,
        transport: RpcTransport | None = None,
        timeout_s: float = 10.0,
        failure_threshold: int = 3,
        circuit_cooldown_s: float = 30.0,
        cache_ttls: dict[str, float] | None = None,
        clock: Callable[[], float] = time.monotonic,
        on_circuit_open: Callable[[str, str, str], None] | None = None,
    ) -> None:
        src = endpoints_by_chain or DEFAULT_FREE_RPC_ENDPOINTS
        self._endpoints: dict[str, list[EndpointHealth]] = {
            chain: [EndpointHealth(pid, url, rps) for pid, url, rps in eps]
            for chain, eps in src.items()
        }
        self._transport = transport or _default_http_transport
        self._timeout_s = timeout_s
        self._failure_threshold = max(1, failure_threshold)
        self._circuit_cooldown_s = max(1.0, circuit_cooldown_s)
        self._cache_ttls = dict(DEFAULT_CACHE_TTL_S if cache_ttls is None else cache_ttls)
        self._clock = clock
        self._on_circuit_open = on_circuit_open
        self._lock = threading.Lock()
        self._rr_index: dict[str, int] = {}
        self._cache: dict[str, _CacheEntry] = {}
        self._inflight: dict[str, _InFlight] = {}
        self._cache_hits = 0
        self._coalesced_hits = 0
        self._rpc_id = 0

    def chains(self) -> list[str]:
        return sorted(self._endpoints.keys())

    def health_snapshot(self, chain: str | None = None) -> dict[str, Any]:
        now = self._clock()
        with self._lock:
            targets = [chain] if chain else sorted(self._endpoints.keys())
            return {
                "chains": {
                    c: [ep.snapshot(now) for ep in self._endpoints.get(c, [])]
                    for c in targets
                },
                "cache_entries": len(self._cache),
                "cache_hits": self._cache_hits,
                "coalesced_hits": self._coalesced_hits,
            }

    def _cache_key(self, chain: str, method: str, params: list[Any]) -> str:
        raw = json.dumps([chain, method, params], sort_keys=True, separators=(',', ':'))
        return hashlib.sha256(raw.encode()).hexdigest()

    def _ttl_for(self, method: str, params: list[Any]) -> float:
        if method == "eth_getBlockByNumber" and params and params[0] in ("latest", "pending", "safe"):
            return 4.0
        return self._cache_ttls.get(method, 0.0)

    def _ordered_candidates(self, chain: str) -> list[EndpointHealth]:
        eps = self._endpoints.get(chain)
        if not eps:
            raise FreeRpcPoolError(f"no free RPC endpoints configured for chain {chain!r}")
        now = self._clock()
        idx = self._rr_index.get(chain, 0) % len(eps)
        self._rr_index[chain] = (idx + 1) % len(eps)
        rotated = eps[idx:] + eps[:idx]
        available = [e for e in rotated if e.is_available(now)]
        if available:
            available.sort(key=lambda e: -e.score(now))
            return available
        # Half-open probe fallback: try the endpoint whose circuit expires soonest
        return sorted(rotated, key=lambda e: max(e.circuit_open_until, e.backoff_until))

    def call(self, chain: str, method: str, params: list[Any] | None = None) -> tuple[Any, str]:
        """Execute a read-only JSON-RPC call with caching, coalescing, and failover."""
        params_list = list(params or [])
        ttl = self._ttl_for(method, params_list)
        key = self._cache_key(chain, method, params_list)
        now = self._clock()

        flight: _InFlight | None = None
        leader = False
        with self._lock:
            if ttl > 0:
                entry = self._cache.get(key)
                if entry is not None and entry.expires_at > now:
                    self._cache_hits += 1
                    return entry.value, entry.provider_id
            existing = self._inflight.get(key)
            if existing is not None:
                self._coalesced_hits += 1
                flight = existing
            else:
                flight = _InFlight()
                self._inflight[key] = flight
                leader = True

        if not leader and flight is not None:
            flight.event.wait(timeout=self._timeout_s * 2)
            if flight.error is not None:
                raise flight.error
            return flight.value, flight.provider_id

        assert flight is not None
        try:
            value, provider_id = self._execute_with_failover(chain, method, params_list)
            with self._lock:
                if ttl > 0:
                    self._cache[key] = _CacheEntry(value, self._clock() + ttl, provider_id)
                flight.value = value
                flight.provider_id = provider_id
                self._inflight.pop(key, None)
                flight.event.set()
            return value, provider_id
        except BaseException as exc:
            with self._lock:
                flight.error = exc
                self._inflight.pop(key, None)
                flight.event.set()
            raise

    def _execute_with_failover(self, chain: str, method: str, params: list[Any]) -> tuple[Any, str]:
        with self._lock:
            candidates = self._ordered_candidates(chain)
            self._rpc_id += 1
            req_id = self._rpc_id
        payload = {"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}
        errors: list[str] = []

        for ep in candidates:
            start = self._clock()
            try:
                resp = self._transport(ep.url, payload, self._timeout_s)
                elapsed_ms = max(0.1, (self._clock() - start) * 1000.0)
                with self._lock:
                    ep.successes += 1
                    ep.consecutive_failures = 0
                    ep.ewma_latency_ms = ep.ewma_latency_ms * 0.7 + elapsed_ms * 0.3
                    ep.last_call_ts = self._clock()
                    ep.last_error = None
                return resp.get("result"), ep.provider_id
            except RateLimitOrBudgetError as exc:
                now = self._clock()
                tripped = False
                with self._lock:
                    ep.failures += 1
                    ep.rate_limit_hits += 1
                    ep.consecutive_failures += 1
                    ep.last_error = str(exc)
                    backoff = exc.retry_after_s or min(60.0, 2.0 ** min(ep.consecutive_failures, 5))
                    ep.backoff_until = now + backoff
                    if ep.consecutive_failures >= self._failure_threshold:
                        ep.circuit_open_until = now + self._circuit_cooldown_s
                        tripped = True
                errors.append(f'{ep.provider_id}: rate_limited ({exc})')
                if tripped and self._on_circuit_open is not None:
                    self._on_circuit_open(chain, ep.provider_id, str(exc))
            except Exception as exc:  # noqa: BLE001
                now = self._clock()
                tripped = False
                with self._lock:
                    ep.failures += 1
                    ep.consecutive_failures += 1
                    ep.last_error = str(exc)
                    if ep.consecutive_failures >= self._failure_threshold:
                        ep.circuit_open_until = now + self._circuit_cooldown_s
                        tripped = True
                errors.append(f'{ep.provider_id}: {exc}')
                if tripped and self._on_circuit_open is not None:
                    self._on_circuit_open(chain, ep.provider_id, str(exc))

        raise FreeRpcPoolError(f"all free RPC endpoints failed for {chain} {method}: " + "; ".join(errors))

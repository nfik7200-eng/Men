"""Proactive outbound alert dispatch hooks (Webhook, Email/SMTP, Telegram-ready).

Disabled by default unless explicit environment/config targets are supplied.
Enforces per-channel rate limiting and TTL deduplication so anomaly bursts or provider
circuit breaks never spam operators.
"""

from __future__ import annotations

import smtplib
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from email.message import EmailMessage
from typing import Any

import json
import urllib.error
import urllib.request

from bip.core.logging import get_logger
from bip.discovery.notify import AlertMessage, DeliveryOutcome, ExternalChannel, format_alert_text

log = get_logger("bip.discovery.outbound_hooks")

WebhookPoster = Callable[[str, dict[str, Any], dict[str, str], float], tuple[int, str]]


def _default_webhook_post(
    url: str,
    payload: dict[str, Any],
    headers: dict[str, str],
    timeout_s: float,
) -> tuple[int, str]:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            return int(resp.status), resp.read().decode("utf-8", errors="replace")[:300]
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:300] if hasattr(exc, "read") else ""
        return int(exc.code), body


class WebhookChannel:
    """Generic JSON webhook channel (compatible with Slack/Discord/custom receivers)."""

    name = "webhook"

    def __init__(
        self,
        url: str,
        *,
        bearer_token: str | None = None,
        timeout_s: float = 8.0,
        poster: WebhookPoster | None = None,
    ) -> None:
        self._url = url.strip()
        self._bearer_token = bearer_token
        self._timeout_s = timeout_s
        self._poster = poster or _default_webhook_post

    def send(self, message: AlertMessage) -> DeliveryOutcome:
        if not self._url:
            return DeliveryOutcome("permanent", "webhook URL not configured")
        headers = {"Content-Type": "application/json", "User-Agent": "BIP-Alerts/1.0"}
        if self._bearer_token:
            headers["Authorization"] = f"Bearer {self._bearer_token}"
        text = format_alert_text(message)
        payload = {
            "text": text,
            "content": text,
            "alert_key": message.alert_key,
            "signal_id": message.signal_id,
            "severity": message.severity,
            "title": message.title,
        }
        try:
            status, body = self._poster(self._url, payload, headers, self._timeout_s)
        except Exception as exc:  # noqa: BLE001
            return DeliveryOutcome("retry", f"webhook network error: {type(exc).__name__}")
        if 200 <= status < 300:
            return DeliveryOutcome("delivered")
        if status == 429 or status >= 500:
            return DeliveryOutcome("retry", f"webhook HTTP {status}: {body}", retry_after_s=15.0)
        return DeliveryOutcome("permanent", f"webhook HTTP {status}: {body}")


class EmailAlertChannel:
    """SMTP-ready email alert adapter (disabled unless smtp_host and recipient are configured)."""

    name = "email"

    def __init__(
        self,
        *,
        smtp_host: str,
        smtp_port: int = 587,
        sender: str,
        recipient: str,
        username: str | None = None,
        password: str | None = None,
        use_tls: bool = True,
        timeout_s: float = 10.0,
        smtp_factory: Callable[[str, int, float], Any] | None = None,
    ) -> None:
        self._host = smtp_host.strip()
        self._port = smtp_port
        self._sender = sender.strip()
        self._recipient = recipient.strip()
        self._username = username
        self._password = password
        self._use_tls = use_tls
        self._timeout_s = timeout_s
        self._smtp_factory = smtp_factory or (lambda h, p, t: smtplib.SMTP(h, p, timeout=t))

    def send(self, message: AlertMessage) -> DeliveryOutcome:
        if not (self._host and self._sender and self._recipient):
            return DeliveryOutcome("permanent", "SMTP email channel not configured")
        msg = EmailMessage()
        msg["Subject"] = f"[BIP {message.severity.upper()}] {message.title}"
        msg["From"] = self._sender
        msg["To"] = self._recipient
        msg.set_content(format_alert_text(message))
        try:
            with self._smtp_factory(self._host, self._port, self._timeout_s) as smtp:
                if self._use_tls:
                    smtp.starttls()
                if self._username and self._password:
                    smtp.login(self._username, self._password)
                smtp.send_message(msg)
            return DeliveryOutcome("delivered")
        except Exception as exc:  # noqa: BLE001
            return DeliveryOutcome("retry", f"SMTP error: {type(exc).__name__}")


@dataclass(frozen=True, slots=True)
class DispatchReport:
    deduplicated: bool
    rate_limited_channels: tuple[str, ...]
    outcomes: dict[str, str]


class ProactiveAlertRouter:
    """Dispatches proactive alerts with per-channel rate limiting and TTL deduplication."""

    def __init__(
        self,
        channels: list[ExternalChannel] | None = None,
        *,
        dedupe_ttl_s: float = 300.0,
        max_per_minute: int = 10,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._channels: list[ExternalChannel] = list(channels or [])
        self._dedupe_ttl_s = max(0.0, dedupe_ttl_s)
        self._max_per_minute = max(1, max_per_minute)
        self._clock = clock
        self._lock = threading.Lock()
        self._seen: dict[str, float] = {}
        self._window: dict[str, deque[float]] = {}
        self._seq = 0

    @property
    def enabled(self) -> bool:
        return bool(self._channels)

    def dispatch(self, message: AlertMessage, *, dedupe_key: str) -> DispatchReport:
        if not self._channels:
            return DispatchReport(deduplicated=False, rate_limited_channels=(), outcomes={})
        now = self._clock()
        with self._lock:
            # Prune expired dedupe keys
            expired = [k for k, exp in self._seen.items() if exp <= now]
            for k in expired:
                self._seen.pop(k, None)
            if dedupe_key in self._seen:
                return DispatchReport(deduplicated=True, rate_limited_channels=(), outcomes={})
            self._seen[dedupe_key] = now + self._dedupe_ttl_s

        outcomes: dict[str, str] = {}
        rate_limited: list[str] = []
        for ch in self._channels:
            with self._lock:
                q = self._window.setdefault(ch.name, deque())
                while q and now - q[0] >= 60.0:
                    q.popleft()
                if len(q) >= self._max_per_minute:
                    rate_limited.append(ch.name)
                    outcomes[ch.name] = "rate_limited"
                    continue
                q.append(now)
            res = ch.send(message)
            outcomes[ch.name] = res.status
        return DispatchReport(
            deduplicated=False,
            rate_limited_channels=tuple(rate_limited),
            outcomes=outcomes,
        )

    def _next_id(self) -> int:
        with self._lock:
            self._seq += 1
            return self._seq

    def notify_high_confidence_alert(
        self,
        *,
        alert_key: str,
        signal_id: int,
        severity: str,
        title: str,
    ) -> DispatchReport:
        msg = AlertMessage(alert_key=alert_key, signal_id=signal_id, severity=severity, title=title)
        return self.dispatch(msg, dedupe_key=f"alert:{signal_id}:{severity}")

    def notify_provider_circuit_break(
        self,
        *,
        chain: str,
        provider_id: str,
        reason: str,
    ) -> DispatchReport:
        seq = self._next_id()
        msg = AlertMessage(
            alert_key=f"hook:{seq}",
            signal_id=0,
            severity="warning",
            title=f"Provider circuit opened: {provider_id} on {chain} ({reason[:120]})",
        )
        return self.dispatch(msg, dedupe_key=f"circuit:{chain}:{provider_id}")

    def notify_watched_wallet_move(
        self,
        *,
        chain: str,
        address: str,
        summary: str,
        severity: str = "high",
    ) -> DispatchReport:
        seq = self._next_id()
        msg = AlertMessage(
            alert_key=f"hook:{seq}",
            signal_id=0,
            severity=severity,
            title=f"Watched wallet move on {chain} ({address[:10]}...): {summary[:140]}",
        )
        return self.dispatch(msg, dedupe_key=f"wallet:{chain}:{address.lower()}:{summary[:40]}")

_INTEL_ROUTER_LOCK = threading.Lock()
_INTEL_ROUTERS: dict[tuple[Any, ...], ProactiveAlertRouter] = {}


def build_outbound_router(alerts_settings: Any) -> ProactiveAlertRouter | None:
    """Build a cached ProactiveAlertRouter from AlertsSettings if webhook or SMTP is enabled.

    Returns None when neither webhook nor SMTP targets are configured (default safe no-op).
    """
    webhook_url = (getattr(alerts_settings, "webhook_url", None) or "").strip()
    smtp_host = (getattr(alerts_settings, "smtp_host", None) or "").strip()
    smtp_sender = (getattr(alerts_settings, "smtp_sender", None) or "").strip()
    smtp_recipient = (getattr(alerts_settings, "smtp_recipient", None) or "").strip()
    smtp_port = int(getattr(alerts_settings, "smtp_port", 587) or 587)
    dedupe_ttl = float(getattr(alerts_settings, "outbound_dedupe_ttl_s", 300.0) or 300.0)
    max_per_min = int(getattr(alerts_settings, "outbound_max_per_minute", 10) or 10)

    has_webhook = bool(webhook_url)
    has_email = bool(smtp_host and smtp_sender and smtp_recipient)
    if not (has_webhook or has_email):
        return None

    key = (
        webhook_url,
        smtp_host,
        smtp_port,
        smtp_sender,
        smtp_recipient,
        dedupe_ttl,
        max_per_min,
    )
    with _INTEL_ROUTER_LOCK:
        router = _INTEL_ROUTERS.get(key)
        if router is not None:
            return router
        channels: list[ExternalChannel] = []
        if has_webhook:
            channels.append(WebhookChannel(webhook_url))
        if has_email:
            channels.append(
                EmailAlertChannel(
                    smtp_host=smtp_host,
                    smtp_port=smtp_port,
                    sender=smtp_sender,
                    recipient=smtp_recipient,
                )
            )
        router = ProactiveAlertRouter(
            channels,
            dedupe_ttl_s=dedupe_ttl,
            max_per_minute=max_per_min,
        )
        _INTEL_ROUTERS[key] = router
        return router


def dispatch_intel_alert(
    alerts_settings: Any,
    *,
    alert_key: str,
    severity: str,
    title: str,
    dedupe_key: str | None = None,
    router: ProactiveAlertRouter | None = None,
) -> DispatchReport | None:
    """Opt-in outbound alert dispatch for CRITICAL rug-risk or high-conviction intel alerts.

    Silent no-op returning None when no outbound webhook/email target is configured.
    """
    active_router = router if router is not None else build_outbound_router(alerts_settings)
    if active_router is None:
        return None
    msg = AlertMessage(
        alert_key=alert_key,
        signal_id=0,
        severity=severity,
        title=title,
    )
    return active_router.dispatch(msg, dedupe_key=dedupe_key or f"intel:{alert_key}:{severity}")

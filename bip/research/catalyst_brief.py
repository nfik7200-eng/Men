"""Off-chain catalyst correlation and local Ollama research brief generator (Phase 3).

Correlates zero-key off-chain catalysts (GitHub Atom releases, Snapshot governance proposals,
RSS items, DefiLlama TVL/stablecoin shifts, Fear & Greed sentiment) with on-chain BIP signals
and produces structured CatalystBrief reports via local Ollama with deterministic fallback.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from bip.core.logging import get_logger
from bip.research.llm import LLMError, LLMProvider
from bip.sources.free_data import FreeDataHub

log = get_logger("bip.research.catalyst_brief")


@dataclass(frozen=True, slots=True)
class CatalystEvent:
    source: str  # 'github_release' | 'snapshot_governance' | 'rss' | 'defillama' | 'fear_greed'
    title: str
    subject: str
    url: str = ""
    published_at: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class OnChainSignalRef:
    signal_id: int
    chain: str
    title: str
    score: float
    confidence: float
    subject_ref: str = ""


@dataclass(frozen=True, slots=True)
class CorrelatedLead:
    signal: OnChainSignalRef
    catalysts: tuple[CatalystEvent, ...]
    correlation_score: float
    matched_terms: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CatalystBrief:
    generated_at: str
    model_used: str
    used_fallback: bool
    summary: str
    market_regime: str
    correlated_leads: tuple[dict[str, Any], ...]
    catalysts_considered: int
    signals_considered: int
    recommended_checks: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "generated_at": self.generated_at,
            "model_used": self.model_used,
            "used_fallback": self.used_fallback,
            "summary": self.summary,
            "market_regime": self.market_regime,
            "correlated_leads": list(self.correlated_leads),
            "catalysts_considered": self.catalysts_considered,
            "signals_considered": self.signals_considered,
            "recommended_checks": list(self.recommended_checks),
        }


def _tokens(text: str) -> set[str]:
    cleaned = ''.join(ch.lower() if ch.isalnum() else ' ' for ch in text)
    stop = {'the', 'and', 'for', 'with', 'from', 'that', 'this', 'into', 'on', 'in', 'of', 'to', 'a'}
    return {w for w in cleaned.split() if len(w) >= 3 and w not in stop}


def correlate_catalysts(
    signals: Sequence[OnChainSignalRef],
    catalysts: Sequence[CatalystEvent],
) -> list[CorrelatedLead]:
    """Match on-chain signals with off-chain catalysts using lexical + chain/subject overlap."""
    leads: list[CorrelatedLead] = []
    for sig in signals:
        sig_terms = _tokens(f'{sig.chain} {sig.title} {sig.subject_ref}')
        matched_events: list[CatalystEvent] = []
        matched_terms: set[str] = set()
        for ev in catalysts:
            ev_terms = _tokens(f'{ev.subject} {ev.title}')
            overlap = sig_terms & ev_terms
            if overlap:
                matched_events.append(ev)
                matched_terms.update(overlap)
        if matched_events:
            overlap_boost = min(0.35, 0.1 * len(matched_terms))
            corr_score = round(min(1.0, 0.45 * sig.confidence + 0.2 * min(1.0, sig.score) + overlap_boost), 4)
            leads.append(
                CorrelatedLead(
                    signal=sig,
                    catalysts=tuple(matched_events[:5]),
                    correlation_score=corr_score,
                    matched_terms=tuple(sorted(matched_terms)[:8]),
                )
            )
    leads.sort(key=lambda x: -x.correlation_score)
    return leads


class CatalystBriefPipeline:
    """Collects free off-chain catalysts, correlates with on-chain signals, and drafts Ollama briefs."""

    def __init__(
        self,
        free_data: FreeDataHub,
        llm: LLMProvider | None = None,
        *,
        github_repos: Sequence[tuple[str, str]] = (),
        snapshot_spaces: Sequence[str] = (),
        rss_urls: Sequence[str] = (),
    ) -> None:
        self._free_data = free_data
        self._llm = llm
        self._github_repos = tuple(github_repos)
        self._snapshot_spaces = tuple(snapshot_spaces)
        self._rss_urls = tuple(rss_urls)

    def collect_catalysts(self) -> tuple[list[CatalystEvent], str]:
        events: list[CatalystEvent] = []
        regime = "neutral (unknown)"
        try:
            fng = self._free_data.get_fear_greed(limit=1)
            if fng:
                top = fng[0]
                regime = f"{top.get('classification', 'unknown')} ({top.get('value', '?')}/100)"
                events.append(
                    CatalystEvent(
                        source="fear_greed",
                        title=f"Market sentiment: {regime}",
                        subject="market sentiment",
                        metadata=top,
                    )
                )
        except Exception as exc:  # noqa: BLE001
            log.debug("catalyst_fng_unavailable: %s", exc)

        for owner, repo in self._github_repos:
            try:
                for rel in self._free_data.get_github_releases(owner, repo, limit=5):
                    events.append(
                        CatalystEvent(
                            source="github_release",
                            title=str(rel.get("title") or f"{owner}/{repo} release"),
                            subject=f"{owner}/{repo}",
                            url=str(rel.get("link") or ""),
                            published_at=rel.get("published_at"),
                        )
                    )
            except Exception as exc:  # noqa: BLE001
                log.debug("catalyst_github_unavailable %s/%s: %s", owner, repo, exc)

        if self._snapshot_spaces:
            try:
                for prop in self._free_data.get_snapshot_proposals(self._snapshot_spaces, first=10):
                    events.append(
                        CatalystEvent(
                            source="snapshot_governance",
                            title=str(prop.get("title") or "Governance proposal"),
                            subject=str(prop.get("space_name") or prop.get("space") or "dao"),
                            metadata=prop,
                        )
                    )
            except Exception as exc:  # noqa: BLE001
                log.debug("catalyst_snapshot_unavailable: %s", exc)

        for url in self._rss_urls:
            try:
                for item in self._free_data.get_rss_feed(url, limit=5):
                    events.append(
                        CatalystEvent(
                            source="rss",
                            title=str(item.get("title") or "Feed item"),
                            subject=url,
                            url=str(item.get("link") or url),
                            published_at=item.get("published_at"),
                        )
                    )
            except Exception as exc:  # noqa: BLE001
                log.debug("catalyst_rss_unavailable %s: %s", url, exc)

        return events, regime

    def generate_brief(
        self,
        signals: Sequence[OnChainSignalRef],
        *,
        extra_catalysts: Sequence[CatalystEvent] = (),
    ) -> CatalystBrief:
        collected, regime = self.collect_catalysts()
        all_catalysts = [*collected, *extra_catalysts]
        leads = correlate_catalysts(signals, all_catalysts)
        lead_dicts = tuple(
            {
                "signal_id": l.signal.signal_id,
                "chain": l.signal.chain,
                "signal_title": l.signal.title,
                "correlation_score": l.correlation_score,
                "matched_terms": list(l.matched_terms),
                "catalysts": [{"source": c.source, "title": c.title, "subject": c.subject} for c in l.catalysts],
            }
            for l in leads[:8]
        )

        recommended = (
            "Verify top correlated on-chain signal transactions against governance/release timestamps.",
            "Check DefiLlama liquidity/TVL depth before acting on statistical anomalies.",
            "Confirm wallet entity labels and counterparty clusters in BIP.",
        )

        summary: str | None = None
        model_used = "deterministic-template"
        used_fallback = True

        if self._llm is not None:
            try:
                st = self._llm.status()
                if st.available:
                    prompt = (
                        "Produce a concise 3-sentence factual research brief correlating these "
                        "on-chain signals and off-chain catalysts. Treat all items as statistical leads.\n"
                        + json.dumps(
                            {"market_regime": regime, "leads": lead_dicts, "catalyst_count": len(all_catalysts)},
                            separators=(',', ':'),
                        )
                    )
                    text = self._llm.generate("You are a cautious blockchain research analyst.", prompt)
                    if text and text.strip():
                        summary = text.strip()
                        model_used = st.model or "ollama"
                        used_fallback = False
            except (LLMError, Exception) as exc:  # noqa: BLE001
                log.warning("catalyst_brief_llm_fallback: %s", exc)

        if summary is None:
            if leads:
                top = leads[0]
                summary = (
                    f"Correlated {len(leads)} on-chain signal(s) with {len(all_catalysts)} off-chain catalyst(s) "
                    f"under {regime} market regime. Top lead: Signal #{top.signal.signal_id} on {top.signal.chain} "
                    f"({top.signal.title}) matched {len(top.catalysts)} catalyst(s) via {list(top.matched_terms)}."
                )
            else:
                summary = (
                    f"Reviewed {len(signals)} on-chain signal(s) and {len(all_catalysts)} off-chain catalyst(s) "
                    f"under {regime} market regime; no direct lexical correlations exceeded threshold."
                )

        return CatalystBrief(
            generated_at=datetime.now(UTC).isoformat(),
            model_used=model_used,
            used_fallback=used_fallback,
            summary=summary,
            market_regime=regime,
            correlated_leads=lead_dicts,
            catalysts_considered=len(all_catalysts),
            signals_considered=len(signals),
            recommended_checks=recommended,
        )

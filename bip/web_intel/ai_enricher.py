"""AI-assisted summarization & entity extraction reusing BIP's existing LLMProvider.

Uses bip.research.llm.LLMProvider (local Ollama first; optional OpenAI-compatible).
Falls back cleanly to deterministic extractive summarization when the model is offline
or unconfigured. Every AI-extracted entity is stamped verification_status="unverified".
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from bip.research.llm import LLMError, LLMProvider
from bip.web_intel.extractors import ExtractedEntity

_SYSTEM_PROMPT = (
    "You are a cautious blockchain intelligence analyst. Summarize the public web document "
    "in 2-3 factual sentences and list any notable blockchain protocols mentioned. "
    "Return strictly valid JSON: "
    '{"summary": "...", "protocols": ["..."]}. '
    "Never invent addresses or claims not present in the source text."
)


@dataclass(slots=True)
class AIEnrichmentResult:
    summary: str
    provider: str
    extra_entities: list[ExtractedEntity] = field(default_factory=list)


def _deterministic_summary(title: str | None, text: str, entity_count: int) -> str:
    clean = re.sub(r"\s+", " ", text or "").strip()
    if not clean:
        return (title or "Empty document").strip()
    sentences = re.split(r"(?<=[.!?])\s+", clean)
    lead = " ".join(sentences[:2])[:420].strip()
    prefix = f"{title.strip()}: " if title and title.strip() not in lead else ""
    suffix = f" ({entity_count} unverified entities extracted.)" if entity_count > 0 else ""
    return f"{prefix}{lead}{suffix}".strip()


def enrich_document(
    *,
    title: str | None,
    text: str,
    existing_entities: list[ExtractedEntity],
    llm_provider: LLMProvider | None,
    enabled: bool = True,
    timeout_s: float = 20.0,
) -> AIEnrichmentResult:
    """Summarize and extract optional protocol hints via BIP's existing LLMProvider."""
    fallback = _deterministic_summary(title, text, len(existing_entities))
    if not enabled or llm_provider is None or not (text or "").strip():
        return AIEnrichmentResult(summary=fallback, provider="deterministic_fallback")

    try:
        st = llm_provider.status()
        if not st.available:
            return AIEnrichmentResult(summary=fallback, provider="deterministic_fallback")
        excerpt = (text or "")[:3500]
        user_prompt = f"Title: {title or 'Untitled'}\n\nText:\n{excerpt}"
        raw = llm_provider.generate(
            _SYSTEM_PROMPT,
            user_prompt,
            timeout_s=timeout_s,
            max_bytes=16_384,
        )
        # Extract JSON block if wrapped in markdown fences
        match = re.search(r"\{[\s\S]*\}", raw)
        parsed = json.loads(match.group(0) if match else raw)
        summary = str(parsed.get("summary") or "").strip() or fallback
        extras: list[ExtractedEntity] = []
        for proto in parsed.get("protocols") or []:
            pname = str(proto).strip()
            if 2 <= len(pname) <= 60:
                extras.append(
                    ExtractedEntity(
                        entity_type="protocol_name",
                        chain="unknown",
                        value=pname,
                        normalized_value=pname.lower(),
                        context_snippet=f"AI-extracted protocol mention from {title or 'document'}",
                        extraction_method="ai",
                        confidence=0.65,
                        verification_status="unverified",
                    )
                )
        provider_label = f"{st.provider}:{st.model}" if st.model else st.provider
        return AIEnrichmentResult(
            summary=summary[:1000], provider=provider_label, extra_entities=extras
        )
    except (LLMError, ValueError, KeyError, TypeError, Exception):
        return AIEnrichmentResult(summary=fallback, provider="deterministic_fallback")

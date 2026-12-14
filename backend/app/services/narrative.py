"""Optional AI-written executive summary for the insights panel.

Insights themselves are always computed deterministically (app.engine.autodash.insights). This module
only rewrites those findings into a short paragraph. Guarantees:

* Opt-in per organization (`ai_narrative` setting) and only when ANTHROPIC_API_KEY is configured -
  only aggregated insight text/evidence is sent, never raw rows.
* Grounded: every number in the model's answer must already appear in the evidence it was given,
  otherwise the answer is discarded.
* Never blocks the product: on refusal, timeout, API error or failed grounding check the
  deterministic summary is returned and `method` says so.
"""

from __future__ import annotations

import json
import re
from typing import Any

from app.config import get_settings
from app.infra import cache_get, cache_key, cache_set
from app.observability import log

SYSTEM = (
    "You write the executive summary shown above a business dashboard. You receive findings that were "
    "already computed from the data, each with its evidence. Write 2-4 plain sentences for a busy "
    "manager: lead with the most important finding, then the notable risks or anomalies. Use only the "
    "facts and figures given; copy figures exactly as written; do not invent causes, forecasts or "
    "numbers, and do not mention that you are an AI. No headings, lists or markdown."
)

_NUM = re.compile(r"\d[\d,]*(?:\.\d+)?")


def deterministic_summary(insights: list[dict[str, Any]], limit: int = 3) -> str:
    texts = [i["text"] for i in insights if i.get("kind") not in ("data_quality",) and i.get("text")]
    return " ".join(texts[:limit])


def _numbers(text: str) -> set[str]:
    return {m.replace(",", "") for m in _NUM.findall(text)}


def grounded(answer: str, source: str) -> bool:
    """Every number in the answer must occur in the source (ignoring thousands separators)."""
    allowed = _numbers(source)
    return all(n in allowed for n in _numbers(answer))


def enabled(org_settings: dict[str, Any] | None) -> bool:
    return bool(get_settings().anthropic_api_key) and bool((org_settings or {}).get("ai_narrative"))


def _client():
    import anthropic

    return anthropic.Anthropic(api_key=get_settings().anthropic_api_key)


def summarize(insights: list[dict[str, Any]], dataset_name: str, filters_desc: str,
              org_settings: dict[str, Any] | None) -> dict[str, Any]:
    fallback = {"summary": deterministic_summary(insights), "method": "statistical"}
    if not insights or insights[0].get("kind") == "empty":
        return fallback
    if not enabled(org_settings):
        return {**fallback, "ai_available": False}
    facts = [{"title": i.get("title"), "finding": i.get("text"), "evidence": i.get("evidence")} for i in insights[:12]]
    source = json.dumps({"dataset": dataset_name, "filters": filters_desc, "findings": facts}, default=str)
    s = get_settings()
    key = cache_key("narrative", s.anthropic_model, source)
    hit = cache_get(key)
    if hit is not None:
        return hit

    import anthropic

    try:
        resp = _client().with_options(timeout=30.0, max_retries=1).beta.messages.create(
            model=s.anthropic_model,
            max_tokens=4000,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            system=SYSTEM,
            messages=[{"role": "user", "content": source}],
        )
    except anthropic.RateLimitError:
        log.warning("narrative_unavailable", reason="rate_limited")
        return {**fallback, "ai_error": "rate_limited"}
    except anthropic.APIStatusError as e:
        log.warning("narrative_unavailable", reason="api_error", status=e.status_code)
        return {**fallback, "ai_error": "api_error"}
    except anthropic.APIConnectionError:
        log.warning("narrative_unavailable", reason="connection")
        return {**fallback, "ai_error": "connection"}
    if resp.stop_reason == "refusal":
        return {**fallback, "ai_error": "refused"}
    text = " ".join(b.text for b in resp.content if b.type == "text").strip()
    if not text or not grounded(text, source):
        log.warning("narrative_rejected", reason="ungrounded_numbers" if text else "empty")
        return {**fallback, "ai_error": "ungrounded"}
    out = {"summary": text, "method": "ai", "model": resp.model}
    cache_set(key, out, 24 * 3600)
    return out

"""Conversational AI analyst (experimental).

The model plans and explains; the platform computes. The model can only call the tools in
``app.engine.analyst.tools`` (validated query specs, value lookup, arithmetic on returned cells, module findings).
Every number in its final answer must be grounded in those results (``grounding``); otherwise it gets one chance to
correct the answer, after which the answer is withheld and only the computed evidence is returned.

Opt-in per organization (``ai_analyst`` setting) and only when ANTHROPIC_API_KEY is configured. Column names, query
results and distinct values of the queried dataset are sent to the model provider; raw rows are not.
"""

from __future__ import annotations

import json
import re
import time
from typing import Any

from app.config import get_settings
from app.engine.analyst.grounding import ungrounded_numbers
from app.engine.analyst.tools import TOOLS, AnalystSession, ToolError
from app.observability import log

MAX_TURNS = 10
MAX_HISTORY = 8

SYSTEM = """You are a careful business data analyst inside a BI product. You answer questions about ONE dataset by
calling tools; you never guess.

Rules:
- Every number you state must come from a tool result: copy figures from query results, or use the calculate tool
  for any derived figure (growth %, shares, differences, ratios). Never do arithmetic in your head. Round sensibly
  (e.g. 1.2M, 12.5%).
- If the data can't answer the question (missing column, wrong grain, no data in the period), say so plainly and say
  what data would be needed. Do not speculate about causes the data doesn't show; label any hypothesis as such.
- Always say which filters and time period your figures cover and how they were calculated (e.g. "sum of Revenue,
  orders dated 1–31 May 2025").
- Cite the evidence for each figure with its id in square brackets, e.g. [e2] or [c1].
- Keep it short: a direct answer first (1–3 sentences), then up to 5 bullet points of supporting detail.
- If earlier turns mention figures, re-run the query rather than repeating them from memory.
- After the answer, on separate lines, suggest up to 3 natural follow-up questions, each line starting with
  "FOLLOW-UP: ".
- Don't recommend purchases, payments or other business actions as instructions; you may point out what the data
  suggests reviewing."""


class AnalystUnavailable(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def enabled(org_settings: dict[str, Any] | None) -> bool:
    return bool(get_settings().anthropic_api_key) and bool((org_settings or {}).get("ai_analyst"))


def _client():
    import anthropic

    return anthropic.Anthropic(api_key=get_settings().anthropic_api_key)


_FOLLOW = re.compile(r"^\s*FOLLOW-UP:\s*(.+?)\s*$", re.M)
_CITE = re.compile(r"\[(e\d+|c\d+)\]")


def _split(text: str) -> tuple[str, list[str]]:
    follow = [f.strip() for f in _FOLLOW.findall(text)][:3]
    return _FOLLOW.sub("", text).strip(), follow


def ask(session: AnalystSession, question: str, history: list[dict[str, str]], dataset_name: str,
        profile: dict[str, Any] | None) -> dict[str, Any]:
    import anthropic

    s = get_settings()
    system = SYSTEM + "\n\n" + session.describe(dataset_name, profile)
    messages: list[dict[str, Any]] = []
    for h in history[-MAX_HISTORY:]:
        if h.get("role") in ("user", "assistant") and h.get("text"):
            if messages and messages[-1]["role"] == h["role"]:
                continue  # keep strict alternation
            messages.append({"role": h["role"], "content": str(h["text"])[:4000]})
    if messages and messages[-1]["role"] == "user":
        messages.pop()
    if messages and messages[0]["role"] != "user":
        messages.pop(0)
    messages.append({"role": "user", "content": question})
    client = _client().with_options(timeout=60.0, max_retries=1)
    t0 = time.perf_counter()
    corrections = 0
    text = ""
    model = s.anthropic_model
    for _turn in range(MAX_TURNS):
        try:
            resp = client.messages.create(model=s.anthropic_model, max_tokens=8000, system=system, tools=TOOLS,
                                          thinking={"type": "adaptive"}, messages=messages)
        except anthropic.RateLimitError as e:
            raise AnalystUnavailable("rate_limited") from e
        except anthropic.APIStatusError as e:
            log.warning("analyst_unavailable", reason="api_error", status=e.status_code)
            raise AnalystUnavailable("api_error") from e
        except anthropic.APIConnectionError as e:
            raise AnalystUnavailable("connection") from e
        model = getattr(resp, "model", model)
        if resp.stop_reason == "refusal":
            return _result(session, "declined", "I can't help with that request.", [], model, t0)
        messages.append({"role": "assistant", "content": resp.content})
        if resp.stop_reason == "pause_turn":
            continue
        calls = [b for b in resp.content if b.type == "tool_use"]
        if calls:
            results = []
            for b in calls:
                try:
                    out, err = session.execute(b.name, dict(b.input or {})), False
                except ToolError as e:
                    out, err = str(e), True
                results.append({"type": "tool_result", "tool_use_id": b.id, "content": out, **({"is_error": True} if err else {})})
            messages.append({"role": "user", "content": results})
            continue
        text = "".join(b.text for b in resp.content if b.type == "text").strip()
        if resp.stop_reason == "max_tokens" or not text:
            break
        body, _ = _split(text)
        bad = ungrounded_numbers(body, session.grounding_values(), question)
        if not bad:
            break
        if corrections >= 1:
            log.warning("analyst_rejected", reason="ungrounded_numbers", count=len(bad))
            return _result(session, "unverified",
                           "I couldn't produce an answer in which every figure is backed by a query result, so I'm not "
                           "showing one. The queries I ran and their results are below.", [], model, t0,
                           unverified=bad)
        corrections += 1
        messages.append({"role": "user", "content":
                         "These figures in your answer are not in any tool result: " + ", ".join(bad[:20]) +
                         ". Get each one from a query or the calculate tool, or remove it. Then answer again."})
    else:
        return _result(session, "incomplete", "I ran out of steps before finishing the analysis. Try a narrower question.",
                       [], model, t0)
    if not text:
        return _result(session, "incomplete", "I couldn't finish the answer. Try a narrower question.", [], model, t0)
    body, follow = _split(text)
    return _result(session, "answered", body, follow, model, t0)


def _result(session: AnalystSession, status: str, answer: str, followups: list[str], model: str, t0: float,
            unverified: list[str] | None = None) -> dict[str, Any]:
    cited = set(_CITE.findall(answer))
    evidence = [{**e, "cited": e["id"] in cited} for e in session.evidence if e["kind"] != "values"]
    calcs = [{**c, "cited": c["id"] in cited} for c in session.calcs]
    out = {"status": status, "answer": answer, "followups": followups, "evidence": evidence, "calculations": calcs,
           "model": model, "elapsed_ms": round((time.perf_counter() - t0) * 1000)}
    if unverified:
        out["unverified"] = unverified[:20]
    return json.loads(json.dumps(out, default=str))

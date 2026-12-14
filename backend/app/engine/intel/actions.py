"""Business actions: drafts that people review and approve. Nothing here talks to an outside system.

A draft made from a recommendation keeps a frozen copy of the recommendation (finding, impact, confidence,
assumptions, evidence ids and the dataset version), so the approver sees what the proposal was based on even after
the data changes.
"""

from __future__ import annotations

import math
from typing import Any

KINDS = {"purchase_request": "Purchase request", "collection_followup": "Collection follow-up", "task": "Task"}
MAX_LINES = 500

# event → (allowed from-statuses, to-status)
TRANSITIONS: dict[str, tuple[tuple[str, ...], str]] = {
    "submit": (("draft",), "pending"),
    "approve": (("pending",), "approved"),
    "reject": (("pending",), "rejected"),
    "revise": (("rejected",), "draft"),
    "complete": (("approved",), "done"),
    "cancel": (("draft", "pending", "approved", "rejected"), "cancelled"),
}


class ActionError(ValueError):
    pass


def next_status(current: str, event: str) -> str:
    if event not in TRANSITIONS:
        raise ActionError(f"Unknown action '{event}'.")
    allowed, to = TRANSITIONS[event]
    if current not in allowed:
        raise ActionError(f"Can't {event} an action that is {current}.")
    return to


def _num(v: Any, name: str, *, minimum: float = 0, allow_none: bool = True) -> float | None:
    if v is None or v == "":
        if allow_none:
            return None
        raise ActionError(f"{name} is required.")
    try:
        x = float(v)
    except (TypeError, ValueError) as e:
        raise ActionError(f"{name} must be a number.") from e
    if not math.isfinite(x) or x < minimum or x > 1e12:
        raise ActionError(f"{name} must be between {minimum:g} and 1e12.")
    return x


def _text(v: Any, name: str, limit: int, required: bool = False) -> str:
    s = "" if v is None else str(v).strip()
    if required and not s:
        raise ActionError(f"{name} is required.")
    if len(s) > limit:
        raise ActionError(f"{name} is longer than {limit} characters.")
    return s


def validate_payload(kind: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Normalises the editable part of a payload; keeps the frozen ``source`` untouched."""
    if kind not in KINDS:
        raise ActionError(f"Kind must be one of: {', '.join(KINDS)}.")
    out: dict[str, Any] = {"notes": _text(payload.get("notes"), "Notes", 5000)}
    if "source" in payload:
        out["source"] = payload["source"]
    lines = payload.get("lines") or []
    if not isinstance(lines, list) or len(lines) > MAX_LINES:
        raise ActionError(f"Lines must be a list of at most {MAX_LINES}.")
    if kind == "purchase_request":
        out["supplier"] = _text(payload.get("supplier"), "Supplier", 200)
        clean: list[dict[str, Any]] = []
        for i, ln in enumerate(lines, 1):
            if not isinstance(ln, dict):
                raise ActionError(f"Line {i} is not valid.")
            qty = _num(ln.get("quantity"), f"Line {i} quantity", allow_none=False)
            if not qty:
                raise ActionError(f"Line {i} quantity must be more than 0.")
            unit = _num(ln.get("unit_cost"), f"Line {i} unit cost")
            clean.append({"product": _text(ln.get("product"), f"Line {i} product", 200, required=True), "quantity": qty,
                          "unit_cost": unit, "line_total": round(qty * unit, 2) if unit is not None else None,
                          "note": _text(ln.get("note"), f"Line {i} note", 500)})
        if not clean:
            raise ActionError("A purchase request needs at least one line.")
        out["lines"] = clean
        totals: list[float | None] = [ln["line_total"] for ln in clean]
        out["total"] = round(sum(t for t in totals if t is not None), 2) if any(t is not None for t in totals) else None
    elif kind == "collection_followup":
        clean = []
        for i, ln in enumerate(lines, 1):
            if not isinstance(ln, dict):
                raise ActionError(f"Line {i} is not valid.")
            clean.append({"customer": _text(ln.get("customer"), f"Line {i} customer", 200, required=True),
                          "amount": _num(ln.get("amount"), f"Line {i} amount"),
                          "note": _text(ln.get("note"), f"Line {i} note", 500)})
        if not clean:
            raise ActionError("A follow-up needs at least one account.")
        out["lines"] = clean
        out["total"] = round(sum(ln["amount"] or 0 for ln in clean), 2)
    else:
        out["description"] = _text(payload.get("description"), "Description", 5000, required=True)
    return out


def draft_from_recommendation(rec: dict[str, Any], version_id: str | None) -> tuple[str, str, dict[str, Any]]:
    """Kind, title and payload for a draft built from a recommendation."""
    source = {"recommendation_key": rec["key"], "module": rec["module"], "title": rec["title"], "finding": rec.get("finding"),
              "impact": rec.get("impact"), "action": rec.get("action"), "confidence": rec.get("confidence"),
              "assumptions": rec.get("assumptions"), "evidence": rec.get("evidence"), "dataset_version_id": version_id}
    rows = (rec.get("records") or {}).get("rows") or []
    if rec["key"] == "inventory:reorder":
        lines = []
        for r in rows:
            qty = r.get("suggested_qty")
            if not qty:
                continue
            cost = r.get("suggested_cost")
            lines.append({"product": str(r.get("product")), "quantity": qty,
                          "unit_cost": round(cost / qty, 4) if cost else None, "note": ""})
        payload = validate_payload("purchase_request", {"lines": lines, "source": source})
        return "purchase_request", f"Purchase request: {len(lines)} item{'s' if len(lines) != 1 else ''}", payload
    if rec["key"] == "finance:overdue":
        lines = [{"customer": str(r.get("value")), "amount": r.get("amount"), "note": ""} for r in rows]
        payload = validate_payload("collection_followup", {"lines": lines, "source": source})
        return "collection_followup", f"Follow up {len(lines)} overdue account{'s' if len(lines) != 1 else ''}", payload
    desc = rec.get("action") or rec["title"]
    if rec.get("finding"):
        desc = f"{rec['finding']['title']}\n\n{desc}"
    return "task", rec["title"][:300], validate_payload("task", {"description": desc, "source": source})

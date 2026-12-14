"""Evidence-backed recommendations, built deterministically from the module reports (no AI).

Each recommendation has the seven required parts: **finding**, supporting **evidence** (ids of executed query specs
in the module report), **business impact** (a computed amount where the data allows, otherwise stated qualitatively),
**recommended action** (for a person to review; nothing is executed), **confidence** with the reasons for it,
**assumptions and limitations**, and the relevant **records** (the items, customers or lines concerned).

A recommendation is only produced when its preconditions hold (for example a trend needs two complete periods, a
reorder needs linked demand data). Its ``key`` is stable across refreshes so people's decisions can be remembered.
"""

from __future__ import annotations

from typing import Any

from app.engine.intel.common import fmt_money, fmt_pct

LEVELS = ("low", "medium", "high")


def _rec(key: str, module: str, title: str, finding: dict[str, Any] | None, impact: dict[str, Any], action: str,
         confidence: str, why: list[str], assumptions: list[str], records: dict[str, Any] | None = None,
         evidence: list[str] | None = None, priority: float = 0.0) -> dict[str, Any]:
    return {"key": key, "module": module, "title": title,
            "finding": {"title": finding["title"], "detail": finding["detail"]} if finding else None,
            "evidence": evidence if evidence is not None else (finding or {}).get("evidence", []),
            "impact": impact, "action": action, "confidence": {"level": confidence, "reasons": why},
            "assumptions": assumptions, "records": records, "priority": priority}


def _f(report: dict[str, Any], kind: str, **match: Any) -> list[dict[str, Any]]:
    out = []
    for f in report.get("findings", []):
        if f.get("kind") == kind and all((f.get("entity") or {}).get(k) == v for k, v in match.items()):
            out.append(f)
    return out


def _first(report: dict[str, Any], kind: str) -> dict[str, Any] | None:
    found = _f(report, kind)
    return found[0] if found else None


def from_inventory(r: dict[str, Any]) -> list[dict[str, Any]]:
    if r.get("status") != "ready":
        return []
    out = []
    base_assume = list(r.get("assumptions", []))
    demand = r.get("demand") or {}
    if r.get("reorder"):
        items = r["reorder"]
        cost = sum(x.get("suggested_cost") or 0 for x in items)
        f = _first(r, "stockout_risk")
        why = [f"Demand is the average of {demand.get('window_days', 90)} days of sales."]
        level = "high"
        matched = demand.get("matched_items", 0) / max(demand.get("items", 1), 1)
        if matched < 0.8:
            level = "medium"
            why.append(f"Only {fmt_pct(matched, signed=False)} of stock items were found in the sales data.")
        if any("covers only" in s for s in r.get("limitations", [])):
            level = "low"
            why.append("The sales history is shorter than the demand window.")
        if any("days is assumed" in s for s in base_assume):
            level = "medium" if level == "high" else level
            why.append("Some items have no supplier lead time, so a default was used.")
        out.append(_rec(
            "inventory:reorder", "inventory", f"Review reorder of {len(items)} item{'s' if len(items) != 1 else ''}", f,
            {"summary": (f"Estimated purchase value {fmt_money(cost)}" if cost else "Purchase quantities are listed per item")
             + "; without it these items may run out before new stock arrives.", "amount": cost or None, "kind": "purchase_value"},
            "Check the suggested quantities against open purchase orders and supplier minimums, then raise purchase "
            "requests for the items you agree with. Nothing is ordered automatically.",
            level, why, base_assume,
            {"title": "Suggested reorders", "columns": ["product", "on_hand", "cover_days", "lead_days", "suggested_qty", "suggested_cost"],
             "rows": items[:50]},
            evidence=(f or {}).get("evidence") or [], priority=3 + (cost or 0) / 1e9))
    if r.get("dead_stock"):
        f = _first(r, "dead_stock")
        items = r["dead_stock"]
        val = sum(x.get("value") or 0 for x in items)
        out.append(_rec(
            "inventory:dead_stock", "inventory", f"Free up cash tied in {len(items)} dead-stock item{'s' if len(items) != 1 else ''}", f,
            {"summary": f"{fmt_money(val)} of stock has not moved for over 180 days." if val else
             "These items have not moved for over 180 days.", "amount": val or None, "kind": "capital_tied_up"},
            "Decide per item: discount or bundle to clear, return to the supplier, transfer to another location, or "
            "review for write-down with your accountant.",
            "high" if r.get("ageing", {}).get("basis") else "medium",
            ["Based on the last movement or sale date of each item."], base_assume,
            {"title": "Dead stock", "columns": ["product", "on_hand", "value", "days_since_activity"], "rows": items[:50]},
            priority=2 + val / 1e9))
    if r.get("overstock"):
        f = _first(r, "overstock")
        items = r["overstock"]
        excess = 0.0
        for x in items:
            if x.get("demand_per_day") is not None and x.get("unit_cost") is not None:
                excess += max(0.0, x["on_hand"] - x["demand_per_day"] * 90) * x["unit_cost"]
        out.append(_rec(
            "inventory:overstock", "inventory", f"Pause replenishment of {len(items)} overstocked item{'s' if len(items) != 1 else ''}", f,
            {"summary": (f"About {fmt_money(excess)} of stock is beyond 90 days of current demand." if excess else
                         "Stock exceeds six months of current demand."), "amount": excess or None, "kind": "excess_stock"},
            "Hold new orders for these items until stock falls to about 90 days of demand, and check whether demand "
            "has dropped permanently.", "medium",
            ["Demand can be seasonal; 90 days of history may not reflect the full year."], base_assume,
            {"title": "Overstock", "columns": ["product", "on_hand", "value", "cover_days"], "rows": items[:50]}, priority=1.5))
    return out


def from_sales(r: dict[str, Any]) -> list[dict[str, Any]]:
    if r.get("status") != "ready":
        return []
    out = []
    has_prev = bool((r.get("period") or {}).get("previous"))
    assume = list(r.get("assumptions", []))
    for f in r.get("findings", []):
        ent = f.get("entity") or {}
        if f["kind"] == "decline" and ent and has_prev:
            b = next((b for b in r.get("breakdowns", []) if b["role"] == ent.get("role")), None)
            mv = next((m for m in (b or {}).get("movers", []) if m["value"] == ent.get("value")), None)
            loss = -(mv["delta"]) if mv else None
            out.append(_rec(
                f"sales:decline:{ent['role']}:{ent['value']}", "sales", f"Look into the drop in {ent['value']}", f,
                {"summary": f"{fmt_money(loss)} less than the previous period." if loss else "A large drop versus the previous period.",
                 "amount": loss, "kind": "revenue_change"},
                f"Check what changed for {ent['value']}: stock availability, pricing or discounts, lost customers, or "
                "data gaps. Compare with the same period last year before acting.",
                "medium", ["Based on one period compared with the one before; a single period can be noise or seasonality."],
                assume + ["The drop's cause is not in the data; the listed checks are hypotheses."],
                {"title": f"{b['label'] if b else ent['role']} movements", "columns": ["value", "metric", "previous", "change"],
                 "rows": (b or {}).get("movers", [])[:10]}, priority=2 + (loss or 0) / 1e9))
        elif f["kind"] == "growth" and ent and has_prev:
            b = next((b for b in r.get("breakdowns", []) if b["role"] == ent.get("role")), None)
            mv = next((m for m in (b or {}).get("movers", []) if m["value"] == ent.get("value")), None)
            out.append(_rec(
                f"sales:growth:{ent['role']}:{ent['value']}", "sales", f"Build on the growth of {ent['value']}", f,
                {"summary": f"+{fmt_money(mv['delta'])} versus the previous period." if mv else "Strong growth versus the previous period.",
                 "amount": mv["delta"] if mv else None, "kind": "revenue_change"},
                f"Make sure {ent['value']} has enough stock and attention to sustain the trend; check whether a one-off "
                "order explains the jump.", "medium",
                ["Based on one period compared with the one before."], assume, None, priority=1))
        elif f["kind"] == "concentration":
            out.append(_rec(
                "sales:concentration", "sales", "Reduce dependence on a few large accounts", f,
                {"summary": f"{fmt_pct(f.get('value'), signed=False)} of revenue comes from the top 20%.", "amount": None,
                 "kind": "risk"},
                "Protect the top accounts (service reviews, contract renewals) and set a target for revenue from the rest.",
                "high", ["A structural fact over all the data, not a short-term movement."], assume, None, priority=1.2))
        elif f["kind"] == "target" and f["tone"] != "positive":
            t = r.get("targets") or {}
            gap = (t.get("target") or 0) - (t.get("actual") or 0)
            out.append(_rec(
                "sales:target_gap", "sales", "Close the gap to target", f,
                {"summary": f"{fmt_money(gap)} short of target in {t.get('scope')}.", "amount": gap, "kind": "revenue_gap"},
                "Review the pipeline and the largest under-target segments; agree corrective actions with owners.",
                "medium", ["Depends on the target column being one value per row (see assumptions)."], assume, None,
                priority=2.5))
    return out


def from_finance(r: dict[str, Any]) -> list[dict[str, Any]]:
    if r.get("status") != "ready":
        return []
    out = []
    assume = list(r.get("assumptions", []))
    ag = r.get("ageing")
    if ag and ag.get("overdue"):
        f = _first(r, "overdue")
        out.append(_rec(
            "finance:overdue", "finance", "Chase overdue balances", f,
            {"summary": f"{fmt_money(ag['overdue'])} is past due, {fmt_money(ag['buckets'][-1]['amount'])} by more than 90 days.",
             "amount": ag["overdue"], "kind": "cash_collectable"},
            "Contact the largest overdue accounts first, confirm disputes, and review credit terms for repeat late payers.",
            "high", [f"Aged by due date as of {ag['as_of']}."], assume,
            {"title": "Largest overdue balances", "columns": ["value", "amount"], "rows": ag.get("top_overdue", [])},
            evidence=ag.get("evidence", []), priority=3 + ag["overdue"] / 1e9))
    b = r.get("budget")
    if b and b.get("kind") == "expense" and b.get("lines"):
        over = [x for x in b["lines"] if x.get("variance_pct") is not None and x["variance_pct"] > 0.10]
        if over:
            f = _first(r, "overspend")
            amt = sum(x["variance"] for x in over)
            out.append(_rec(
                "finance:overspend", "finance", f"Review {len(over)} over-budget line{'s' if len(over) != 1 else ''}", f,
                {"summary": f"{fmt_money(amt)} above budget across these lines.", "amount": amt, "kind": "cost_overrun"},
                "Ask each budget owner for the reason and a forecast to year end; decide whether to re-budget or cut back.",
                "high", ["Compares the budget and actual columns row by row."], assume,
                {"title": "Over-budget lines", "columns": ["value", "budget", "actual", "variance", "variance_pct"], "rows": over[:25]},
                evidence=b.get("evidence", []), priority=2.5))
    for f in _f(r, "expense_category"):
        ent = f.get("entity") or {}
        out.append(_rec(
            f"finance:expense:{ent.get('value')}", "finance", f"Check the rise in {ent.get('value')} spending", f,
            {"summary": f["detail"], "amount": None, "kind": "cost_change"},
            "Confirm whether the increase was planned (a campaign, a one-off bill) or needs to be controlled.",
            "medium", ["One period compared with the previous one."], assume, None, priority=1.5))
    for f in _f(r, "loss"):
        out.append(_rec(
            "finance:loss", "finance", "Address the net loss", f,
            {"summary": f["detail"], "amount": -(f.get("value") or 0), "kind": "loss"},
            "Review the largest expense categories and gross margin; decide which costs or prices to change.",
            "medium", ["Profit is revenue minus the mapped cost and expense columns only."], assume, None, priority=2.8))
    return out


def build(reports: dict[str, dict[str, Any]], feedback: dict[str, dict[str, Any]] | None = None) -> list[dict[str, Any]]:
    recs: list[dict[str, Any]] = []
    recs += from_sales(reports.get("sales", {}))
    recs += from_inventory(reports.get("inventory", {}))
    recs += from_finance(reports.get("finance", {}))
    fb = feedback or {}
    for r in recs:
        st = fb.get(r["key"])
        r["status"] = (st or {}).get("status", "open")
        if st:
            r["decision"] = {k: st.get(k) for k in ("status", "note", "by", "at")}
    recs.sort(key=lambda r: (r["status"] != "open", -r["priority"]))
    return recs

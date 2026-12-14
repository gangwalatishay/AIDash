"""Financial intelligence: income and expenses, gross / net profit and margins over time, expense breakdown,
budget vs actual, and receivables / payables ageing.

Sections run only when the dataset has the roles they need; the report says which sections were skipped and why.
All figures come from validated query specs (evidence). Ageing buckets are separate date-range-filtered queries, so
each bucket total is independently reproducible. Cash flow needs bank or cash-book data and is not inferred from
profit; a cash forecast belongs to the forecasting module.
"""

from __future__ import annotations

import datetime as dt
from typing import Any

from app.engine.analytics import query as q
from app.engine.intel.common import (
    Analysis,
    comparison_windows,
    fmt_money,
    fmt_pct,
    latest_partial,
    parse_date,
    pct_change,
    pick_period,
)
from app.engine.semantic.roles import RoleMapping

OVERSPEND_THRESHOLD = 0.10
AR_BUCKETS: list[tuple[str, int | None, int | None]] = [("Not yet due", None, 0), ("1–30 days overdue", 1, 30), ("31–60 days overdue", 31, 60),
              ("61–90 days overdue", 61, 90), ("Over 90 days overdue", 91, None)]


def _first_label_column(ctx: q.DatasetContext, roles: RoleMapping) -> str | None:
    """Budget files often name their lines "Department", "Line item"…: use the first unmapped text column."""
    used = {v.get("column") for v in roles.roles.values()}
    return next((c["name"] for c in ctx.schema if c["type"] in ("category", "text") and c["name"] not in used), None)


def _sum(col: str) -> dict[str, Any]:
    return {"field": col, "agg": "sum"}


def analyze_finance(ctx: q.DatasetContext, roles: RoleMapping, as_of: dt.date | None = None, currency: str = "") -> dict[str, Any]:
    a = Analysis(ctx, roles)
    rev, cost, exp, budget = a.col("revenue"), a.col("cost"), a.col("expense"), a.col("budget")
    due, due_date = a.col("amount_due"), a.col("due_date")
    out: dict[str, Any] = {"module": "finance", "status": "ready", "currency": currency, "sections": {}}
    skipped: dict[str, str] = {}

    # ------------------------------------------------------------ profit & loss
    if rev or exp:
        out["pnl"] = _pnl(a, rev, cost, exp)
        out["sections"]["pnl"] = True
    else:
        skipped["pnl"] = "Map a revenue or an expense column to see income, expenses and profit."

    # ------------------------------------------------------------ expense breakdown
    cat = a.col("expense_category")
    if exp and cat:
        out["expenses"] = _expenses(a, exp, cat, out.get("pnl", {}).get("windows"))
        out["sections"]["expenses"] = True
    elif exp:
        skipped["expenses"] = "Map an expense category column to see where money is spent."

    # ------------------------------------------------------------ budget vs actual
    actual = exp or rev
    if budget and actual:
        line = cat or a.col("category") or a.col("region") or _first_label_column(ctx, roles)
        out["budget"] = _budget(a, budget, actual, "expense" if exp else "revenue", line)
        out["sections"]["budget"] = True
    elif budget:
        skipped["budget"] = "A budget column was found, but no actual (expense or revenue) column to compare it with."

    # ------------------------------------------------------------ receivables / payables
    if due and due_date:
        out["ageing"] = _ageing(a, due, due_date, as_of)
        out["sections"]["ageing"] = True
    elif due:
        skipped["ageing"] = "Map a due date column to age outstanding balances."

    if not out["sections"]:
        return {"module": "finance", "status": "insufficient", "skipped": skipped,
                "message": "Map revenue, expense, budget or outstanding-amount columns to analyse finances.", "roles_used": {}}
    out["skipped"] = skipped
    a.limitations.append("Cash flow needs bank or cash-book data (money in and out by date); it is not inferred from profit.")
    out["findings"] = [f.to_json() for f in a.findings]
    out["evidence"] = [e.to_json() for e in a.evidence]
    out["assumptions"] = a.assumptions
    out["limitations"] = a.limitations
    out["roles_used"] = {k: v for k, v in roles.roles.items() if v.get("column")}
    out.get("pnl", {}).pop("windows", None)
    return out


def _pnl(a: Analysis, rev: str | None, cost: str | None, exp: str | None) -> dict[str, Any]:
    measures, keys = [], []
    for k, col in (("revenue", rev), ("cost", cost), ("expense", exp)):
        if col:
            measures.append(_sum(col))
            keys.append(k)

    def derive(vals: dict[str, Any]) -> dict[str, Any]:
        r = vals.get("revenue")
        if r is not None and "cost" in vals:
            vals["gross_profit"] = r - (vals["cost"] or 0)
        if r is not None and ("expense" in vals or "cost" in vals):
            vals["net_profit"] = r - (vals.get("cost") or 0) - (vals.get("expense") or 0)
        if r:
            if "gross_profit" in vals:
                vals["gross_margin"] = vals["gross_profit"] / r
            if "net_profit" in vals:
                vals["net_margin"] = vals["net_profit"] / r
        return vals

    res: dict[str, Any] = {}
    date_col = a.col("date")
    windows = None
    if date_col:
        (dmin, dmax), _ = a.scalar("Date range of the data", [{"field": date_col, "agg": "min"}, {"field": date_col, "agg": "max"}])
        first, last = parse_date(dmin), parse_date(dmax)
        if first and last:
            g = pick_period((last - first).days)
            ev_t = a.run(f"Income and expenses by {g}", {"dimensions": [{"field": date_col, "granularity": g}],
                                                         "measures": measures, "limit": 400})
            res["trend"] = {"evidence": ev_t.id, "granularity": g,
                            "points": [{"period": r[0], **derive(dict(zip(keys, r[1:], strict=False)))} for r in ev_t.rows if r[0]]}
            cur, prev, partial = comparison_windows(first, last, g, latest_partial(a, date_col, g, last))
            if prev.start >= first and prev.start < prev.end:
                windows = (cur, prev)
                res["period"] = {"granularity": g, "current": cur.to_json(), "previous": prev.to_json(), "latest_partial": partial}
                if partial:
                    a.assumptions.append(f"The latest {g} is incomplete and is excluded from comparisons.")
    if windows:
        cur_w, prev_w = windows
        rc, ec = a.scalar(f"Totals, {cur_w.label}", measures, [cur_w.filter(date_col)])  # type: ignore[arg-type]
        rp, ep = a.scalar(f"Totals, {prev_w.label}", measures, [prev_w.filter(date_col)])  # type: ignore[arg-type]
        cv, pv, evs = derive(dict(zip(keys, rc, strict=False))), derive(dict(zip(keys, rp, strict=False))), [ec, ep]
        scope = cur_w.label
    else:
        row, ev = a.scalar("Totals, all data", measures)
        cv, pv, evs, scope = derive(dict(zip(keys, row, strict=False))), {}, [ev], "all data"
    labels = {"revenue": "Revenue", "cost": "Cost of goods", "expense": "Expenses", "gross_profit": "Gross profit",
              "net_profit": "Net profit", "gross_margin": "Gross margin", "net_margin": "Net margin"}
    res["kpis"] = [{"key": k, "label": lbl, "format": "percent" if k.endswith("margin") else "currency", "value": cv[k],
                    "previous": pv.get(k),
                    "change": (cv[k] - pv[k]) if k.endswith("margin") and pv.get(k) is not None else pct_change(cv[k], pv.get(k)),
                    "change_kind": "points" if k.endswith("margin") else "relative",
                    "lower_is_better": k in ("cost", "expense"), "evidence": [e.id for e in evs]}
                   for k, lbl in labels.items() if cv.get(k) is not None]
    res["scope"] = scope
    if "net_profit" in cv and cv["net_profit"] is not None and cv["net_profit"] < 0:
        a.find("loss", "negative", f"Net loss of {fmt_money(-cv['net_profit'])} in {scope}",
               f"Revenue {fmt_money(cv.get('revenue'))} did not cover cost of goods and expenses "
               f"({fmt_money((cv.get('cost') or 0) + (cv.get('expense') or 0))}).", evs, value=cv["net_profit"])
    if windows:
        for k in ("gross_margin", "net_margin"):
            if cv.get(k) is not None and pv.get(k) is not None and abs(cv[k] - pv[k]) >= 0.02:
                d = cv[k] - pv[k]
                a.find("margin", "positive" if d > 0 else "negative",
                       f"{labels[k]} {'improved' if d > 0 else 'fell'} {abs(d) * 100:.1f} points in {scope}",
                       f"{cv[k] * 100:.1f}% against {pv[k] * 100:.1f}% in {windows[1].label}.", evs, value=d)
        ch = pct_change(cv.get("expense"), pv.get("expense"))
        rch = pct_change(cv.get("revenue"), pv.get("revenue"))
        if ch is not None and ch >= 0.1 and (rch is None or ch - rch >= 0.05):
            a.find("expense_growth", "warning", f"Expenses rose {fmt_pct(ch, signed=False)} in {scope}"
                   + (f", faster than revenue ({fmt_pct(rch)})" if rch is not None else ""),
                   f"{fmt_money(cv['expense'])} against {fmt_money(pv['expense'])} in {windows[1].label}.", evs, value=ch)
    res["windows"] = windows
    return res


def _expenses(a: Analysis, exp: str, cat: str, windows: Any) -> dict[str, Any]:
    date_col = a.col("date")
    f_cur = [windows[0].filter(date_col)] if windows else []
    scope = windows[0].label if windows else "all data"
    ev = a.run(f"Expenses by category, {scope}", {"dimensions": [{"field": cat}], "measures": [_sum(exp)], "filters": f_cur,
                                                   "sort": [{"by": "m0", "dir": "desc"}], "limit": 500})
    prev: dict[Any, Any] = {}
    evs = [ev]
    if windows:
        evp = a.run(f"Expenses by category, {windows[1].label}", {"dimensions": [{"field": cat}], "measures": [_sum(exp)],
                                                                  "filters": [windows[1].filter(date_col)], "limit": 500})
        prev = {r[0]: r[1] for r in evp.rows}
        evs.append(evp)
    total = sum(r[1] or 0 for r in ev.rows)
    rows = [{"value": r[0], "amount": r[1], "share": (r[1] or 0) / total if total else None, "previous": prev.get(r[0]),
             "change": pct_change(r[1], prev.get(r[0])) if windows else None} for r in ev.rows[:15]]
    risers = sorted([x for x in rows if x["change"] is not None and x["share"] and x["share"] >= 0.03 and x["change"] >= 0.25],
                    key=lambda x: (x["amount"] or 0) - (x["previous"] or 0), reverse=True)
    if risers:
        x = risers[0]
        a.find("expense_category", "warning", f"'{x['value']}' spending rose {fmt_pct(x['change'], signed=False)} in {scope}",
               f"{fmt_money(x['amount'])} against {fmt_money(x['previous'])} in {windows[1].label} "
               f"({fmt_pct(x['share'], signed=False)} of expenses).", evs, value=x["change"],
               entity={"role": "expense_category", "column": cat, "value": x["value"]})
    return {"column": cat, "scope": scope, "total": total, "rows": rows, "evidence": [e.id for e in evs]}


def _budget(a: Analysis, budget: str, actual: str, kind: str, by: str | None) -> dict[str, Any]:
    (b_tot, a_tot), ev_t = a.scalar("Budget and actual, all data", [_sum(budget), _sum(actual)])
    res: dict[str, Any] = {"kind": kind, "budget": b_tot, "actual": a_tot,
                           "variance": (a_tot or 0) - (b_tot or 0), "variance_pct": pct_change(a_tot, b_tot), "evidence": [ev_t.id]}
    over_word = "over" if kind == "expense" else "above"
    if by:
        ev = a.run("Budget and actual by line", {"dimensions": [{"field": by}], "measures": [_sum(budget), _sum(actual)], "limit": 500})
        lines = []
        for r in ev.rows:
            b, act = r[1], r[2]
            lines.append({"value": r[0], "budget": b, "actual": act, "variance": (act or 0) - (b or 0), "variance_pct": pct_change(act, b)})
        lines.sort(key=lambda x: x["variance"], reverse=(kind == "expense"))
        res["by"] = by
        res["lines"] = lines[:25]
        res["evidence"].append(ev.id)
        if kind == "expense":
            over = [x for x in lines if x["variance_pct"] is not None and x["variance_pct"] > OVERSPEND_THRESHOLD]
            if over:
                a.find("overspend", "negative", f"{len(over)} budget line{'s are' if len(over) > 1 else ' is'} more than "
                       f"{int(OVERSPEND_THRESHOLD * 100)}% over budget",
                       "; ".join(f"{x['value']}: {fmt_money(x['actual'])} vs {fmt_money(x['budget'])} ({fmt_pct(x['variance_pct'])})"
                                 for x in over[:3]) + ".", [ev_t, ev], value=len(over))
    vp = res["variance_pct"]
    if vp is not None and abs(vp) >= 0.05:
        bad = (vp > 0) == (kind == "expense")
        a.find("budget", "negative" if bad else "positive",
               f"{'Spending' if kind == 'expense' else 'Revenue'} is {fmt_pct(abs(vp), signed=False)} "
               f"{over_word if vp > 0 else 'under' if kind == 'expense' else 'below'} budget",
               f"Actual {fmt_money(a_tot)} against a budget of {fmt_money(b_tot)} (all rows in the data).", [ev_t], value=vp)
    return res


def _ageing(a: Analysis, due: str, due_date: str, as_of: dt.date | None) -> dict[str, Any]:
    open_f: list[dict[str, Any]] = [{"field": due, "op": "gt", "value": 0}]
    if a.col("paid_date"):
        open_f.append({"field": a.col("paid_date"), "op": "is_null"})
    if as_of is None:
        latest: list[dt.date] = []
        for c in (a.col("date"), a.col("paid_date")):
            if c:
                (mx,), _ = a.scalar(f"Latest {c}", [{"field": c, "agg": "max"}])
                d = parse_date(mx)
                if d:
                    latest.append(d)
        today = dt.date.today()
        as_of = min(max(latest), today) if latest else today
        a.assumptions.append(f"Balances are aged as of {as_of.isoformat()}"
                             + (" (the latest transaction date in the data)." if latest and as_of != today else " (today)."))
    day0: dt.date = as_of
    (total, n_open), ev_tot = a.scalar("Outstanding balance", [_sum(due), {"agg": "count"}], open_f)
    buckets: list[dict[str, Any]] = []
    evs = [ev_tot]
    for label, lo, hi in AR_BUCKETS:
        if lo is None:
            rng = {"from": (day0 + dt.timedelta(days=hi or 0)).isoformat()}  # due today or later
        else:
            rng = {"to": (day0 - dt.timedelta(days=lo)).isoformat()}
            if hi is not None:
                rng["from"] = (day0 - dt.timedelta(days=hi)).isoformat()
        (amt, n), ev = a.scalar(f"Outstanding, {label.lower()}", [_sum(due), {"agg": "count"}],
                                open_f + [{"field": due_date, "op": "date_range", "value": rng}])
        buckets.append({"label": label, "amount": amt or 0, "count": n or 0, "evidence": ev.id})
        evs.append(ev)
    overdue = sum(b["amount"] for b in buckets[1:])
    res: dict[str, Any] = {"as_of": day0.isoformat(), "total": total or 0, "open_items": n_open or 0, "buckets": buckets,
                           "overdue": overdue, "overdue_share": overdue / total if total else None, "evidence": [e.id for e in evs]}
    direction = a.col("direction")
    if direction:
        ev_d = a.run("Outstanding by type", {"dimensions": [{"field": direction}], "measures": [_sum(due)], "filters": open_f})
        res["by_type"] = [{"value": r[0], "amount": r[1]} for r in ev_d.rows]
    party = a.col("customer") or a.col("supplier")
    if party:
        ev_p = a.run("Largest overdue balances", {"dimensions": [{"field": party}], "measures": [_sum(due)],
                                                  "filters": open_f + [{"field": due_date, "op": "date_range",
                                                                        "value": {"to": (day0 - dt.timedelta(days=1)).isoformat()}}],
                                                  "sort": [{"by": "m0", "dir": "desc"}], "limit": 10})
        res["top_overdue"] = [{"value": r[0], "amount": r[1]} for r in ev_p.rows]
        evs.append(ev_p)
    unknown = (total or 0) - sum(b["amount"] for b in buckets)
    if abs(unknown) > 0.005 * max(total or 0, 1):
        res["undated_amount"] = unknown
        a.limitations.append(f"{fmt_money(unknown)} of the outstanding balance has no due date and is not in any ageing bucket.")
    if total and overdue / total >= 0.25:
        late = buckets[-1]["amount"]
        a.find("overdue", "negative", f"{fmt_pct(overdue / total, signed=False)} of outstanding balances are overdue",
               f"{fmt_money(overdue)} of {fmt_money(total)} is past its due date; {fmt_money(late)} is more than 90 days late."
               + (f" Largest: {res['top_overdue'][0]['value']} ({fmt_money(res['top_overdue'][0]['amount'])})." if res.get("top_overdue") else ""),
               evs, value=overdue)
    return res

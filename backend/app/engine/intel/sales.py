"""Sales Intelligence: revenue, growth, product / customer / salesperson / regional / channel performance,
concentration and target tracking, computed from the dataset's business roles.

Deterministic: every figure is the result of a validated query spec (see ``common.Analysis``). Comparisons use the
latest *complete* period against the one before; a partial latest period is never compared with a full one.
Forecasting lives in the predictive module, not here.
"""

from __future__ import annotations

import math
from typing import Any

from app.engine.analytics import query as q
from app.engine.intel.common import (
    Analysis,
    Evidence,
    comparison_windows,
    fmt_money,
    fmt_pct,
    latest_partial,
    parse_date,
    pct_change,
    pick_period,
)
from app.engine.semantic.roles import ROLES, RoleMapping

BREAKDOWN_ROLES = ["product", "category", "customer", "customer_segment", "salesperson", "region", "channel"]
MIN_SHARE_FOR_MOVER = 0.02  # ignore movements of entities smaller than 2% of the period
MOVER_THRESHOLD = 0.15


def required_roles() -> dict[str, Any]:
    return {"any_of": [["revenue"], ["quantity"]], "recommended": ["date", "product", "customer", "order_id"]}


def _primary(roles: RoleMapping) -> tuple[dict[str, Any], str, str] | None:
    if roles.col("revenue"):
        return {"field": roles.col("revenue"), "agg": "sum"}, "Revenue", "currency"
    if roles.col("quantity"):
        return {"field": roles.col("quantity"), "agg": "sum"}, "Units sold", "number"
    return None


def analyze_sales(ctx: q.DatasetContext, roles: RoleMapping, currency: str = "") -> dict[str, Any]:
    a = Analysis(ctx, roles)
    prim = _primary(roles)
    if prim is None:
        return {"module": "sales", "status": "insufficient",
                "missing": ["revenue"], "message": "Map a revenue (or quantity) column to analyse sales.",
                "roles_used": {}}
    metric, metric_label, metric_fmt = prim
    if metric_label != "Revenue":
        a.assumptions.append("No revenue column is mapped, so performance is measured in units sold.")

    date_col = a.col("date")
    out: dict[str, Any] = {"module": "sales", "status": "ready", "metric": {"label": metric_label, "format": metric_fmt,
                                                                              "currency": currency}}

    # ---------------------------------------------------------- period setup
    windows = None
    if date_col:
        (dmin, dmax), ev_range = a.scalar("Date range of the data", [{"field": date_col, "agg": "min"},
                                                                     {"field": date_col, "agg": "max"}])
        first, last = parse_date(dmin), parse_date(dmax)
        if first and last:
            g = pick_period((last - first).days)
            cur, prev, partial = comparison_windows(first, last, g, latest_partial(a, date_col, g, last))
            enough = prev.start >= first and prev.start < prev.end and cur.start >= first
            out["period"] = {"granularity": g, "data_from": first.isoformat(), "data_to": last.isoformat(),
                             "current": cur.to_json(), "previous": prev.to_json() if enough else None,
                             "latest_partial": partial}
            if partial:
                a.assumptions.append(f"The data ends on {last.isoformat()}, part-way through a {g}; that partial {g} "
                                     f"is shown in the trend but excluded from comparisons.")
            if enough:
                windows = (cur, prev)
            else:
                a.limitations.append(f"There is less than two complete {g}s of data, so period-over-period "
                                     "comparisons are not available.")
    else:
        a.limitations.append("No transaction date is mapped: trends and growth can't be calculated.")

    # ---------------------------------------------------------- headline KPIs
    kpis: list[dict[str, Any]] = []
    measures: list[dict[str, Any]] = [metric]
    keys = ["primary"]
    if roles.col("order_id"):
        measures.append({"field": roles.col("order_id"), "agg": "count_distinct"})
        keys.append("orders")
    if roles.col("customer"):
        measures.append({"field": roles.col("customer"), "agg": "count_distinct"})
        keys.append("customers")
    if roles.col("quantity") and metric_label == "Revenue":
        measures.append({"field": roles.col("quantity"), "agg": "sum"})
        keys.append("units")
    profit_mode = "profit" if roles.col("profit") else "cost" if roles.col("cost") and metric_label == "Revenue" else None
    if profit_mode:
        measures.append({"field": roles.col(profit_mode), "agg": "sum"})
        keys.append(profit_mode)

    def kpi_values(filters: list[dict[str, Any]] | None, title: str) -> tuple[dict[str, Any], Evidence]:
        row, ev = a.scalar(title, measures, filters)
        vals = dict(zip(keys, row, strict=False))
        if "orders" in vals and isinstance(vals["primary"], (int, float)) and vals["orders"]:
            vals["aov"] = vals["primary"] / vals["orders"]
        if profit_mode and isinstance(vals["primary"], (int, float)) and vals["primary"]:
            p = vals[profit_mode] if profit_mode == "profit" else vals["primary"] - (vals[profit_mode] or 0)
            vals["margin"] = p / vals["primary"]
            vals["profit_value"] = p
        return vals, ev

    if windows:
        cur_w, prev_w = windows
        cur_v, ev_cur = kpi_values([cur_w.filter(date_col)], f"Headline figures, {cur_w.label}")  # type: ignore[arg-type]
        prev_v, ev_prev = kpi_values([prev_w.filter(date_col)], f"Headline figures, {prev_w.label}")  # type: ignore[arg-type]
        evs = [ev_cur, ev_prev]
    else:
        cur_v, ev_cur = kpi_values(None, "Headline figures, all data")
        prev_v, evs = {}, [ev_cur]
    labels = {"primary": (metric_label, metric_fmt), "orders": ("Orders", "number"), "customers": ("Active customers", "number"),
              "units": ("Units sold", "number"), "aov": ("Average order value", "currency"),
              "profit_value": ("Gross profit", "currency"), "margin": ("Gross margin", "percent")}
    for k, (label, f) in labels.items():
        if k in cur_v and cur_v[k] is not None:
            kpis.append({"key": k, "label": label, "format": f, "value": cur_v[k], "previous": prev_v.get(k),
                         "change": (cur_v[k] - prev_v[k]) if k == "margin" and prev_v.get(k) is not None
                         else pct_change(cur_v[k], prev_v.get(k)),
                         "change_kind": "points" if k == "margin" else "relative",
                         "evidence": [e.id for e in evs]})
    out["kpis"] = kpis

    if windows:
        ch = pct_change(cur_v.get("primary"), prev_v.get("primary"))
        if ch is not None and abs(ch) >= 0.05:
            a.find("growth" if ch > 0 else "decline", "positive" if ch > 0 else "negative",
                   f"{metric_label} {'grew' if ch > 0 else 'fell'} {fmt_pct(abs(ch), signed=False)} in {cur_w.label}",
                   f"{metric_label} was {fmt_money(cur_v['primary'])} in {cur_w.label} against {fmt_money(prev_v['primary'])} "
                   f"in {prev_w.label}.", evs, metric=metric_label, value=ch)
        elif ch is not None:
            a.find("stable", "neutral", f"{metric_label} was steady in {cur_w.label} ({fmt_pct(ch)})",
                   f"{fmt_money(cur_v['primary'])} against {fmt_money(prev_v['primary'])} in {prev_w.label}.", evs,
                   metric=metric_label, value=ch)
        if "aov" in cur_v and prev_v.get("aov"):
            c = pct_change(cur_v["aov"], prev_v["aov"])
            if c is not None and abs(c) >= 0.1:
                a.find("aov", "positive" if c > 0 else "negative",
                       f"Average order value {'rose' if c > 0 else 'dropped'} {fmt_pct(abs(c), signed=False)}",
                       f"{fmt_money(cur_v['aov'])} per order in {cur_w.label} against {fmt_money(prev_v['aov'])} in "
                       f"{prev_w.label} ({cur_v.get('orders'):,} vs {prev_v.get('orders'):,} orders).", evs, value=c)
        if "margin" in cur_v and prev_v.get("margin") is not None:
            d = cur_v["margin"] - prev_v["margin"]
            if abs(d) >= 0.02:
                a.find("margin", "positive" if d > 0 else "negative",
                       f"Gross margin {'improved' if d > 0 else 'narrowed'} by {abs(d) * 100:.1f} points",
                       f"{cur_v['margin'] * 100:.1f}% in {cur_w.label} against {prev_v['margin'] * 100:.1f}% in {prev_w.label}.",
                       evs, value=d)

    # ---------------------------------------------------------- trend
    if date_col and out.get("period"):
        g = out["period"]["granularity"]
        tm = [metric] + ([{"field": roles.col("target"), "agg": "sum"}] if roles.col("target") else [])
        ev_t = a.run(f"{metric_label} by {g}", {"dimensions": [{"field": date_col, "granularity": g}],
                                                "measures": tm, "limit": 400})
        out["trend"] = {"evidence": ev_t.id, "granularity": g,
                        "points": [{"period": r[0], "value": r[1], **({"target": r[2]} if len(r) > 2 else {})}
                                   for r in ev_t.rows if r[0] is not None]}

    # ---------------------------------------------------------- breakdowns
    breakdowns = []
    for role in BREAKDOWN_ROLES:
        col = roles.col(role)
        if not col:
            continue
        breakdowns.append(_breakdown(a, role, col, metric, metric_label, windows, date_col))
    out["breakdowns"] = breakdowns

    # ---------------------------------------------------------- concentration
    for role in ("customer", "product"):
        col = roles.col(role)
        if col:
            conc = _concentration(a, role, col, metric, metric_label)
            if conc:
                out.setdefault("concentration", []).append(conc)

    # ---------------------------------------------------------- targets
    if roles.col("target") and metric_label == "Revenue":
        out["targets"] = _targets(a, roles.col("target"), metric, windows, date_col, cur_v)  # type: ignore[arg-type]

    out["findings"] = [f.to_json() for f in a.findings]
    out["evidence"] = [e.to_json() for e in a.evidence]
    out["assumptions"] = a.assumptions
    out["limitations"] = a.limitations
    out["roles_used"] = {k: v for k, v in roles.roles.items() if v.get("column")}
    return out


def _breakdown(a: Analysis, role: str, col: str, metric: dict[str, Any], metric_label: str, windows: Any,
               date_col: str | None) -> dict[str, Any]:
    label = ROLES[role].label
    base_filters = [windows[0].filter(date_col)] if windows else []
    scope = windows[0].label if windows else "all data"
    ev_cur = a.run(f"{metric_label} by {label.lower()}, {scope}",
                   {"dimensions": [{"field": col}], "measures": [metric], "filters": base_filters,
                    "sort": [{"by": "m0", "dir": "desc"}], "limit": 2000})
    total = sum(r[1] for r in ev_cur.rows if isinstance(r[1], (int, float)))
    prev_map: dict[Any, float] = {}
    evs = [ev_cur]
    if windows:
        ev_prev = a.run(f"{metric_label} by {label.lower()}, {windows[1].label}",
                        {"dimensions": [{"field": col}], "measures": [metric], "filters": [windows[1].filter(date_col)],
                         "sort": [{"by": "m0", "dir": "desc"}], "limit": 2000})
        prev_map = {r[0]: r[1] for r in ev_prev.rows if isinstance(r[1], (int, float))}
        evs.append(ev_prev)
        if ev_cur.truncated or ev_prev.truncated:
            a.limitations.append(f"Only the top 2,000 {label.lower()} values were compared period over period.")
    rows = []
    for r in ev_cur.rows[:10]:
        v = r[1] if isinstance(r[1], (int, float)) else 0
        rows.append({"value": r[0], "metric": v, "share": v / total if total else None,
                     "previous": prev_map.get(r[0]), "change": pct_change(v, prev_map.get(r[0])) if windows else None})
    result = {"role": role, "column": col, "label": label, "scope": scope, "total": total, "count": len(ev_cur.rows),
              "rows": rows, "evidence": [e.id for e in evs]}
    if ev_cur.rows and total > 0 and len(ev_cur.rows) > 1:
        top = ev_cur.rows[0]
        share = top[1] / total if isinstance(top[1], (int, float)) else 0
        if share >= 0.25:
            a.find("top", "neutral", f"{top[0]} is the leading {label.lower()} with {fmt_pct(share, signed=False)} of {metric_label.lower()}",
                   f"{fmt_money(top[1])} of {fmt_money(total)} in {scope}, across {len(ev_cur.rows):,} {label.lower()} values.",
                   [ev_cur], metric=metric_label, value=share, entity={"role": role, "column": col, "value": top[0]})
    if windows and prev_map:
        cur_map = {r[0]: (r[1] if isinstance(r[1], (int, float)) else 0) for r in ev_cur.rows}
        prev_total = sum(prev_map.values()) or 0
        movers = []
        for k in set(cur_map) | set(prev_map):
            c, p = cur_map.get(k, 0), prev_map.get(k, 0)
            size = max(c / total if total else 0, p / prev_total if prev_total else 0)
            if k is None or size < MIN_SHARE_FOR_MOVER or not p:
                continue
            ch = (c - p) / abs(p)
            if abs(ch) >= MOVER_THRESHOLD:
                movers.append((c - p, ch, k, c, p))
        movers.sort(key=lambda m: m[0])
        result["movers"] = [{"value": k, "metric": c, "previous": p, "delta": d, "change": ch}
                            for d, ch, k, c, p in (movers[:3] + movers[-3:] if len(movers) > 6 else movers)]
        if movers and movers[0][0] < 0:
            d, ch, k, c, p = movers[0]
            a.find("decline", "negative", f"{label} '{k}' fell {fmt_pct(abs(ch), signed=False)} in {windows[0].label}",
                   f"{fmt_money(c)} against {fmt_money(p)} in {windows[1].label}: the largest drop among {label.lower()} values "
                   f"({fmt_money(d)}).", evs, metric=metric_label, value=ch,
                   entity={"role": role, "column": col, "value": k})
        if movers and movers[-1][0] > 0:
            d, ch, k, c, p = movers[-1]
            a.find("growth", "positive", f"{label} '{k}' grew {fmt_pct(ch, signed=False)} in {windows[0].label}",
                   f"{fmt_money(c)} against {fmt_money(p)} in {windows[1].label}: the largest gain among {label.lower()} values "
                   f"(+{fmt_money(d)}).", evs, metric=metric_label, value=ch,
                   entity={"role": role, "column": col, "value": k})
    return result


def _concentration(a: Analysis, role: str, col: str, metric: dict[str, Any], metric_label: str) -> dict[str, Any] | None:
    (n_distinct, total), ev_n = a.scalar(f"Number of {ROLES[role].label.lower()} values and total {metric_label.lower()}",
                                         [{"field": col, "agg": "count_distinct"}, metric])
    if not n_distinct or n_distinct < 10 or not isinstance(total, (int, float)) or total <= 0:
        return None
    k = max(1, math.ceil(n_distinct * 0.2))
    if k > 5000:
        return None
    ev_top = a.run(f"Top 20% of {ROLES[role].label.lower()} values by {metric_label.lower()}",
                   {"dimensions": [{"field": col}], "measures": [metric], "sort": [{"by": "m0", "dir": "desc"}],
                    "filters": [{"field": col, "op": "not_null"}], "limit": k})
    top_sum = sum(r[1] for r in ev_top.rows if isinstance(r[1], (int, float)))
    share = top_sum / total
    res = {"role": role, "column": col, "label": ROLES[role].label, "distinct": n_distinct, "top_n": k,
           "top_share": share, "evidence": [ev_n.id, ev_top.id]}
    if share >= 0.8:
        a.find("concentration", "warning",
               f"Top 20% of {ROLES[role].label.lower()} values bring in {fmt_pct(share, signed=False)} of {metric_label.lower()}",
               f"{k:,} of {n_distinct:,} {ROLES[role].label.lower()} values account for {fmt_money(top_sum)} of "
               f"{fmt_money(total)} (all data). Losing a few of them would have an outsized effect.",
               [ev_n, ev_top], metric=metric_label, value=share)
    return res


def _targets(a: Analysis, target_col: str, metric: dict[str, Any], windows: Any, date_col: str | None,
             cur_v: dict[str, Any]) -> dict[str, Any]:
    a.assumptions.append(f"Targets are the sum of '{target_col}' over the same rows as revenue. If that column repeats "
                         "one quota on every transaction, the target will be overstated.")
    filters = [windows[0].filter(date_col)] if windows else []
    (actual, target), ev = a.scalar(f"Revenue against target, {windows[0].label if windows else 'all data'}",
                                    [metric, {"field": target_col, "agg": "sum"}], filters)
    if not isinstance(target, (int, float)) or target <= 0:
        return {"status": "no_target"}
    att = (actual or 0) / target
    scope = windows[0].label if windows else "the full period"
    res = {"actual": actual, "target": target, "attainment": att, "scope": scope, "evidence": [ev.id]}
    if att > 10:
        a.limitations.append("The target total is far below revenue; check that the target column is mapped correctly.")
    elif att < 0.1:
        a.limitations.append("The target total is far above revenue; the target column may repeat one quota per row.")
    else:
        a.find("target", "positive" if att >= 1 else "negative" if att < 0.9 else "warning",
               f"{fmt_pct(att, signed=False)} of target reached in {scope}",
               f"Revenue {fmt_money(actual)} against a target of {fmt_money(target)} "
               f"({'above' if att >= 1 else 'short'} by {fmt_money(abs((actual or 0) - target))}).", [ev], value=att)
    return res

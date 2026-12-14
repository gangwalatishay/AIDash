"""Automatic dashboard generation: column classification, business-domain detection,
chart recommendation and grid layout. Pure functions over schema + profile."""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass, field
from typing import Any

DOMAINS: dict[str, dict[str, Any]] = {
    "sales": {
        "label": "Sales",
        "keywords": ["revenue", "sales", "order", "customer", "product", "units", "quantity", "qty", "price",
                     "discount", "region", "channel", "invoice", "sku", "category", "store"],
        "priority": ["revenue", "sales", "amount", "profit", "quantity", "units", "orders"],
    },
    "finance": {
        "label": "Profit & Loss",
        "keywords": ["revenue", "cogs", "expense", "gross profit", "operating", "net income", "ebitda",
                     "budget", "actual", "variance", "account", "ledger", "opex", "capex", "cost center", "p&l"],
        "priority": ["net income", "revenue", "gross profit", "expense", "cogs", "actual", "budget"],
    },
    "inventory": {
        "label": "Inventory",
        "keywords": ["sku", "stock", "inventory", "on hand", "reorder", "warehouse", "supplier", "quantity",
                     "backorder", "lead time", "bin", "item"],
        "priority": ["on hand", "stock", "quantity", "inventory", "value", "reorder"],
    },
    "marketing": {
        "label": "Marketing",
        "keywords": ["campaign", "impressions", "clicks", "ctr", "conversions", "spend", "cpc", "cpa", "leads",
                     "channel", "source", "medium", "roas", "sessions", "bounce"],
        "priority": ["conversions", "spend", "clicks", "impressions", "leads", "revenue"],
    },
    "pipeline": {
        "label": "Sales Pipeline",
        "keywords": ["deal", "stage", "opportunity", "pipeline", "close date", "probability", "owner", "won",
                     "lost", "lead", "account", "forecast", "arr", "mrr"],
        "priority": ["amount", "deal value", "value", "arr", "mrr", "probability"],
    },
    "operations": {
        "label": "Operations",
        "keywords": ["ticket", "sla", "resolution", "downtime", "throughput", "defect", "cycle time",
                     "shipment", "delivery", "on time", "incident", "priority", "status", "machine", "shift"],
        "priority": ["throughput", "downtime", "resolution", "defect", "cycle time", "count"],
    },
    "hr": {
        "label": "HR Analytics",
        "keywords": ["employee", "department", "salary", "hire", "termination", "headcount", "gender", "tenure",
                     "attrition", "performance", "job title", "manager", "age", "bonus", "location"],
        "priority": ["salary", "headcount", "tenure", "bonus", "performance", "age"],
    },
}

TIME_NAME_PRIORITY = re.compile(r"(order date|date|created|period|month|transaction|invoice date|close date|hire)", re.I)


def wid() -> str:
    return "w_" + secrets.token_hex(5)


@dataclass
class Classified:
    times: list[dict[str, Any]] = field(default_factory=list)
    measures: list[dict[str, Any]] = field(default_factory=list)
    dims: list[dict[str, Any]] = field(default_factory=list)  # low-card categorical
    high_dims: list[dict[str, Any]] = field(default_factory=list)  # entity-like (names, products)
    geo: list[dict[str, Any]] = field(default_factory=list)
    latlon: tuple[str, str] | None = None
    ids: list[dict[str, Any]] = field(default_factory=list)


def classify(schema: list[dict[str, Any]], profile: dict[str, Any] | None) -> Classified:
    prof = {c["name"]: c for c in (profile or {}).get("columns", [])}
    rows = (profile or {}).get("row_count") or 0
    out = Classified()
    lat = lon = None
    for c in schema:
        p = prof.get(c["name"], {})
        distinct = p.get("distinct_count", c.get("distinct_estimate") or 0)
        nulls = p.get("null_ratio", c.get("null_ratio", 0) or 0)
        if nulls >= 0.95:
            continue
        t = c["type"]
        entry = {**c, "distinct": distinct, "nulls": nulls}
        if t in ("date", "datetime"):
            if distinct > 1:
                out.times.append(entry)
        elif t in ("integer", "float", "currency", "percentage"):
            if distinct > 1 or rows <= 1:
                out.measures.append(entry)
        elif t == "latitude":
            lat = c["name"]
        elif t == "longitude":
            lon = c["name"]
        elif t in ("geo_country", "geo_state"):
            out.geo.append(entry)
            out.dims.append(entry)
        elif t in ("category", "boolean", "geo_city", "year"):
            if 2 <= distinct <= 60:
                out.dims.append(entry)
            elif distinct > 60:
                out.high_dims.append(entry)
        elif t in ("identifier",):
            out.ids.append(entry)
        elif t == "text" and 2 <= distinct <= 5000:
            out.high_dims.append(entry)
    if lat and lon:
        out.latlon = (lat, lon)
    out.times.sort(key=lambda c: (0 if TIME_NAME_PRIORITY.search(c["name"]) else 1, c["nulls"]))
    out.dims.sort(key=lambda c: (_dim_rank(c), c["distinct"]))
    return out


def _dim_rank(c: dict[str, Any]) -> int:
    n = c["name"].lower()
    for i, k in enumerate(["region", "category", "segment", "channel", "department", "stage", "product",
                           "country", "state", "type", "status"]):
        if k in n:
            return i
    return 50 if c["distinct"] > 20 else 20


def detect_domain(schema: list[dict[str, Any]]) -> tuple[str, float, dict[str, float]]:
    names = " | ".join(c["name"].lower() for c in schema)
    scores: dict[str, float] = {}
    for key, d in DOMAINS.items():
        s = 0.0
        for kw in d["keywords"]:
            if re.search(r"(^|[^a-z])" + re.escape(kw) + r"($|[^a-z])", names):
                s += 1.0 if " " not in kw else 1.5
        scores[key] = s
    best = max(scores, key=lambda k: scores[k])
    if scores[best] < 2:
        return "general", scores[best], scores
    return best, scores[best], scores


def _rank_measures(measures: list[dict[str, Any]], domain: str) -> list[dict[str, Any]]:
    prio = DOMAINS.get(domain, {}).get("priority", [])

    def key(c: dict[str, Any]) -> tuple[int, int]:
        n = c["name"].lower()
        for i, p in enumerate(prio):
            if p in n:
                return (i, 0)
        return (len(prio) + (0 if c["type"] == "currency" else 1), 0)

    return sorted(measures, key=key)


def _agg_for(c: dict[str, Any]) -> str:
    if c["type"] == "percentage" or re.search(r"(rate|ratio|price|probability|age|score|rating|tenure|margin)", c["name"], re.I):
        return "avg"
    return "sum"


def _fmt(c: dict[str, Any] | None) -> dict[str, Any]:
    if c is None:
        return {"style": "number", "decimals": 0, "compact": True}
    if c["type"] == "currency":
        return {"style": "currency", "currency": "USD", "decimals": 0, "compact": True}
    if c["type"] == "percentage":
        return {"style": "percent", "decimals": 1}
    return {"style": "number", "decimals": 0 if c["type"] == "integer" else 1, "compact": True}


def pick_granularity(profile: dict[str, Any] | None, time_field: str) -> str:
    import datetime as dt

    for c in (profile or {}).get("columns", []):
        if c["name"] == time_field and c.get("min") and c.get("max"):
            try:
                a = dt.datetime.fromisoformat(str(c["min"])[:19])
                b = dt.datetime.fromisoformat(str(c["max"])[:19])
            except ValueError:
                break
            days = (b - a).days
            if days > 365 * 4:
                return "quarter" if days < 365 * 8 else "year"
            if days >= 60:
                return "month"
            if days >= 14:
                return "week"
            if days >= 2:
                return "day"
            return "hour"
    return "month"


def suggested_calc_fields(schema: list[dict[str, Any]], domain: str) -> list[dict[str, Any]]:
    """Domain KPIs that are only proposed when the required columns are present."""
    names = {c["name"].lower(): c["name"] for c in schema if c["type"] in ("integer", "float", "currency", "percentage")}
    allnames = {c["name"].lower(): c for c in schema}

    def find(*cands: str) -> str | None:
        for cand in cands:
            for low, real in names.items():
                if low == cand or re.search(r"(^|\s|_)" + re.escape(cand) + r"($|\s|_)", low):
                    return real
        return None

    out = []
    rev = find("revenue", "sales", "net sales", "amount")
    profit = find("profit", "gross profit", "net income")
    cost = find("cost", "cogs", "expense", "expenses")
    if rev and profit and rev != profit:
        out.append({"name": "Profit Margin", "expression": f"SUM([{profit}]) / SUM([{rev}])",
                    "format": {"style": "percent", "decimals": 1}})
    elif rev and cost and rev != cost:
        out.append({"name": "Profit Margin", "expression": f"(SUM([{rev}]) - SUM([{cost}])) / SUM([{rev}])",
                    "format": {"style": "percent", "decimals": 1}})
    order_id = next((c["name"] for low, c in allnames.items() if re.search(r"order.?(id|no|number)", low)), None)
    if rev and order_id:
        out.append({"name": "Avg Order Value", "expression": f"SUM([{rev}]) / COUNTD([{order_id}])",
                    "format": {"style": "currency", "currency": "USD", "decimals": 2}})
    clicks, impr, conv, spend = find("clicks"), find("impressions"), find("conversions"), find("spend", "cost")
    if domain == "marketing":
        if clicks and impr:
            out.append({"name": "CTR", "expression": f"SUM([{clicks}]) / SUM([{impr}])", "format": {"style": "percent", "decimals": 2}})
        if spend and conv:
            out.append({"name": "Cost per Conversion", "expression": f"SUM([{spend}]) / SUM([{conv}])",
                        "format": {"style": "currency", "currency": "USD", "decimals": 2}})
    actual, budget = find("actual"), find("budget")
    if actual and budget:
        out.append({"name": "Budget Variance", "expression": f"SUM([{actual}]) - SUM([{budget}])",
                    "format": {"style": "currency", "currency": "USD", "decimals": 0, "compact": True}})
    return out


def generate_dashboard(schema: list[dict[str, Any]], profile: dict[str, Any] | None, dataset_name: str,
                       calc_fields: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    cls = classify(schema, profile)
    domain, _, scores = detect_domain(schema)
    measures = _rank_measures(cls.measures, domain)
    calc_fields = calc_fields or []
    time = cls.times[0]["name"] if cls.times else None
    g = pick_granularity(profile, time) if time else None
    widgets: list[dict[str, Any]] = []
    rationale: list[str] = []

    # --- KPI row
    kpis: list[dict[str, Any]] = []
    for m in measures[:3]:
        agg = _agg_for(m)
        kpis.append(_kpi(f"{'Total' if agg == 'sum' else 'Average'} {m['name']}", {"field": m["name"], "agg": agg}, _fmt(m), time, g))
    for cf in calc_fields:
        if cf.get("kind") == "aggregate" and len(kpis) < 4:
            kpis.append(_kpi(cf["name"], {"calc": cf["name"]}, cf.get("format") or _fmt(None), time, g))
    if len(kpis) < 4:
        ident = cls.ids[0]["name"] if cls.ids else None
        if ident and re.search(r"order|deal|ticket|invoice|transaction|employee", ident, re.I):
            kpis.append(_kpi(f"Unique {ident}", {"field": ident, "agg": "count_distinct"}, _fmt(None), time, g))
        else:
            kpis.append(_kpi("Records", {"agg": "count"}, _fmt(None), time, g))
    kpis = kpis[:4]
    w = 12 // max(len(kpis), 1)
    for i, k in enumerate(kpis):
        k["layout"] = {"x": i * w, "y": 0, "w": w, "h": 3}
        widgets.append(k)
    if kpis:
        rationale.append("KPI cards summarize the most important numeric metrics" +
                         (f" with {g}-over-{g} change based on {time}." if time else "."))

    y = 3
    primary = measures[0] if measures else None
    pm = {"field": primary["name"], "agg": _agg_for(primary)} if primary else {"agg": "count"}
    pfmt = _fmt(primary)
    pname = primary["name"] if primary else "Records"

    # --- trend
    if time:
        trend_type = "area" if domain in ("finance", "inventory") else "line"
        widgets.append(_w(trend_type, f"{pname} over time", {"dimensions": [{"field": time, "granularity": g}],
                                                             "measures": [pm]}, pfmt, {"x": 0, "y": y, "w": 8, "h": 8},
                          {"x_label": time, "y_label": pname}))
        rationale.append(f"{time} is a date column, so {pname} is shown as a trend over time.")
        donut_dim = next((d for d in cls.dims if d["distinct"] <= 8), None)
        if donut_dim:
            widgets.append(_w("donut", f"{pname} by {donut_dim['name']}",
                              {"dimensions": [{"field": donut_dim["name"]}], "measures": [pm], "limit": 8},
                              pfmt, {"x": 8, "y": y, "w": 4, "h": 8}))
            rationale.append(f"{donut_dim['name']} has few categories ({donut_dim['distinct']}), suitable for a donut chart.")
        else:
            widgets.append(_w("insights", "Key insights", {}, {}, {"x": 8, "y": y, "w": 4, "h": 8}))
        y += 8

    # --- categorical comparisons
    bar_dims = cls.dims[:2] if cls.dims else []
    if bar_dims:
        d0 = bar_dims[0]
        widgets.append(_w("bar", f"{pname} by {d0['name']}", {"dimensions": [{"field": d0["name"]}], "measures": [pm],
                                                             "limit": 15, "sort": [{"by": "m0", "dir": "desc"}]},
                          pfmt, {"x": 0, "y": y, "w": 6, "h": 8}, {"x_label": d0["name"], "y_label": pname}))
        rationale.append(f"{d0['name']} is a low-cardinality category, so {pname} is compared across it as a bar chart.")
        if time and len(cls.dims) >= 1:
            sdim = next((d for d in cls.dims if d["distinct"] <= 6), d0)
            widgets.append(_w("stacked_column", f"{pname} by {sdim['name']} over time",
                              {"dimensions": [{"field": time, "granularity": g}], "measures": [pm],
                               "breakdown": {"field": sdim["name"], "limit": 6}},
                              pfmt, {"x": 6, "y": y, "w": 6, "h": 8}))
        elif len(bar_dims) > 1:
            d1 = bar_dims[1]
            widgets.append(_w("stacked_bar", f"{pname} by {d0['name']} and {d1['name']}",
                              {"dimensions": [{"field": d0["name"]}], "measures": [pm],
                               "breakdown": {"field": d1["name"], "limit": 6}, "limit": 15},
                              pfmt, {"x": 6, "y": y, "w": 6, "h": 8}))
        y += 8

    # --- geography
    if cls.geo:
        geo = cls.geo[0]
        widgets.append(_w("map", f"{pname} by {geo['name']}", {"dimensions": [{"field": geo["name"]}], "measures": [pm],
                                                              "limit": 300},
                          pfmt, {"x": 0, "y": y, "w": 6, "h": 9},
                          {"map": {"region": "usa" if geo["type"] == "geo_state" else "world"}}))
        rationale.append(f"{geo['name']} contains geographic names, shown on a choropleth map.")
    elif cls.latlon:
        lat, lon = cls.latlon
        widgets.append(_w("map", "Locations", {"dimensions": [{"field": lat}, {"field": lon}], "measures": [pm],
                                               "limit": 2000},
                          pfmt, {"x": 0, "y": y, "w": 6, "h": 9}, {"map": {"region": "world", "mode": "bubble"}}))

    # --- relationships
    if len(measures) >= 2:
        m1, m2 = measures[0], measures[1]
        entity = _entity_dim(cls)
        if entity:
            widgets.append(_w("scatter", f"{m1['name']} vs {m2['name']}",
                              {"dimensions": [{"field": entity["name"]}],
                               "measures": [{"field": m1["name"], "agg": _agg_for(m1)}, {"field": m2["name"], "agg": _agg_for(m2)}],
                               "limit": 500},
                              _fmt(m1), {"x": 6 if (cls.geo or cls.latlon) else 0, "y": y, "w": 6, "h": 9},
                              {"x_label": m1["name"], "y_label": m2["name"]}))
            rationale.append(f"{m1['name']} and {m2['name']} are both numeric; a scatter plot per {entity['name']} shows their relationship.")
        if time and not (cls.geo or cls.latlon):
            widgets.append(_w("combo", f"{m1['name']} and {m2['name']} trend",
                              {"dimensions": [{"field": time, "granularity": g}],
                               "measures": [{"field": m1["name"], "agg": _agg_for(m1)}, {"field": m2["name"], "agg": _agg_for(m2)}]},
                              _fmt(m1), {"x": 6, "y": y, "w": 6, "h": 9}, {"line_measures": [1]}))
        y += 9
    elif cls.geo or cls.latlon:
        y += 9

    # --- top entities table
    table_dim = _entity_dim(cls)
    if table_dim:
        tm = [{"field": m["name"], "agg": _agg_for(m)} for m in measures[:4]] or [{"agg": "count"}]
        widgets.append(_w("table", f"Top {table_dim['name']}", {"dimensions": [{"field": table_dim["name"]}],
                                                                "measures": tm, "limit": 50,
                                                                "sort": [{"by": "m0", "dir": "desc"}]},
                          pfmt, {"x": 0, "y": y, "w": 8, "h": 9}))
        if time:
            widgets.append(_w("insights", "Key insights", {}, {}, {"x": 8, "y": y, "w": 4, "h": 9}))
        y += 9
    if not any(wd["type"] == "insights" for wd in widgets):
        widgets.append(_w("insights", "Key insights", {}, {}, {"x": 0, "y": y, "w": 12, "h": 6}))
        y += 6

    filters = []
    if time:
        filters.append({"id": "f_time", "field": time, "type": "date_range", "label": time, "scope": "all"})
    for d in cls.dims[:3]:
        filters.append({"id": "f_" + secrets.token_hex(3), "field": d["name"], "type": "multi_select",
                        "label": d["name"], "scope": "all"})

    label = DOMAINS.get(domain, {}).get("label", "Overview")
    return {
        "name": f"{dataset_name} — {label} dashboard",
        "domain": domain,
        "domain_scores": scores,
        "config": {"widgets": widgets, "filters": filters, "version": 1},
        "rationale": rationale,
    }


def _entity_dim(cls: Classified) -> dict[str, Any] | None:
    if cls.high_dims:
        return sorted(cls.high_dims, key=lambda c: c["distinct"])[0]
    if cls.dims:
        return max(cls.dims, key=lambda c: c["distinct"])
    return None


def _kpi(title: str, measure: dict[str, Any], fmt: dict[str, Any], time: str | None, g: str | None) -> dict[str, Any]:
    q: dict[str, Any] = {"measures": [measure]}
    if time:
        q["comparison"] = {"time_field": time, "granularity": g or "month"}
    return {"id": wid(), "type": "kpi", "title": title, "query": q, "options": {"format": fmt}, "layout": {}}


def _w(type_: str, title: str, query: dict[str, Any], fmt: dict[str, Any], layout: dict[str, int],
       extra: dict[str, Any] | None = None) -> dict[str, Any]:
    opts: dict[str, Any] = {"format": fmt, "show_legend": True}
    opts.update(extra or {})
    return {"id": wid(), "type": type_, "title": title, "query": query, "options": opts, "layout": layout}

"""Deterministic business insights. Every statement is derived from a query over the actual
dataset (respecting active filters) and carries the evidence numbers it was computed from."""

from __future__ import annotations

import math
import statistics
from typing import Any

from app.engine.analytics.duck import execute, quote_ident
from app.engine.analytics.query import DatasetContext, build_where, jsonable
from app.engine.autodash.generator import _agg_for, _rank_measures, classify, detect_domain, pick_granularity


def fmt_num(v: float | None, style: str = "number") -> str:
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return "n/a"
    if style == "percent":
        return f"{v * 100:.1f}%"
    a = abs(v)
    prefix = "$" if style == "currency" else ""
    sign = "-" if v < 0 else ""
    for div, suf in ((1e12, "T"), (1e9, "B"), (1e6, "M"), (1e3, "K")):
        if a >= div:
            return f"{sign}{prefix}{a / div:.1f}{suf}"
    return f"{sign}{prefix}{a:,.0f}" if a >= 100 or float(a).is_integer() else f"{sign}{prefix}{a:,.2f}"


def pct(v: float) -> str:
    return f"{v * 100:+.1f}%"


def compute_insights(ctx: DatasetContext, profile: dict[str, Any] | None, filters: list | None = None,
                     limit: int = 10) -> list[dict[str, Any]]:
    schema = ctx.schema
    cls = classify(schema, profile)
    domain, _, _ = detect_domain(schema)
    measures = _rank_measures(cls.measures, domain)
    where, params = build_where(ctx, filters)
    src = f"(SELECT * FROM {ctx.source_sql}) __s"
    out: list[dict[str, Any]] = []

    total_rows = execute(f"SELECT count(*) FROM {src} WHERE {where}", params, org_id=ctx.org_id).rows[0][0]
    if total_rows == 0:
        return [{"id": "empty", "kind": "empty", "severity": "neutral", "title": "No matching data",
                 "text": "No rows match the current filters.", "evidence": {"rows": 0}}]

    if not measures:
        m_name, m_sql, style, agg = "Records", "count(*)", "number", "count"
    else:
        m = measures[0]
        agg = _agg_for(m)
        m_name = m["name"]
        m_sql = f"{agg}({quote_ident(m_name)})"
        style = "currency" if m["type"] == "currency" else "percent" if m["type"] == "percentage" else "number"
    label = f"{'average ' if agg == 'avg' else ''}{m_name}"

    # ---------------- category performance
    for d in cls.dims[:2]:
        dq = quote_ident(d["name"])
        rows = execute(
            f"SELECT CAST({dq} AS VARCHAR), {m_sql} v FROM {src} WHERE {where} AND {dq} IS NOT NULL "
            f"GROUP BY 1 HAVING v IS NOT NULL ORDER BY v DESC", params, org_id=ctx.org_id).rows
        if len(rows) < 2:
            continue
        total = sum(r[1] for r in rows if r[1] is not None)
        top, bottom = rows[0], rows[-1]
        if agg == "sum" and total and total > 0:
            share = top[1] / total
            out.append({
                "kind": "top_performer", "severity": "positive", "metric": m_name, "dimension": d["name"],
                "title": f"{top[0]} leads {d['name']}",
                "text": f"{top[0]} is the highest {d['name']} by {label} with {fmt_num(top[1], style)} "
                        f"({share * 100:.1f}% of the total {fmt_num(total, style)}).",
                "evidence": {"value": top[1], "share": share, "total": total, "category": top[0]},
            })
            out.append({
                "kind": "bottom_performer", "severity": "negative", "metric": m_name, "dimension": d["name"],
                "title": f"{bottom[0]} trails {d['name']}",
                "text": f"{bottom[0]} has the lowest {label} among {len(rows)} {d['name']} values "
                        f"at {fmt_num(bottom[1], style)} ({bottom[1] / total * 100:.1f}% of total).",
                "evidence": {"value": bottom[1], "share": bottom[1] / total, "category": bottom[0]},
            })
            if len(rows) >= 5:
                k = max(1, math.ceil(len(rows) * 0.2))
                top_share = sum(r[1] for r in rows[:k]) / total
                if top_share >= 0.5:
                    out.append({
                        "kind": "concentration", "severity": "neutral", "metric": m_name, "dimension": d["name"],
                        "title": f"{m_name} is concentrated",
                        "text": f"The top {k} of {len(rows)} {d['name']} values account for {top_share * 100:.0f}% of {label}.",
                        "evidence": {"top_k": k, "count": len(rows), "share": top_share},
                    })
        else:
            out.append({
                "kind": "top_performer", "severity": "positive", "metric": m_name, "dimension": d["name"],
                "title": f"{top[0]} has the highest {label}",
                "text": f"{top[0]} has the highest {label} ({fmt_num(top[1], style)}); "
                        f"{bottom[0]} has the lowest ({fmt_num(bottom[1], style)}).",
                "evidence": {"top": top[1], "bottom": bottom[1]},
            })

    # ---------------- trends over time
    if cls.times:
        t = cls.times[0]["name"]
        g = pick_granularity(profile, t)
        if g == "hour":
            g = "day"
        tq = f"CAST({quote_ident(t)} AS TIMESTAMP)"
        series = execute(
            f"SELECT CAST(date_trunc('{g}', {tq}) AS DATE) p, {m_sql} FROM {src} WHERE {where} AND {tq} IS NOT NULL "
            f"GROUP BY 1 ORDER BY 1", params, org_id=ctx.org_id).rows
        series = [(p, float(v)) for p, v in series if v is not None]
        if len(series) >= 3:
            vals = [v for _, v in series]
            n = len(vals)
            xs = list(range(n))
            mx, my = statistics.fmean(xs), statistics.fmean(vals)
            sxx = sum((x - mx) ** 2 for x in xs)
            slope = sum((x - mx) * (y - my) for x, y in zip(xs, vals, strict=True)) / sxx if sxx else 0
            rel = slope / abs(my) if my else 0
            first, last = series[0], series[-1]
            if abs(rel) >= 0.01:
                direction = "upward" if slope > 0 else "downward"
                out.append({
                    "kind": "trend", "severity": "positive" if slope > 0 else "negative", "metric": m_name,
                    "title": f"{m_name} is trending {'up' if slope > 0 else 'down'}",
                    "text": f"{label.capitalize()} shows {'an' if direction[0] in 'aeiou' else 'a'} {direction} trend across {n} {g}s "
                            f"(about {abs(rel) * 100:.1f}% of the average per {g}), from {fmt_num(first[1], style)} "
                            f"in {_period(first[0], g)} to {fmt_num(last[1], style)} in {_period(last[0], g)}.",
                    "evidence": {"slope": slope, "relative_slope": rel, "periods": n},
                })
            else:
                out.append({
                    "kind": "trend", "severity": "neutral", "metric": m_name, "title": f"{m_name} is stable",
                    "text": f"{label.capitalize()} has been broadly flat over {n} {g}s (average {fmt_num(my, style)} per {g}).",
                    "evidence": {"slope": slope, "periods": n},
                })
            prev = series[-2]
            if prev[1]:
                ch = (last[1] - prev[1]) / abs(prev[1])
                if abs(ch) >= 0.02:
                    out.append({
                        "kind": "period_change", "severity": "positive" if ch > 0 else "negative", "metric": m_name,
                        "title": f"{_period(last[0], g)} vs {_period(prev[0], g)}: {pct(ch)}",
                        "text": f"{label.capitalize()} {'rose' if ch > 0 else 'fell'} {abs(ch) * 100:.1f}% in "
                                f"{_period(last[0], g)} ({fmt_num(last[1], style)}) compared with "
                                f"{_period(prev[0], g)} ({fmt_num(prev[1], style)}).",
                        "evidence": {"current": last[1], "previous": prev[1], "change": ch},
                    })
            # anomalies: z-score of period values against the rest of the series
            if n >= 6:
                sd = statistics.pstdev(vals)
                if sd > 0:
                    worst = max(series, key=lambda pv: abs(pv[1] - my))
                    z = (worst[1] - my) / sd
                    if abs(z) >= 2.5:
                        out.append({
                            "kind": "anomaly", "severity": "warning", "metric": m_name,
                            "title": f"Unusual {'spike' if z > 0 else 'drop'} in {_period(worst[0], g)}",
                            "text": f"{label.capitalize()} in {_period(worst[0], g)} was {fmt_num(worst[1], style)}, "
                                    f"{abs(z):.1f} standard deviations {'above' if z > 0 else 'below'} the average of "
                                    f"{fmt_num(my, style)} per {g}.",
                            "evidence": {"value": worst[1], "mean": my, "stddev": sd, "z": z},
                        })
                changes = [(series[i][0], (series[i][1] - series[i - 1][1]) / abs(series[i - 1][1]))
                           for i in range(1, n) if series[i - 1][1]]
                if changes:
                    big = max(changes, key=lambda c: abs(c[1]))
                    if abs(big[1]) >= 0.3 and _period(big[0], g) != _period(last[0], g):
                        out.append({
                            "kind": "spike", "severity": "warning", "metric": m_name,
                            "title": f"Largest {g}-over-{g} swing: {pct(big[1])}",
                            "text": f"The biggest change in {label} happened in {_period(big[0], g)} ({pct(big[1])} vs the prior {g}).",
                            "evidence": {"change": big[1]},
                        })

    # ---------------- relationships between metrics
    if len(measures) >= 2:
        best = None
        for i in range(min(len(measures), 4)):
            for j in range(i + 1, min(len(measures), 4)):
                a, b = quote_ident(measures[i]["name"]), quote_ident(measures[j]["name"])
                r = execute(f"SELECT corr({a}, {b}), count(*) FROM {src} WHERE {where} AND {a} IS NOT NULL AND {b} IS NOT NULL",
                            params, org_id=ctx.org_id).rows[0]
                if r[0] is not None and r[1] >= 10 and not math.isnan(r[0]) and (best is None or abs(r[0]) > abs(best[0])):
                    best = (r[0], measures[i]["name"], measures[j]["name"], r[1])
        if best and abs(best[0]) >= 0.7 and abs(best[0]) < 0.9999:
            out.append({
                "kind": "correlation", "severity": "neutral",
                "title": f"{best[1]} and {best[2]} move together" if best[0] > 0 else f"{best[1]} and {best[2]} move inversely",
                "text": f"Across {best[3]:,} rows, {best[1]} and {best[2]} have a correlation of {best[0]:.2f}.",
                "evidence": {"r": best[0], "n": best[3]},
            })

    # ---------------- data quality
    for c in (profile or {}).get("columns", [])[:200]:
        if c.get("null_ratio", 0) >= 0.2 and c["name"] in {s["name"] for s in schema}:
            out.append({
                "kind": "data_quality", "severity": "warning", "metric": c["name"],
                "title": f"{c['name']} is incomplete",
                "text": f"{c['null_ratio'] * 100:.0f}% of rows have no value for {c['name']}; results using it may be understated.",
                "evidence": {"null_ratio": c["null_ratio"]},
            })
            break

    for i, ins in enumerate(out):
        ins["id"] = f"i{i}"
        ins["evidence"] = {k: jsonable(v) for k, v in ins.get("evidence", {}).items()}
    order = {"anomaly": 0, "period_change": 1, "trend": 2, "top_performer": 3, "bottom_performer": 4,
             "concentration": 5, "spike": 6, "correlation": 7, "data_quality": 8}
    out.sort(key=lambda x: order.get(x["kind"], 9))
    return out[:limit]


def _period(p: Any, g: str) -> str:
    try:
        if g == "year":
            return str(p.year)
        if g == "quarter":
            return f"Q{(p.month - 1) // 3 + 1} {p.year}"
        if g == "month":
            return p.strftime("%b %Y")
        if g == "week":
            return "week of " + p.strftime("%d %b %Y")
        return p.strftime("%d %b %Y")
    except AttributeError:
        return str(p)

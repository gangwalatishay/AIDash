"""Explainable statistical forecasting with backtests and prediction intervals.

Candidate methods (all simple, all explainable): naive (repeat the last value), seasonal naive (same period last
season), moving average, Holt's linear trend (double exponential smoothing) and additive Holt-Winters (trend +
season, only with two or more full seasons). Each candidate is scored by a **rolling-origin backtest**: it is refit on
the history up to several past cut-off points and asked to predict the periods that actually followed. The method
with the lowest error is used. Its accuracy is reported (MAPE and MASE against the naive method), and the prediction
interval comes from the backtest errors at each horizon, so the band reflects how wrong the method has been on this
data.

Reliability gates: a forecast is refused with too little history; it is labelled *low reliability* when backtest
error is high or the method does not beat the naive one. Forecasts are never presented as certain.
"""

from __future__ import annotations

import datetime as dt
import math
from collections.abc import Callable
from typing import Any

from app.engine.analytics import query as q
from app.engine.intel.common import (
    Analysis,
    latest_partial,
    parse_date,
    period_label,
    period_start,
    pick_period,
    shift,
)
from app.engine.semantic.roles import RoleMapping

SEASON = {"month": 12, "quarter": 4, "week": 52, "day": 7}
MIN_POINTS = 8
MAX_HORIZON = {"day": 30, "week": 26, "month": 12, "quarter": 8}
INTERVAL = 0.8  # central 80% band

Series = list[float]
Method = Callable[[Series, int], Series]


# ---------------------------------------------------------------- methods


def naive(y: Series, h: int) -> Series:
    return [y[-1]] * h


def seasonal_naive(m: int) -> Method:
    def f(y: Series, h: int) -> Series:
        return [y[len(y) - m + (i % m)] for i in range(h)]
    return f


def moving_average(k: int) -> Method:
    def f(y: Series, h: int) -> Series:
        w = y[-k:]
        return [sum(w) / len(w)] * h
    return f


def _holt_fit(y: Series, a: float, b: float) -> tuple[float, float, float]:
    level, trend = y[0], (y[1] - y[0]) if len(y) > 1 else 0.0
    sse = 0.0
    for t in range(1, len(y)):
        pred = level + trend
        sse += (y[t] - pred) ** 2
        new_level = a * y[t] + (1 - a) * (level + trend)
        trend = b * (new_level - level) + (1 - b) * trend
        level = new_level
    return level, trend, sse


def holt(y: Series, h: int) -> Series:
    best = None
    for a in (0.1, 0.2, 0.3, 0.5, 0.7, 0.9):
        for b in (0.01, 0.05, 0.1, 0.2, 0.3):
            lv, tr, sse = _holt_fit(y, a, b)
            if best is None or sse < best[2]:
                best = (lv, tr, sse)
    lv, tr, _ = best  # type: ignore[misc]
    return [lv + (i + 1) * tr for i in range(h)]


def holt_winters(m: int) -> Method:
    def fit(y: Series, a: float, b: float, g: float) -> tuple[float, float, list[float], float]:
        n0 = m
        level = sum(y[:n0]) / n0
        trend = (sum(y[n0:2 * n0]) - sum(y[:n0])) / (n0 * n0)
        season = [y[i] - level for i in range(n0)]
        sse = 0.0
        for t in range(n0, len(y)):
            s = season[t % m]
            pred = level + trend + s
            sse += (y[t] - pred) ** 2
            new_level = a * (y[t] - s) + (1 - a) * (level + trend)
            trend = b * (new_level - level) + (1 - b) * trend
            season[t % m] = g * (y[t] - new_level) + (1 - g) * s
            level = new_level
        return level, trend, season, sse

    def f(y: Series, h: int) -> Series:
        best = None
        for a in (0.1, 0.3, 0.5, 0.8):
            for b in (0.01, 0.05, 0.2):
                for g in (0.05, 0.2, 0.5):
                    r = fit(y, a, b, g)
                    if best is None or r[3] < best[3]:
                        best = r
        lv, tr, season, _ = best  # type: ignore[misc]
        n = len(y)
        return [lv + (i + 1) * tr + season[(n + i) % m] for i in range(h)]
    return f


def candidates(n: int, g: str) -> dict[str, tuple[Method, str]]:
    m = SEASON.get(g, 0)
    out: dict[str, tuple[Method, str]] = {
        "naive": (naive, "Repeats the latest value."),
        "moving_average": (moving_average(min(3 if g in ("month", "quarter") else 4, n)), "Average of the most recent periods."),
        "holt": (holt, "Holt's linear trend: smoothed level plus a smoothed trend."),
    }
    if m and n >= 2 * m:
        out["seasonal_naive"] = (seasonal_naive(m), f"Repeats the same {g} of the previous season ({m} {g}s ago).")
    if m and n >= 2 * m + 4:
        out["holt_winters"] = (holt_winters(m), f"Holt-Winters: level, trend and a repeating {m}-{g} seasonal pattern.")
    return out


# ---------------------------------------------------------------- backtest


def _quantile(xs: list[float], p: float) -> float:
    s = sorted(xs)
    if not s:
        return 0.0
    k = (len(s) - 1) * p
    lo, hi = math.floor(k), math.ceil(k)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def backtest(y: Series, method: Method, h: int, origins: int) -> dict[str, Any]:
    """Rolling-origin evaluation: errors[k] holds the errors of k+1-step-ahead predictions."""
    errors: list[list[float]] = [[] for _ in range(h)]
    abs_pct: list[float] = []
    abs_err: list[float] = []
    n = len(y)
    start = max(MIN_POINTS - 2, n - origins - h + 1)
    for cut in range(start, n):
        train = y[:cut]
        if len(train) < 4:
            continue
        steps = min(h, n - cut)
        pred = method(train, steps)
        for k in range(steps):
            e = y[cut + k] - pred[k]
            errors[k].append(e)
            abs_err.append(abs(e))
            if y[cut + k] != 0:
                abs_pct.append(abs(e) / abs(y[cut + k]))
    return {"errors": errors, "mae": sum(abs_err) / len(abs_err) if abs_err else math.inf,
            "mape": sum(abs_pct) / len(abs_pct) if abs_pct else None, "n": len(abs_err)}


def forecast_series(periods: list[dt.date], values: Series, g: str, horizon: int) -> dict[str, Any]:
    n = len(values)
    if n < MIN_POINTS:
        return {"status": "insufficient", "message": f"At least {MIN_POINTS} complete {g}s of history are needed; "
                                                     f"this data has {n}."}
    horizon = max(1, min(horizon, MAX_HORIZON.get(g, 12)))
    origins = min(max(4, n // 3), 24)
    cands = candidates(n, g)
    scores = {k: backtest(values, fn, horizon, origins) for k, (fn, _) in cands.items()}
    best = min(scores, key=lambda k: scores[k]["mae"])
    naive_mae = scores["naive"]["mae"]
    mase = scores[best]["mae"] / naive_mae if naive_mae not in (0, math.inf) else None
    fn, desc = cands[best]
    pred = fn(values, horizon)
    errs = scores[best]["errors"]
    lo_q, hi_q = (1 - INTERVAL) / 2, 1 - (1 - INTERVAL) / 2
    points = []
    last = periods[-1]
    nonneg = min(values) >= 0
    for k in range(horizon):
        ek = errs[k] if len(errs[k]) >= 3 else [e for es in errs for e in es]
        scale = 1.0 if len(errs[k]) >= 3 else math.sqrt(k + 1)  # widen when this horizon has few backtest errors
        lo, hi = pred[k] + _quantile(ek, lo_q) * scale, pred[k] + _quantile(ek, hi_q) * scale
        if nonneg:
            lo, hi, p = max(0.0, lo), max(0.0, hi), max(0.0, pred[k])
        else:
            p = pred[k]
        start = shift(last, g, k + 1)
        points.append({"period": start.isoformat(), "label": period_label(start, g), "value": p, "low": min(lo, p), "high": max(hi, p)})
    mape = scores[best]["mape"]
    if mase is not None and mase >= 0.95:
        reliability = "low"
        reason = "the best method is not clearly better than simply repeating the last value"
    elif mape is None or mape > 0.25:
        reliability = "low"
        reason = "past predictions on this data missed by more than 25% on average" if mape is not None else "accuracy could not be measured"
    elif mape > 0.10:
        reliability = "moderate"
        reason = f"past predictions missed by about {mape * 100:.0f}% on average"
    else:
        reliability = "good"
        reason = f"past predictions missed by about {mape * 100:.0f}% on average"
    return {
        "status": "ready", "granularity": g, "horizon": horizon, "method": best, "method_description": desc,
        "interval": INTERVAL, "points": points, "reliability": reliability, "reliability_reason": reason,
        "accuracy": {"mape": mape, "mae": scores[best]["mae"], "mase": mase, "backtest_predictions": scores[best]["n"],
                     "origins": origins},
        "compared": [{"method": k, "description": cands[k][1], "mae": v["mae"], "mape": v["mape"]}
                     for k, v in sorted(scores.items(), key=lambda kv: kv[1]["mae"])],
    }


# ---------------------------------------------------------------- anomalies


def anomalies(periods: list[dt.date], values: Series, g: str) -> list[dict[str, Any]]:
    """Periods far from their neighbours: residual from a centred 5-period median, > 3.5 robust z-scores."""
    n = len(values)
    if n < 7:
        return []
    res = []
    for i in range(n):
        w = sorted(values[max(0, i - 2): i + 3])
        res.append(values[i] - w[len(w) // 2])
    med = sorted(res)[n // 2]
    mad = sorted(abs(r - med) for r in res)[n // 2]
    if mad == 0:
        return []
    out = []
    for i, r in enumerate(res):
        z = 0.6745 * (r - med) / mad
        if abs(z) > 3.5:
            out.append({"period": periods[i].isoformat(), "label": period_label(periods[i], g), "value": values[i],
                        "expected": values[i] - r, "direction": "high" if r > 0 else "low", "score": round(z, 1)})
    return out


# ---------------------------------------------------------------- dataset entry point

METRIC_ROLES = {"revenue": ("revenue", "sum", "Revenue"), "quantity": ("quantity", "sum", "Units sold"),
                "expense": ("expense", "sum", "Expenses"), "orders": ("order_id", "count_distinct", "Orders")}


def analyze_forecast(ctx: q.DatasetContext, roles: RoleMapping, metric: str = "revenue", horizon: int = 6,
                     granularity: str | None = None, filters: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    a = Analysis(ctx, roles)
    date_col = a.col("date")
    role, agg, label = METRIC_ROLES.get(metric, METRIC_ROLES["revenue"])
    col = a.col(role)
    available = [k for k, (r, _, _) in METRIC_ROLES.items() if a.col(r)]
    if not date_col or not col:
        return {"module": "forecast", "status": "insufficient", "available_metrics": available,
                "message": "Forecasting needs a transaction date and the metric's column (map them under Column roles)."}
    (dmin, dmax), _ = a.scalar("Date range", [{"field": date_col, "agg": "min"}, {"field": date_col, "agg": "max"}], filters)
    first, last = parse_date(dmin), parse_date(dmax)
    if not first or not last:
        return {"module": "forecast", "status": "insufficient", "available_metrics": available, "message": "No dated rows."}
    g = granularity if granularity in SEASON else pick_period((last - first).days)
    if g == "quarter" and (last - first).days < 3 * 365:
        g = "month"
    partial = latest_partial(a, date_col, g, last)
    ev = a.run(f"{label} by {g}", {"dimensions": [{"field": date_col, "granularity": g}],
                                    "measures": [{"field": col, "agg": agg}], "filters": filters or [], "limit": 2000})
    raw = {parse_date(r[0]): float(r[1] or 0) for r in ev.rows if parse_date(r[0])}
    # regular grid: periods without rows count as zero
    periods, values = [], []
    p = period_start(first, g)
    end = period_start(last, g)
    if partial:
        end = shift(end, g, -1)
    while p <= end:
        periods.append(p)
        values.append(raw.get(p, 0.0))
        p = shift(p, g, 1)
    gaps = sum(1 for d in periods if d not in raw)
    if gaps:
        a.assumptions.append(f"{gaps} {g}{'s' if gaps != 1 else ''} with no rows {'were' if gaps != 1 else 'was'} counted as zero.")
    if partial:
        a.assumptions.append(f"The latest {g} is incomplete and is left out of the history.")
    fc = forecast_series(periods, values, g, horizon)
    out = {"module": "forecast", "metric": {"key": metric, "label": label, "column": col}, "available_metrics": available,
           "history": [{"period": d.isoformat(), "label": period_label(d, g), "value": v} for d, v in zip(periods, values, strict=True)],
           "anomalies": anomalies(periods, values, g), **fc}
    if fc["status"] == "ready":
        a.assumptions.append("The forecast extends the past pattern. It cannot anticipate events that are not in the "
                             "data (new products, price changes, promotions, market shocks).")
        a.assumptions.append(f"The shaded band is an approximate {int(INTERVAL * 100)}% range, based on how far past "
                             "predictions on this data were off.")
    out["evidence"] = [e.to_json(max_rows=400) for e in a.evidence]
    out["assumptions"] = a.assumptions
    out["limitations"] = a.limitations
    return out

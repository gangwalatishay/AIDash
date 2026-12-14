"""Shared core for the business-intelligence modules (sales, inventory, finance…).

Every number an intelligence module reports comes from a *validated query spec* executed by the analytical query
engine (no hand-written SQL, no LLM). Each executed spec is recorded as an **evidence** item; every finding points
at the evidence it rests on, so the UI can show "how was this calculated" and open the same query as a chart.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass, field
from typing import Any

from app.engine.analytics import query as q
from app.engine.semantic.roles import RoleMapping

GRAN_DAYS = {"day": 1, "week": 7, "month": 30, "quarter": 91, "year": 365}


@dataclass
class Evidence:
    id: str
    title: str
    spec: dict[str, Any]
    fields: list[dict[str, Any]]
    rows: list[list[Any]]
    truncated: bool = False
    source: str = "dataset"  # which dataset the spec ran on ("dataset" or a linked one, e.g. "demand")

    def to_json(self, max_rows: int = 50) -> dict[str, Any]:
        return {"id": self.id, "title": self.title, "spec": self.spec, "fields": self.fields, "source": self.source,
                "rows": self.rows[:max_rows], "row_count": len(self.rows), "truncated": self.truncated}


@dataclass
class Finding:
    id: str
    kind: str  # growth | decline | concentration | top | target | data_quality …
    tone: str  # positive | negative | neutral | warning
    title: str
    detail: str
    evidence: list[str]
    metric: str | None = None
    value: float | None = None
    entity: dict[str, Any] | None = None  # {"role": "product", "column": ..., "value": ...}

    def to_json(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items() if v is not None}


@dataclass
class Analysis:
    """Runs specs, keeps evidence, collects findings, assumptions and limitations."""

    ctx: q.DatasetContext
    roles: RoleMapping
    evidence: list[Evidence] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)
    limitations: list[str] = field(default_factory=list)

    def run(self, title: str, spec: dict[str, Any], ctx: q.DatasetContext | None = None, source: str = "dataset") -> Evidence:
        res = q.run_aggregate(ctx or self.ctx, spec)
        ev = Evidence(f"e{len(self.evidence) + 1}", title, spec, res["fields"], res["rows"], res.get("truncated", False),
                      source)
        self.evidence.append(ev)
        return ev

    def scalar(self, title: str, measures: list[dict[str, Any]], filters: list[dict[str, Any]] | None = None
               ) -> tuple[list[Any], Evidence]:
        ev = self.run(title, {"measures": measures, "filters": filters or []})
        return (ev.rows[0] if ev.rows else [None] * len(measures)), ev

    def find(self, kind: str, tone: str, title: str, detail: str, evidence: list[Evidence], **kw: Any) -> Finding:
        f = Finding(f"f{len(self.findings) + 1}", kind, tone, title, detail, [e.id for e in evidence], **kw)
        self.findings.append(f)
        return f

    def col(self, role: str) -> str | None:
        return self.roles.col(role)


# ---------------------------------------------------------------- periods


def parse_date(v: Any) -> dt.date | None:
    if v is None:
        return None
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    try:
        return dt.date.fromisoformat(str(v)[:10])
    except ValueError:
        return None


def pick_period(span_days: int) -> str:
    if span_days >= 2 * 365:
        return "quarter" if span_days >= 6 * 365 else "month"
    if span_days >= 90:
        return "month"
    if span_days >= 21:
        return "week"
    return "day"


def period_start(d: dt.date, g: str) -> dt.date:
    if g == "day":
        return d
    if g == "week":
        return d - dt.timedelta(days=d.weekday())
    if g == "month":
        return d.replace(day=1)
    if g == "quarter":
        return d.replace(month=(d.month - 1) // 3 * 3 + 1, day=1)
    return d.replace(month=1, day=1)


def shift(d: dt.date, g: str, n: int) -> dt.date:
    """Start of the period ``n`` periods after the one starting at ``d`` (n may be negative)."""
    if g == "day":
        return d + dt.timedelta(days=n)
    if g == "week":
        return d + dt.timedelta(weeks=n)
    months = {"month": 1, "quarter": 3, "year": 12}[g] * n
    m = d.month - 1 + months
    return dt.date(d.year + m // 12, m % 12 + 1, 1)


@dataclass
class Window:
    label: str
    start: dt.date
    end: dt.date  # inclusive

    def filter(self, date_col: str) -> dict[str, Any]:
        return {"field": date_col, "op": "date_range", "value": {"from": self.start.isoformat(), "to": self.end.isoformat()}}

    def to_json(self) -> dict[str, Any]:
        return {"label": self.label, "start": self.start.isoformat(), "end": self.end.isoformat()}


def period_label(start: dt.date, g: str) -> str:
    if g == "day":
        return start.strftime("%-d %b %Y")
    if g == "week":
        return f"week of {start.strftime('%-d %b %Y')}"
    if g == "month":
        return start.strftime("%b %Y")
    if g == "quarter":
        return f"Q{(start.month - 1) // 3 + 1} {start.year}"
    return str(start.year)


def comparison_windows(first: dt.date, last: dt.date, g: str, partial: bool | None = None) -> tuple[Window, Window, bool]:
    """The latest *complete* period and the one before it. Returns (current, previous, latest_is_partial).
    By default a period is complete when the data reaches its last day; pass ``partial`` (see ``latest_partial``)
    to use the data's own rhythm instead."""
    cur_start = period_start(last, g)
    nxt = shift(cur_start, g, 1)
    if partial is None:
        partial = last < nxt - dt.timedelta(days=1)
    if partial:
        nxt, cur_start = cur_start, shift(cur_start, g, -1)
    prev_start = shift(cur_start, g, -1)
    cur = Window(period_label(cur_start, g), cur_start, nxt - dt.timedelta(days=1))
    prev = Window(period_label(prev_start, g), max(prev_start, first), cur_start - dt.timedelta(days=1))
    return cur, prev, partial


def pct_change(cur: Any, prev: Any) -> float | None:
    if not isinstance(cur, (int, float)) or not isinstance(prev, (int, float)) or prev == 0:
        return None
    return (cur - prev) / abs(prev)


def fmt_pct(x: float | None, signed: bool = True) -> str:
    if x is None:
        return "n/a"
    s = f"{x * 100:+.1f}%" if signed else f"{x * 100:.1f}%"
    return s.replace("+0.0%", "0.0%").replace("-0.0%", "0.0%")


def fmt_money(x: Any) -> str:
    if not isinstance(x, (int, float)):
        return "n/a"
    a = abs(x)
    for div, suf in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if a >= div and (suf != "K" or a >= 1e4):  # 1,000–9,999 read better in full
            return f"{x / div:,.1f}{suf}"
    return f"{x:,.0f}" if a >= 100 else f"{x:,.2f}"


def latest_partial(a: Analysis, date_col: str, g: str, last: dt.date) -> bool:
    """Is the latest period incomplete? Compares how far into the period the data reaches with how far it reached in
    earlier periods: monthly summaries dated the 1st (or 15th) are complete; daily sales that stop on the 21st are not."""
    nxt = shift(period_start(last, g), g, 1)
    if last >= nxt - dt.timedelta(days=1):
        return False
    ev = a.run(f"Last date with data in each {g}", {"dimensions": [{"field": date_col, "granularity": g}],
                                                    "measures": [{"field": date_col, "agg": "max"}], "limit": 400})
    offsets = []
    for p, mx in ev.rows[:-1][-12:]:
        ps, md = parse_date(p), parse_date(mx)
        if ps and md:
            offsets.append((md - ps).days)
    if len(offsets) < 2:
        return True
    typical = sorted(offsets)[len(offsets) // 2]
    return (last - period_start(last, g)).days < typical

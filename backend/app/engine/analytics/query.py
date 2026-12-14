"""Analytical query builder: validated JSON query specs -> parameterized DuckDB SQL over the
tenant's encrypted Parquet snapshot. Identifiers are always quoted, values always bound."""

from __future__ import annotations

import datetime as dt
import decimal
import math
from dataclasses import dataclass
from typing import Any

from app.config import get_settings
from app.engine.analytics.duck import Result, execute, quote_ident, quote_literal
from app.engine.formula.engine import FieldInfo, FormulaError, build_field_env, compile_formula, field_kind

AGGS = {"sum", "avg", "count", "count_distinct", "min", "max", "median"}
GRANULARITIES = ["year", "quarter", "month", "week", "day", "hour"]
FILTER_OPS = {"in", "not_in", "eq", "neq", "gt", "gte", "lt", "lte", "between", "contains", "not_contains",
              "starts_with", "is_null", "not_null", "date_range", "period", "relative"}


class SpecError(ValueError):
    """Invalid query specification (user-facing)."""


@dataclass
class DatasetContext:
    source_sql: str  # read_parquet(...) expression
    schema: list[dict[str, Any]]
    calc_fields: list[dict[str, Any]]  # {name, expression, kind}
    org_id: str

    def __post_init__(self) -> None:
        self.by_name = {c["name"]: c for c in self.schema}
        self.env = build_field_env(self.schema, self.calc_fields)
        self.agg_calcs = {c["name"]: c for c in self.calc_fields if c.get("kind") == "aggregate"}

    def field_type(self, name: str) -> str:
        if name in self.by_name:
            return field_kind(self.by_name[name]["type"])
        if name in self.env:
            return self.env[name].type
        raise SpecError(f"Unknown field '{name}'.")

    def field_sql(self, name: str) -> str:
        if name in self.by_name:
            return quote_ident(name)
        info = self.env.get(name)
        if info is not None and info.sql:
            return f"({info.sql})"
        if name in self.agg_calcs:
            raise SpecError(f"'{name}' is an aggregate calculation and can only be used as a metric.")
        raise SpecError(f"Unknown field '{name}'.")

    def is_time(self, name: str) -> bool:
        return self.field_type(name) == "date"


# ---------------------------------------------------------------- serialization


def jsonable(v: Any) -> Any:
    if v is None:
        return None
    if isinstance(v, float):
        return None if (math.isnan(v) or math.isinf(v)) else v
    if isinstance(v, decimal.Decimal):
        return float(v)
    if isinstance(v, dt.datetime):
        return v.isoformat(sep="T") if (v.hour or v.minute or v.second) else v.date().isoformat()
    if isinstance(v, (dt.date, dt.time)):
        return v.isoformat()
    if isinstance(v, (bytes, bytearray)):
        return None
    return v


def result_json(res: Result, **extra: Any) -> dict[str, Any]:
    return {
        "columns": res.columns,
        "rows": [[jsonable(x) for x in r] for r in res.rows],
        "elapsed_ms": round(res.elapsed_ms, 2),
        **extra,
    }


# ---------------------------------------------------------------- filters


def _lit_for(ctx: DatasetContext, field: str, value: Any) -> tuple[str, list[Any]]:
    t = ctx.field_type(field)
    if t == "number":
        try:
            return "?", [float(value)]
        except (TypeError, ValueError) as e:
            raise SpecError(f"Filter value for '{field}' must be a number.") from e
    if t == "date":
        return "TRY_CAST(? AS TIMESTAMP)", [str(value)]
    if t == "boolean":
        return "?", [str(value).lower() in ("true", "1", "yes")]
    return "?", [str(value)]


def build_where(ctx: DatasetContext, filters: list[dict[str, Any]] | None) -> tuple[str, list[Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    for f in filters or []:
        if not isinstance(f, dict):
            raise SpecError("Invalid filter.")
        field = str(f.get("field") or "")
        op = f.get("op", "in")
        if op not in FILTER_OPS:
            raise SpecError(f"Unsupported filter operator '{op}'.")
        col = ctx.field_sql(field)
        t = ctx.field_type(field)
        tcol = f"CAST({col} AS TIMESTAMP)" if t == "date" else col
        if op in ("in", "not_in"):
            vals = f.get("values") if f.get("values") is not None else f.get("value")
            if not isinstance(vals, list):
                vals = [vals]
            if not vals:
                continue
            if len(vals) > 1000:
                raise SpecError("Too many filter values (max 1000).")
            has_null = any(v is None for v in vals)
            vals = [v for v in vals if v is not None]
            parts = []
            if vals:
                ph = []
                for v in vals:
                    s, p = _lit_for(ctx, field, v)
                    ph.append(s)
                    params += p
                lhs = tcol if t == "date" else col
                parts.append(f"{lhs} IN ({', '.join(ph)})")
            if has_null:
                parts.append(f"{col} IS NULL")
            cond = "(" + " OR ".join(parts) + ")"
            clauses.append(cond if op == "in" else f"NOT COALESCE({cond}, FALSE)")
        elif op in ("eq", "neq", "gt", "gte", "lt", "lte"):
            s, p = _lit_for(ctx, field, f.get("value"))
            sym = {"eq": "=", "neq": "<>", "gt": ">", "gte": ">=", "lt": "<", "lte": "<="}[op]
            clauses.append(f"{tcol if t == 'date' else col} {sym} {s}")
            params += p
        elif op == "between":
            v = f.get("value") or [None, None]
            if not isinstance(v, list) or len(v) != 2:
                raise SpecError("'between' expects [min, max].")
            lo, hi = v
            lhs = tcol if t == "date" else col
            if lo is not None and lo != "":
                s, p = _lit_for(ctx, field, lo)
                clauses.append(f"{lhs} >= {s}")
                params += p
            if hi is not None and hi != "":
                s, p = _lit_for(ctx, field, hi)
                clauses.append(f"{lhs} <= {s}")
                params += p
        elif op == "date_range":
            v = f.get("value") or {}
            if t != "date":
                raise SpecError(f"Date range filter requires a date field ('{field}' is {t}).")
            if v.get("from"):
                clauses.append(f"{tcol} >= TRY_CAST(? AS TIMESTAMP)")
                params.append(str(v["from"]))
            if v.get("to"):
                # inclusive end date: < to + 1 day when only a date is given
                clauses.append(f"{tcol} < TRY_CAST(? AS TIMESTAMP) + (CASE WHEN length(?) <= 10 THEN INTERVAL 1 DAY ELSE INTERVAL 0 DAY END)")
                params += [str(v["to"]), str(v["to"])]
        elif op == "period":
            g = f.get("granularity")
            if g not in GRANULARITIES:
                raise SpecError("Invalid period granularity.")
            clauses.append(f"date_trunc('{g}', {tcol}) = date_trunc('{g}', TRY_CAST(? AS TIMESTAMP))")
            params.append(str(f.get("value")))
        elif op == "relative":
            v = f.get("value") or {}
            unit = v.get("unit", "day")
            n = int(v.get("last", 30))
            if unit not in ("day", "week", "month", "quarter", "year") or not (0 < n <= 10000):
                raise SpecError("Invalid relative date filter.")
            anchor = "current_date" if v.get("anchor", "today") == "today" else \
                f"(SELECT max(CAST({col} AS TIMESTAMP)) FROM {ctx.source_sql})"
            clauses.append(f"{tcol} > CAST({anchor} AS TIMESTAMP) - INTERVAL {n} {unit.upper()}")
        elif op in ("contains", "not_contains", "starts_with"):
            val = str(f.get("value", ""))
            if op == "starts_with":
                clauses.append(f"starts_with(lower(CAST({col} AS VARCHAR)), lower(?))")
            else:
                c = f"strpos(lower(CAST({col} AS VARCHAR)), lower(?)) > 0"
                clauses.append(c if op == "contains" else f"NOT COALESCE({c}, FALSE)")
            params.append(val)
        elif op == "is_null":
            clauses.append(f"{col} IS NULL")
        elif op == "not_null":
            clauses.append(f"{col} IS NOT NULL")
    return (" AND ".join(f"({c})" for c in clauses) if clauses else "TRUE"), params


# ---------------------------------------------------------------- measures & dimensions


def measure_sql(ctx: DatasetContext, m: dict[str, Any], agg_filter: str | None = None) -> str:
    calc = m.get("calc") or (m.get("field") if m.get("field") in ctx.agg_calcs else None)
    if calc:
        cf = ctx.agg_calcs.get(calc)
        if cf is None:
            if calc in ctx.env and ctx.env[calc].sql:
                m = {**m, "field": calc, "calc": None}
            else:
                raise SpecError(f"Unknown calculated metric '{calc}'.")
        else:
            try:
                return f"({compile_formula(cf['expression'], ctx.env, agg_filter=agg_filter).sql})"
            except FormulaError as e:
                raise SpecError(f"Calculated field '{calc}' is invalid: {e.message}") from e
    agg = (m.get("agg") or "sum").lower()
    if agg not in AGGS:
        raise SpecError(f"Unsupported aggregation '{agg}'.")
    field = m.get("field")
    filt = f" FILTER (WHERE {agg_filter})" if agg_filter else ""
    if not field or field == "*":
        if agg != "count":
            raise SpecError(f"{agg.upper()} requires a field.")
        return f"count(*){filt}"
    col = ctx.field_sql(field)
    t = ctx.field_type(field)
    if agg in ("sum", "avg", "median") and t != "number":
        if t == "boolean" and agg in ("sum", "avg"):
            col = f"CAST({col} AS INTEGER)"
        else:
            raise SpecError(f"{agg.upper()} requires a numeric field; '{field}' is {t}.")
    fn = {"sum": f"sum({col})", "avg": f"avg({col})", "count": f"count({col})",
          "count_distinct": f"count(DISTINCT {col})", "min": f"min({col})", "max": f"max({col})",
          "median": f"median({col})"}[agg]
    return fn + filt


def dim_sql(ctx: DatasetContext, d: dict[str, Any]) -> str:
    field = str(d.get("field") or "")
    col = ctx.field_sql(field)
    g = d.get("granularity")
    if g:
        if g not in GRANULARITIES:
            raise SpecError(f"Invalid granularity '{g}'.")
        if not ctx.is_time(field):
            raise SpecError(f"Granularity applies only to date fields; '{field}' is not a date.")
        expr = f"date_trunc('{g}', CAST({col} AS TIMESTAMP))"
        return expr if g == "hour" else f"CAST({expr} AS DATE)"
    return col


# ---------------------------------------------------------------- aggregate query


def build_aggregate(ctx: DatasetContext, spec: dict[str, Any]) -> tuple[str, list[Any], dict[str, Any]]:
    dims = spec.get("dimensions") or []
    measures = spec.get("measures") or []
    breakdown = spec.get("breakdown")
    if not measures:
        measures = [{"agg": "count"}]
    if len(dims) > 4 or len(measures) > 10:
        raise SpecError("Too many dimensions or metrics.")
    max_rows = get_settings().query_max_rows
    limit = int(spec.get("limit") or 1000)
    limit = max(1, min(limit, max_rows))
    offset = max(0, int(spec.get("offset") or 0))
    where, params = build_where(ctx, spec.get("filters"))

    sel: list[str] = []
    group: list[str] = []
    meta_cols: list[dict[str, Any]] = []
    for i, d in enumerate(dims):
        e = dim_sql(ctx, d)
        sel.append(f"{e} AS {quote_ident(f'd{i}')}")
        group.append(e)
        meta_cols.append({"key": f"d{i}", "field": d.get("field"), "granularity": d.get("granularity"), "kind": "dimension"})
    top_cte = ""
    if breakdown and breakdown.get("field"):
        be = dim_sql(ctx, breakdown)
        n = max(1, min(int(breakdown.get("limit") or 8), 25))
        first = measure_sql(ctx, measures[0])
        top_cte = (f", __top AS (SELECT {be} AS v FROM __base WHERE {where} GROUP BY 1 "
                   f"ORDER BY {first} DESC NULLS LAST LIMIT {n})")
        params = params + params  # where used twice (top + main)
        bexpr = f"(CASE WHEN {be} IN (SELECT v FROM __top) THEN CAST({be} AS VARCHAR) WHEN {be} IS NULL THEN NULL ELSE 'Other' END)"
        sel.append(f"{bexpr} AS {quote_ident('b0')}")
        group.append(bexpr)
        meta_cols.append({"key": "b0", "field": breakdown["field"], "kind": "breakdown"})
    for i, m in enumerate(measures):
        sel.append(f"{measure_sql(ctx, m)} AS {quote_ident(f'm{i}')}")
        meta_cols.append({"key": f"m{i}", "field": m.get("field") or m.get("calc"), "agg": m.get("agg"),
                          "calc": m.get("calc"), "kind": "measure"})
    target = _target_measure(spec)
    if target is not None:
        if top_cte:
            raise SpecError("A target line can't be combined with a breakdown; remove one of them.")
        sel.append(f"{measure_sql(ctx, target)} AS {quote_ident('t0')}")
        meta_cols.append({"key": "t0", "field": target.get("field") or target.get("calc"), "agg": target.get("agg"),
                          "calc": target.get("calc"), "kind": "target", "label": target.get("label") or "Target"})
    order = _order(spec, dims, measures, bool(top_cte))
    group_sql = f" GROUP BY {', '.join(str(i + 1) for i in range(len(group)))}" if group else ""
    sql = (f"WITH __base AS (SELECT * FROM {ctx.source_sql}){top_cte} "
           f"SELECT {', '.join(sel)} FROM __base WHERE {where}{group_sql}{order} LIMIT {limit + 1} OFFSET {offset}")
    return sql, params, {"columns": meta_cols, "limit": limit}


def _target_measure(spec: dict[str, Any]) -> dict[str, Any] | None:
    """Data-driven target (e.g. a quota column): ``spec.target = {field|calc, agg, label?}``, aggregated with
    the same dimensions and filters as the measures, so every category/period gets its own target."""
    t = spec.get("target")
    if not isinstance(t, dict) or not (t.get("field") or t.get("calc")):
        return None
    return {k: t[k] for k in ("field", "calc", "agg", "label") if t.get(k) is not None}


def _order(spec: dict[str, Any], dims: list, measures: list, has_breakdown: bool) -> str:
    sort = spec.get("sort")
    if isinstance(sort, dict):
        sort = [sort]
    parts = []
    valid = {f"d{i}" for i in range(len(dims))} | {f"m{i}" for i in range(len(measures))} | ({"b0"} if has_breakdown else set())
    for s in sort or []:
        by = s.get("by")
        if by not in valid:
            raise SpecError(f"Invalid sort key '{by}'.")
        direction = "DESC" if str(s.get("dir", "desc")).lower() == "desc" else "ASC"
        parts.append(f"{quote_ident(by)} {direction} NULLS LAST")
    if not parts:
        if dims and dims[0].get("granularity"):
            parts.append('"d0" ASC')
        elif dims:
            parts.append('"m0" DESC NULLS LAST')
        if has_breakdown:
            parts.append('"b0" ASC')
    return (" ORDER BY " + ", ".join(parts)) if parts else ""


def run_aggregate(ctx: DatasetContext, spec: dict[str, Any]) -> dict[str, Any]:
    sql, params, meta = build_aggregate(ctx, spec)
    res = execute(sql, params, org_id=ctx.org_id)
    truncated = len(res.rows) > meta["limit"]
    if truncated:
        res.rows = res.rows[: meta["limit"]]
    return result_json(res, fields=meta["columns"], truncated=truncated)


# ---------------------------------------------------------------- KPI with period comparison


def run_kpi(ctx: DatasetContext, spec: dict[str, Any]) -> dict[str, Any]:
    measures = spec.get("measures") or [{"agg": "count"}]
    m = measures[0]
    where, params = build_where(ctx, spec.get("filters"))
    comp = spec.get("comparison") or {}
    time_field = comp.get("time_field")
    total_sql = measure_sql(ctx, m)
    target = _target_measure(spec)
    out: dict[str, Any] = {}
    if time_field and ctx.is_time(time_field):
        g = comp.get("granularity", "month")
        if g not in GRANULARITIES:
            raise SpecError("Invalid comparison granularity.")
        tcol = f"CAST({ctx.field_sql(time_field)} AS TIMESTAMP)"
        cur_f = f"date_trunc('{g}', {tcol}) = (SELECT cur FROM __b)"
        prev_f = f"date_trunc('{g}', {tcol}) = (SELECT cur FROM __b) - INTERVAL 1 {g.upper()}"
        sql = (
            f"WITH __base AS (SELECT * FROM {ctx.source_sql}), "
            f"__f AS (SELECT * FROM __base WHERE {where}), "
            f"__b AS (SELECT date_trunc('{g}', max({tcol})) AS cur FROM __f) "
            f"SELECT {total_sql}, {measure_sql(ctx, m, cur_f)}, {measure_sql(ctx, m, prev_f)}, (SELECT cur FROM __b) FROM __f"
        )
        res = execute(sql, params, org_id=ctx.org_id)
        total, cur, prev, cur_period = (jsonable(x) for x in res.rows[0])
        spark_sql = (
            f"WITH __base AS (SELECT * FROM {ctx.source_sql}) SELECT CAST(date_trunc('{g}', {tcol}) AS DATE) p, {total_sql} "
            f"FROM __base WHERE {where} AND {tcol} IS NOT NULL GROUP BY 1 ORDER BY 1 DESC LIMIT 24"
        )
        spark = execute(spark_sql, params, org_id=ctx.org_id)
        change = None
        if isinstance(cur, (int, float)) and isinstance(prev, (int, float)) and prev not in (0, None):
            change = (cur - prev) / abs(prev)
        out = {"value": total, "current": cur, "previous": prev, "current_period": cur_period,
               "granularity": g, "change": change,
               "series": [[jsonable(p), jsonable(v)] for p, v in reversed(spark.rows)],
               "elapsed_ms": round(res.elapsed_ms + spark.elapsed_ms, 2)}
        if target is not None:
            t_sql = (f"WITH __base AS (SELECT * FROM {ctx.source_sql}), __f AS (SELECT * FROM __base WHERE {where}), "
                     f"__b AS (SELECT date_trunc('{g}', max({tcol})) AS cur FROM __f) "
                     f"SELECT {measure_sql(ctx, target)}, {measure_sql(ctx, target, cur_f)} FROM __f")
            t_total, t_cur = (jsonable(x) for x in execute(t_sql, params, org_id=ctx.org_id).rows[0])
            out["target"] = {"value": t_total, "current": t_cur, "label": target.get("label") or "Target"}
    else:
        res = execute(f"WITH __base AS (SELECT * FROM {ctx.source_sql}) SELECT {total_sql} FROM __base WHERE {where}",
                      params, org_id=ctx.org_id)
        out = {"value": jsonable(res.rows[0][0]), "elapsed_ms": round(res.elapsed_ms, 2)}
        if target is not None:
            t = execute(f"WITH __base AS (SELECT * FROM {ctx.source_sql}) SELECT {measure_sql(ctx, target)} "
                        f"FROM __base WHERE {where}", params, org_id=ctx.org_id).rows[0][0]
            out["target"] = {"value": jsonable(t), "current": None, "label": target.get("label") or "Target"}
    return out


# ---------------------------------------------------------------- raw records & field helpers


def run_records(ctx: DatasetContext, filters: list | None, sort: list | None, limit: int, offset: int,
                columns: list[str] | None = None) -> dict[str, Any]:
    limit = max(1, min(int(limit), 1000))
    offset = max(0, int(offset))
    where, params = build_where(ctx, filters)
    names = columns or [c["name"] for c in ctx.schema]
    sel = []
    for n in names:
        sel.append(f"{ctx.field_sql(n)} AS {quote_ident(n)}")
    row_calcs = [c["name"] for c in ctx.calc_fields if c.get("kind") == "row" and c["name"] in ctx.env and c["name"] not in names]
    if not columns:
        for n in row_calcs:
            sel.append(f"{ctx.field_sql(n)} AS {quote_ident(n)}")
    order = []
    for s in sort or []:
        f = s.get("field")
        order.append(f"{ctx.field_sql(f)} {'DESC' if s.get('dir') == 'desc' else 'ASC'} NULLS LAST")
    order.append("__row ASC")
    base = f"(SELECT * FROM {ctx.source_sql})"
    res = execute(
        f"SELECT {', '.join(sel)} FROM {base} WHERE {where} ORDER BY {', '.join(order)} LIMIT {limit} OFFSET {offset}",
        params, org_id=ctx.org_id)
    total = execute(f"SELECT count(*) FROM {base} WHERE {where}", params, org_id=ctx.org_id).rows[0][0]
    return result_json(res, total=total, offset=offset, limit=limit)


def field_values(ctx: DatasetContext, field: str, search: str | None, filters: list | None, limit: int = 200) -> dict[str, Any]:
    col = ctx.field_sql(field)
    where, params = build_where(ctx, filters)
    if search:
        where += " AND strpos(lower(CAST(__v AS VARCHAR)), lower(?)) > 0"
        params = params + [search]
    sql = (f"SELECT __v, count(*) FROM (SELECT *, {col} AS __v FROM {ctx.source_sql}) WHERE {where} "
           f"GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT {max(1, min(limit, 1000))}")
    res = execute(sql, params, org_id=ctx.org_id)
    return {"values": [{"value": jsonable(v), "count": c} for v, c in res.rows]}


def field_range(ctx: DatasetContext, field: str) -> dict[str, Any]:
    col = ctx.field_sql(field)
    res = execute(f"SELECT min({col}), max({col}) FROM {ctx.source_sql}", org_id=ctx.org_id)
    return {"min": jsonable(res.rows[0][0]), "max": jsonable(res.rows[0][1])}


def calc_env_info(ctx: DatasetContext) -> dict[str, FieldInfo]:
    return ctx.env


__all__ = ["DatasetContext", "SpecError", "run_aggregate", "run_kpi", "run_records", "field_values",
           "field_range", "build_where", "measure_sql", "jsonable", "quote_literal"]

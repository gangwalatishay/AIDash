"""Data profiling: per-column quality statistics, duplicates, outliers, invalid values and
inconsistent formats; an overall quality score. All computed in DuckDB."""

from __future__ import annotations

import math
import re
from typing import Any

from app.engine.analytics.duck import execute, quote_ident
from app.engine.ingest.typesql import NUMERIC_TYPES, TIME_TYPES, typed_expr


def _f(v: Any) -> Any:
    if isinstance(v, float) and (math.isnan(v) or math.isinf(v)):
        return None
    if hasattr(v, "isoformat"):
        return v.isoformat()
    return v


_PERIOD_HEADER = re.compile(
    r"^\s*((jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?([\s'-]*\d{2,4})?"
    r"|q[1-4]([\s'-]*\d{2,4})?|(19|20)\d{2}([\s/-]?(q[1-4]|\d{1,2}))?|fy\s?\d{2,4})\s*$", re.I)


def crosstab_columns(schema: list[dict[str, Any]]) -> list[str]:
    """Numeric columns whose HEADERS are periods (Jan, Feb 2024, Q1, 2023, FY24 ...). Three or more means the
    sheet is laid out as a crosstab and should be unpivoted before time-series analysis."""
    numeric = {"integer", "float", "currency", "percentage"}
    hits = [c["name"] for c in schema if c.get("type") in numeric and _PERIOD_HEADER.match(str(c["name"]))]
    return hits if len(hits) >= 3 else []


def profile_table(typed_sql: str, staging_sql: str | None, schema: list[dict[str, Any]], org_id: str,
                  extraction: dict[str, Any] | None = None) -> dict[str, Any]:
    cols = [c for c in schema]
    total = execute(f"SELECT count(*) FROM {typed_sql}", org_id=org_id).rows[0][0]
    names = ", ".join(quote_ident(c["name"]) for c in cols)
    dup = 0
    if cols and total:
        dup = execute(
            f"SELECT count(*) - (SELECT count(*) FROM (SELECT DISTINCT {names} FROM {typed_sql})) FROM {typed_sql}",
            org_id=org_id,
        ).rows[0][0]
    columns: list[dict[str, Any]] = []
    for c in cols:
        columns.append(_profile_column(typed_sql, staging_sql, c, total, org_id))
    issues = []
    for p in columns:
        if p["null_count"]:
            issues.append({"column": p["name"], "kind": "missing", "count": p["null_count"],
                           "message": f"{p['null_count']:,} missing values in {p['name']}"})
        if p.get("invalid_count"):
            issues.append({"column": p["name"], "kind": "invalid", "count": p["invalid_count"],
                           "message": f"{p['invalid_count']:,} values in {p['name']} could not be read as {p['type']}"})
        if p.get("outlier_count"):
            issues.append({"column": p["name"], "kind": "outliers", "count": p["outlier_count"],
                           "message": f"{p['outlier_count']:,} statistical outliers in {p['name']} (1.5×IQR rule)"})
        if p.get("whitespace_count"):
            issues.append({"column": p["name"], "kind": "whitespace", "count": p["whitespace_count"],
                           "message": f"{p['whitespace_count']:,} values in {p['name']} have leading/trailing spaces"})
        if p.get("case_variants"):
            issues.append({"column": p["name"], "kind": "inconsistent", "count": p["case_variants"],
                           "message": f"{p['name']} has {p['case_variants']} categories that differ only by case/spacing"})
    if dup:
        issues.append({"column": None, "kind": "duplicates", "count": dup, "message": f"{dup:,} duplicate rows"})
    if extraction and extraction.get("empty_rows_removed"):
        issues.append({"column": None, "kind": "empty_rows", "count": extraction["empty_rows_removed"],
                       "message": f"{extraction['empty_rows_removed']:,} empty rows were skipped during import",
                       "resolved": True})
    if extraction and extraction.get("subtotal_rows_removed"):
        issues.append({"column": None, "kind": "subtotals", "count": extraction["subtotal_rows_removed"],
                       "message": f"{extraction['subtotal_rows_removed']:,} subtotal rows were excluded",
                       "resolved": True})
    wide = crosstab_columns(cols)
    if wide:
        issues.append({"column": None, "kind": "crosstab", "count": len(wide), "columns": wide,
                       "message": f"{len(wide)} numeric columns are named like periods ({wide[0]} … {wide[-1]}). "
                                  "This looks like a crosstab; unpivot them into rows to chart trends over time."})
    cells = max(total * max(len(cols), 1), 1)
    bad = sum(p["null_count"] + p.get("invalid_count", 0) for p in columns) + dup * len(cols)
    score = max(0.0, round(100 * (1 - bad / cells), 1))
    return {
        "row_count": total,
        "column_count": len(cols),
        "duplicate_rows": dup,
        "quality_score": score,
        "columns": columns,
        "issues": issues,
        "extraction": extraction or {},
    }


def _profile_column(typed_sql: str, staging_sql: str | None, c: dict[str, Any], total: int, org_id: str) -> dict[str, Any]:
    q = quote_ident(c["name"])
    t = c["type"]
    out: dict[str, Any] = {"name": c["name"], "type": t, "role": c.get("role")}
    base = execute(
        f"SELECT count(*) - count({q}), approx_count_distinct({q}) FROM {typed_sql}", org_id=org_id
    ).rows[0]
    out["null_count"] = int(base[0])
    out["distinct_count"] = int(base[1] or 0)
    out["null_ratio"] = round(base[0] / total, 4) if total else 0
    if t in NUMERIC_TYPES:
        r = execute(
            f"SELECT min({q}), max({q}), avg({q}), median({q}), stddev_samp({q}), sum({q}), "
            f"quantile_cont({q}, 0.25), quantile_cont({q}, 0.75) FROM {typed_sql}", org_id=org_id
        ).rows[0]
        mn, mx, mean, med, sd, sm, q1, q3 = (_f(x) for x in r)
        out.update({"min": mn, "max": mx, "mean": mean, "median": med, "stddev": sd, "sum": sm, "p25": q1, "p75": q3})
        if q1 is not None and q3 is not None:
            iqr = q3 - q1
            lo, hi = q1 - 1.5 * iqr, q3 + 1.5 * iqr
            out["outlier_count"] = int(execute(
                f"SELECT count(*) FROM {typed_sql} WHERE {q} < ? OR {q} > ?", [lo, hi], org_id=org_id
            ).rows[0][0]) if iqr > 0 else 0
            out["outlier_bounds"] = [lo, hi]
        hist = execute(
            f"SELECT width_bucket_idx, count(*) FROM (SELECT LEAST(19, GREATEST(0, CAST(floor(({q} - ?) / NULLIF(? - ?, 0) * 20) AS INTEGER))) AS width_bucket_idx "
            f"FROM {typed_sql} WHERE {q} IS NOT NULL) GROUP BY 1 ORDER BY 1",
            [mn or 0, mx or 0, mn or 0], org_id=org_id,
        ).rows if mn is not None and mx is not None and mx != mn else []
        out["histogram"] = [[int(b), int(n)] for b, n in hist]
    elif t in TIME_TYPES:
        r = execute(f"SELECT min({q}), max({q}) FROM {typed_sql}", org_id=org_id).rows[0]
        out.update({"min": _f(r[0]), "max": _f(r[1])})
    else:
        top = execute(
            f"SELECT CAST({q} AS VARCHAR) v, count(*) n FROM {typed_sql} WHERE {q} IS NOT NULL GROUP BY 1 ORDER BY 2 DESC, 1 LIMIT 10",
            org_id=org_id,
        ).rows
        out["top_values"] = [{"value": v, "count": n} for v, n in top]
        if t in ("category", "geo_country", "geo_state", "geo_city", "text"):
            r = execute(
                f"SELECT count(DISTINCT CAST({q} AS VARCHAR)) - count(DISTINCT lower(regexp_replace(trim(CAST({q} AS VARCHAR)), '\\s+', ' ', 'g'))), "
                f"max(length(CAST({q} AS VARCHAR))) FROM {typed_sql}",
                org_id=org_id,
            ).rows[0]
            out["case_variants"] = int(r[0] or 0)
            out["max_length"] = r[1]
    if staging_sql and c.get("source_name") and not c.get("derived"):
        sq = quote_ident(c["source_name"])
        try:
            parts = [f"count(*) FILTER (WHERE {sq} IS NOT NULL AND {sq} <> trim({sq}))"]
            if t not in ("text", "category", "identifier", "geo_country", "geo_state", "geo_city", "geo_postal"):
                te = typed_expr(f"trim({sq})", t, c.get("format"), c.get("decimal_comma", False))
                parts.append(f"count(*) FILTER (WHERE NULLIF(trim({sq}), '') IS NOT NULL AND {te} IS NULL)")
            r = execute(f"SELECT {', '.join(parts)} FROM {staging_sql}", org_id=org_id).rows[0]
            out["whitespace_count"] = int(r[0])
            if len(r) > 1:
                out["invalid_count"] = int(r[1])
                if r[1]:
                    ex = execute(
                        f"SELECT DISTINCT {sq} FROM {staging_sql} WHERE NULLIF(trim({sq}), '') IS NOT NULL AND {te} IS NULL LIMIT 5",
                        org_id=org_id,
                    ).rows
                    out["invalid_examples"] = [x[0] for x in ex]
        except Exception:  # noqa: BLE001 - staging columns may have been renamed upstream
            pass
    return out

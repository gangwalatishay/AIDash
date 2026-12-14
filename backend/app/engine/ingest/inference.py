"""Automated schema inference over the staging (all-text) table, executed in DuckDB on a
reservoir sample so it scales to 1M-row / 500-column datasets."""

from __future__ import annotations

import re
from typing import Any

from app.engine.analytics.duck import execute
from app.engine.ingest.geo import COUNTRIES, US_STATES
from app.engine.ingest.typesql import DATE_FORMATS, col, date_expr, numeric_expr, storage_type

SAMPLE_ROWS = 20_000
OK = 0.95

H_CURRENCY = re.compile(
    r"(revenue|sales|price|cost|amount|profit|income|expense|spend|budget|salary|wage|pay|fee|"
    r"cogs|ebitda|margin\s*\$|usd|eur|gbp|inr|\$|€|£|value|balance|payment|invoice|net|gross|discount\s*amt)",
    re.I,
)
H_PERCENT = re.compile(r"(%|percent|pct|\brate\b|ratio|margin|share|ctr|conversion|growth|probability)", re.I)
H_ID = re.compile(r"(^id$|_id$|\bid\b|\bkey\b|uuid|guid|number$|\bno\.?$|#)", re.I)
H_CODE_TEXT = re.compile(r"(zip|postal|postcode|phone|mobile|sku|\bcode\b|account\s*(no|number)|iban|ssn)", re.I)
H_DATE = re.compile(r"(date|time|day|period|month|created|updated|timestamp|_at$|\bdt\b)", re.I)
H_YEAR = re.compile(r"^(fiscal\s*)?(year|yr|fy)$", re.I)
H_BOOL = re.compile(r"^(is|has|was|flag|active|enabled)\b", re.I)
GEO_HINTS = [
    (re.compile(r"(country|nation)", re.I), "geo_country"),
    (re.compile(r"(state|province|county)", re.I), "geo_state"),
    (re.compile(r"(city|town|municipality)", re.I), "geo_city"),
    (re.compile(r"(zip|postal|postcode)", re.I), "geo_postal"),
]


def infer_schema(source_sql: str, columns: list[str], org_id: str, total_rows: int) -> list[dict[str, Any]]:
    if not columns:
        return []
    sample = f"(SELECT * FROM {source_sql} USING SAMPLE reservoir({SAMPLE_ROWS} ROWS) REPEATABLE (42))"
    stats = _basic_stats(sample, columns, org_id)
    date_candidates = [c for c in columns if _maybe_date(c, stats[c])]
    date_stats = _date_stats(sample, date_candidates, org_id) if date_candidates else {}
    geo_stats = _geo_stats(sample, [c for c in columns if stats[c]["num_ratio"] < OK], org_id)
    schema = []
    for c in columns:
        sem, extra = _decide(c, stats[c], date_stats.get(c), geo_stats.get(c))
        entry = {
            "name": c,
            "source_name": c,
            "type": sem,
            "storage": storage_type(sem),
            "role": role_for(sem),
            "format": extra.get("format"),
            "decimal_comma": extra.get("decimal_comma", False),
            "inferred_type": sem,
            "confidence": round(extra.get("confidence", 1.0), 3),
            "null_ratio": round(1 - stats[c]["nn"] / max(stats[c]["n"], 1), 4),
            "distinct_estimate": stats[c]["distinct"],
        }
        schema.append(entry)
    return schema


def role_for(sem: str) -> str:
    if sem in ("date", "datetime"):
        return "time"
    if sem in ("integer", "float", "currency", "percentage"):
        return "measure"
    if sem in ("identifier", "text"):
        return "attribute" if sem == "text" else "identifier"
    if sem in ("latitude", "longitude"):
        return "geo"
    return "dimension"  # category, boolean, geo_*, year


def _basic_stats(sample: str, columns: list[str], org_id: str) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    # chunk columns to keep SQL size bounded
    for i in range(0, len(columns), 40):
        chunk = columns[i : i + 40]
        parts = ["count(*)"]
        for c in chunk:
            q = col(c)
            v = f"NULLIF(trim({q}), '')"
            n = numeric_expr(q)
            nd = numeric_expr(q, decimal_comma=True)
            parts += [
                f"count({v})",
                f"count({n}) FILTER (WHERE {v} IS NOT NULL)",
                f"count(*) FILTER (WHERE {n} IS NOT NULL AND {n} = floor({n}))",
                f"count(*) FILTER (WHERE regexp_matches({q}, '[$€£¥₹]'))",
                f"count(*) FILTER (WHERE strpos({q}, '%') > 0)",
                f"count(*) FILTER (WHERE lower(trim({q})) IN ('true','false','yes','no','y','n','t','f'))",
                f"approx_count_distinct({v})",
                f"min({n})",
                f"max({n})",
                f"count(*) FILTER (WHERE regexp_matches(trim({q}), '^\\d{{1,4}}[-/.]\\d{{1,2}}[-/.]\\d{{1,4}}|^[A-Za-z]{{3,9}}[ -]\\d|^\\d{{1,2}}[ -][A-Za-z]{{3}}'))",
                f"count(*) FILTER (WHERE regexp_matches(trim({q}), '^-?\\d{{1,3}}(\\.\\d{{3}})+(,\\d+)?$'))",
                f"count({nd}) FILTER (WHERE {v} IS NOT NULL)",
                f"count(*) FILTER (WHERE lower(trim({q})) IN ('0','1'))",
            ]
        row = execute(f"SELECT {', '.join(parts)} FROM {sample}", org_id=org_id).rows[0]
        n = row[0]
        k = 1
        for c in chunk:
            (nn, num, intg, cur, pct, boolw, distinct, mn, mx, datey, eu, num_eu, zeroone) = row[k : k + 13]
            k += 13
            decimal_comma = eu > 0.5 * max(nn, 1) and num_eu >= num
            out[c] = {
                "n": n, "nn": nn, "num": max(num, num_eu) if decimal_comma else num, "int": intg,
                "cur": cur, "pct": pct, "boolw": boolw, "distinct": int(distinct or 0), "min": mn, "max": mx,
                "datey": datey, "decimal_comma": decimal_comma, "zeroone": zeroone,
                "num_ratio": (max(num, num_eu) if decimal_comma else num) / nn if nn else 0.0,
            }
    return out


def _maybe_date(name: str, st: dict[str, Any]) -> bool:
    if st["nn"] == 0:
        return False
    if st["datey"] / st["nn"] >= 0.5:
        return True
    return bool(H_DATE.search(name)) and st["num_ratio"] < OK


def _date_stats(sample: str, columns: list[str], org_id: str) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for c in columns:
        q = col(c)
        parts = [f"count(NULLIF(trim({q}), ''))", f"count(TRY_CAST(trim({q}) AS TIMESTAMP))"]
        for date_fmt in DATE_FORMATS:
            e = f"TRY_STRPTIME(trim({q}), '{date_fmt}')"
            parts.append(f"count({e})")
        parts.append(
            f"count(*) FILTER (WHERE TRY_CAST(trim({q}) AS TIMESTAMP) IS NOT NULL AND "
            f"CAST(TRY_CAST(trim({q}) AS TIMESTAMP) AS TIME) <> TIME '00:00:00')"
        )
        row = execute(f"SELECT {', '.join(parts)} FROM {sample}", org_id=org_id).rows[0]
        nn, iso = row[0], row[1]
        fmt_counts = row[2 : 2 + len(DATE_FORMATS)]
        best_i = max(range(len(DATE_FORMATS)), key=lambda i: fmt_counts[i])
        best_fmt, best = DATE_FORMATS[best_i], fmt_counts[best_i]
        # Ambiguity (dd/mm vs mm/dd): prefer the format that parses more; ties fall back to US order
        fmt = None
        ok = iso
        if best > iso:
            fmt, ok = best_fmt, best
        has_time = row[-1] > 0 or (fmt is not None and "%H" in fmt)
        out[c] = {"nn": nn, "ok": ok, "format": fmt, "has_time": has_time}
        if fmt and has_time is False and "%H" not in fmt:
            out[c]["has_time"] = _has_time(sample, c, fmt, org_id)
    return out


def _has_time(sample: str, c: str, fmt: str, org_id: str) -> bool:
    e = date_expr(col(c), fmt)
    r = execute(f"SELECT count(*) FILTER (WHERE CAST({e} AS TIME) <> TIME '00:00:00') FROM {sample}", org_id=org_id)
    return r.rows[0][0] > 0


def _geo_stats(sample: str, columns: list[str], org_id: str) -> dict[str, dict[str, float]]:
    if not columns:
        return {}
    countries = "[" + ",".join("'" + x.replace("'", "''") + "'" for x in COUNTRIES) + "]"
    states = "[" + ",".join("'" + x.replace("'", "''") + "'" for x in US_STATES) + "]"
    out = {}
    for i in range(0, len(columns), 40):
        chunk = columns[i : i + 40]
        parts = []
        for c in chunk:
            v = f"lower(trim({col(c)}))"
            parts += [
                f"count(*) FILTER (WHERE list_contains({countries}, {v}))",
                f"count(*) FILTER (WHERE list_contains({states}, {v}))",
                f"count(NULLIF(trim({col(c)}), ''))",
            ]
        row = execute(f"SELECT {', '.join(parts)} FROM {sample}", org_id=org_id).rows[0]
        for j, c in enumerate(chunk):
            cn, st, nn = row[j * 3 : j * 3 + 3]
            out[c] = {"country": cn / nn if nn else 0, "state": st / nn if nn else 0}
    return out


def _decide(name: str, st: dict[str, Any], ds: dict[str, Any] | None, geo: dict[str, float] | None):
    nn, n = st["nn"], st["n"]
    if nn == 0:
        return "text", {"confidence": 0.0}
    num_ratio = st["num_ratio"]
    distinct = st["distinct"]

    # boolean words
    if st["boolw"] / nn >= OK and distinct <= 2:
        return "boolean", {"confidence": st["boolw"] / nn}
    if H_BOOL.search(name) and st["zeroone"] / nn >= OK:
        return "boolean", {"confidence": st["zeroone"] / nn}

    # textual codes that look numeric (zip codes, phone numbers, SKUs) must stay text
    if H_CODE_TEXT.search(name):
        for rx, sem in GEO_HINTS:
            if sem == "geo_postal" and rx.search(name):
                return "geo_postal", {"confidence": 0.9}
        return "identifier", {"confidence": 0.9}

    # dates (explicit date strings beat numbers, except yyyymmdd ints without a date-like header)
    if ds and ds["nn"] and ds["ok"] / ds["nn"] >= OK:
        if num_ratio < OK or (H_DATE.search(name) and ds.get("format") == "%Y%m%d"):
            return ("datetime" if ds["has_time"] else "date"), {
                "format": ds["format"], "confidence": ds["ok"] / ds["nn"]}

    if num_ratio >= OK:
        conf = num_ratio
        lname = name.lower()
        if re.search(r"\b(lat|latitude)\b", lname) and _in(st, -90, 90):
            return "latitude", {"confidence": conf}
        if re.search(r"\b(lon|lng|long|longitude)\b", lname) and _in(st, -180, 180):
            return "longitude", {"confidence": conf}
        integral = st["int"] >= st["num"] and st["num"] > 0
        if H_YEAR.search(name.strip()) and integral and _in(st, 1900, 2100):
            return "year", {"confidence": conf}
        if st["pct"] / nn > 0.5:
            return "percentage", {"confidence": conf, "decimal_comma": st["decimal_comma"]}
        if st["cur"] / nn > 0.3:
            return "currency", {"confidence": conf, "decimal_comma": st["decimal_comma"]}
        if H_ID.search(name) and integral and distinct >= 0.9 * min(nn, n):
            return "identifier", {"confidence": conf}
        if H_PERCENT.search(name) and _in(st, -1.5, 1.5) and not integral:
            return "percentage", {"confidence": conf * 0.9, "decimal_comma": st["decimal_comma"]}
        if H_CURRENCY.search(name) and not re.search(r"(qty|quantity|units|count|number of)", name, re.I):
            return "currency", {"confidence": conf * 0.9, "decimal_comma": st["decimal_comma"]}
        if integral:
            return "integer", {"confidence": conf, "decimal_comma": st["decimal_comma"]}
        return "float", {"confidence": conf, "decimal_comma": st["decimal_comma"]}

    # text-like columns
    for rx, sem in GEO_HINTS:
        if rx.search(name) and sem != "geo_postal":
            if sem == "geo_state" and re.search(r"statement|status", name, re.I):
                continue
            return sem, {"confidence": 0.85}
    if geo:
        if geo["country"] >= 0.6:
            return "geo_country", {"confidence": geo["country"]}
        if geo["state"] >= 0.6:
            return "geo_state", {"confidence": geo["state"]}
    if H_ID.search(name) and distinct >= 0.9 * min(nn, n):
        return "identifier", {"confidence": 0.8}
    if distinct <= 50 or (distinct <= 1000 and distinct <= 0.5 * nn):
        return "category", {"confidence": 0.9}
    return "text", {"confidence": 0.8}


def _in(st: dict[str, Any], lo: float, hi: float) -> bool:
    return st["min"] is not None and st["max"] is not None and lo <= st["min"] and st["max"] <= hi

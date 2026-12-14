"""SQL expressions that convert raw text cells into typed values (shared by inference & cleaning)."""

from __future__ import annotations

from app.engine.analytics.duck import quote_ident, quote_literal

SEMANTIC_TYPES = (
    "integer", "float", "currency", "percentage", "date", "datetime", "boolean", "category", "text",
    "geo_country", "geo_state", "geo_city", "geo_postal", "latitude", "longitude", "identifier", "year",
)
NUMERIC_TYPES = {"integer", "float", "currency", "percentage", "latitude", "longitude", "year"}
TEXT_TYPES = {"category", "text", "geo_country", "geo_state", "geo_city", "geo_postal", "identifier"}
TIME_TYPES = {"date", "datetime"}

DATE_FORMATS = [
    "%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S.%f",
    "%Y/%m/%d", "%m/%d/%Y", "%d/%m/%Y", "%m/%d/%y", "%d/%m/%y", "%m-%d-%Y", "%d-%m-%Y", "%d.%m.%Y",
    "%m/%d/%Y %H:%M", "%d/%m/%Y %H:%M", "%m/%d/%Y %H:%M:%S", "%d/%m/%Y %H:%M:%S", "%d-%b-%Y", "%d %b %Y",
    "%b %d, %Y", "%B %d, %Y", "%d %B %Y", "%b %Y", "%B %Y", "%Y-%m", "%b-%y", "%Y%m%d",
]


def storage_type(sem: str) -> str:
    return {
        "integer": "BIGINT", "year": "BIGINT", "float": "DOUBLE", "currency": "DOUBLE", "percentage": "DOUBLE",
        "latitude": "DOUBLE", "longitude": "DOUBLE", "date": "DATE", "datetime": "TIMESTAMP",
        "boolean": "BOOLEAN",
    }.get(sem, "VARCHAR")


UNAMBIGUOUS_DATE_FORMATS = ["%d-%b-%Y", "%d %b %Y", "%b %d, %Y", "%B %d, %Y", "%d %B %Y", "%b %Y", "%B %Y", "%b-%Y",
                            "%b-%y", "%Y-%m", "%Y/%m/%d", "%Y/%m"]


def numeric_expr(col_sql: str, decimal_comma: bool = False) -> str:
    """Parse '$1,234.50', '(1,234)', '12.5%', '1.234,56' (decimal comma) into DOUBLE."""
    t = f"trim({col_sql})"
    neg = f"regexp_replace({t}, '^\\((.*)\\)$', '-\\1')"
    if decimal_comma:
        cleaned = f"replace(replace(regexp_replace({neg}, '[\\s$€£¥₹%]|USD|EUR|GBP|INR', '', 'g'), '.', ''), ',', '.')"
    else:
        cleaned = f"regexp_replace({neg}, '[\\s$€£¥₹,%]|USD|EUR|GBP|INR', '', 'g')"
    return f"TRY_CAST({cleaned} AS DOUBLE)"


def percent_expr(col_sql: str, decimal_comma: bool = False) -> str:
    n = numeric_expr(col_sql, decimal_comma)
    return f"(CASE WHEN strpos({col_sql}, '%') > 0 THEN {n} / 100.0 ELSE {n} END)"


def date_expr(col_sql: str, fmt: str | None) -> str:
    t = f"trim({col_sql})"
    if fmt:
        return f"COALESCE(TRY_STRPTIME({t}, {quote_literal(fmt)}), TRY_CAST({t} AS TIMESTAMP))"
    # no detected format (e.g. a user cast or an unpivoted header like "Jan 2024"): ISO, then formats whose
    # meaning cannot be ambiguous (month names, year-month). Never guesses between 03/04 day-first/month-first.
    fallback = ", ".join(quote_literal(f) for f in UNAMBIGUOUS_DATE_FORMATS)
    return f"COALESCE(TRY_CAST({t} AS TIMESTAMP), TRY_STRPTIME({t}, [{fallback}]))"


def bool_expr(col_sql: str) -> str:
    t = f"lower(trim({col_sql}))"
    return (
        f"(CASE WHEN {t} IN ('true','yes','y','t','1') THEN TRUE "
        f"WHEN {t} IN ('false','no','n','f','0') THEN FALSE ELSE NULL END)"
    )


def typed_expr(col_sql: str, sem: str, fmt: str | None = None, decimal_comma: bool = False) -> str:
    if sem == "percentage":
        return percent_expr(col_sql, decimal_comma)
    if sem in ("integer", "year"):
        return f"TRY_CAST(round({numeric_expr(col_sql, decimal_comma)}) AS BIGINT)"
    if sem in NUMERIC_TYPES:
        return numeric_expr(col_sql, decimal_comma)
    if sem == "date":
        return f"CAST({date_expr(col_sql, fmt)} AS DATE)"
    if sem == "datetime":
        return date_expr(col_sql, fmt)
    if sem == "boolean":
        return bool_expr(col_sql)
    return f"NULLIF({col_sql}, '')"


def col(name: str) -> str:
    return quote_ident(name)

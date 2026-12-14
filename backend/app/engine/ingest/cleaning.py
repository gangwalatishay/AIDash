"""Non-destructive data preparation: an ordered, auditable recipe of transformation steps is
compiled into a DuckDB SQL pipeline that reads the immutable staging table and produces the
typed analytical table. The original upload is never modified."""

from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import Any

from app.engine.analytics.duck import quote_ident, quote_literal
from app.engine.ingest.typesql import NUMERIC_TYPES, SEMANTIC_TYPES, TEXT_TYPES, storage_type, typed_expr

STEP_OPS = {
    "rename", "drop_column", "cast", "trim", "change_case", "replace", "remove_subtotals",
    "remove_duplicates", "drop_nulls", "fill_nulls", "drop_invalid", "filter_rows", "unpivot",
}
TEXT_STAGE = {"trim", "change_case", "replace", "remove_subtotals", "unpivot"}
VALUE_STAGE = {"remove_duplicates", "drop_nulls", "fill_nulls", "drop_invalid", "filter_rows"}


class RecipeError(ValueError):
    pass


@dataclass
class CompiledRecipe:
    sql: str  # full SELECT producing the typed table (with __row)
    ctes: list[tuple[str, str]]  # (name, label) for step-effect counting
    schema: list[dict[str, Any]]  # final output schema


def validate_step(step: dict[str, Any], columns: set[str]) -> None:
    op = step.get("op")
    if op not in STEP_OPS:
        raise RecipeError(f"Unknown transformation '{op}'.")
    for key in ("column",):
        if key in step and step[key] not in columns:
            raise RecipeError(f"Column '{step[key]}' does not exist.")
    cols = step.get("columns")
    if isinstance(cols, list):
        missing = [c for c in cols if c not in columns]
        if missing:
            raise RecipeError(f"Columns do not exist: {', '.join(missing)}")
    if op == "rename":
        to = str(step.get("to", "")).strip()
        if not to or len(to) > 120 or to.startswith("__"):
            raise RecipeError("Invalid new column name.")
        if to in columns and to != step["column"]:
            raise RecipeError(f"A column named '{to}' already exists.")
    if op == "cast" and step.get("to") not in SEMANTIC_TYPES:
        raise RecipeError("Unsupported target type.")
    if op == "fill_nulls" and step.get("strategy") not in ("zero", "mean", "median", "mode", "value", "forward", "backward"):
        raise RecipeError("Unsupported fill strategy.")
    if op == "change_case" and step.get("mode") not in ("upper", "lower", "title"):
        raise RecipeError("Unsupported case mode.")
    if op == "unpivot":
        cols_ = step.get("columns")
        if not isinstance(cols_, list) or len(cols_) < 2:
            raise RecipeError("Choose at least two columns to unpivot.")
        if len(set(cols_)) != len(cols_):
            raise RecipeError("A column is listed twice.")
        if len(cols_) >= len(columns):
            raise RecipeError("Keep at least one column as an identifier (e.g. Product) when unpivoting.")
        names = [str(step.get("names_to", "")).strip(), str(step.get("values_to", "")).strip()]
        remaining = columns - set(cols_)
        for nm in names:
            if not nm or len(nm) > 120 or nm.startswith("__"):
                raise RecipeError("Name the new label and value columns.")
            if nm in remaining:
                raise RecipeError(f"A column named '{nm}' already exists.")
        if names[0] == names[1]:
            raise RecipeError("The label and value columns need different names.")
    if op == "filter_rows" and step.get("operator") not in ("eq", "neq", "gt", "lt", "gte", "lte", "contains", "not_contains"):
        raise RecipeError("Unsupported filter operator.")


def resolve(schema: list[dict[str, Any]], recipe: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    final, resolved, _ = resolve_all(schema, recipe)
    return final, resolved


def _unpivot_value_type(cols: list[dict[str, Any]]) -> dict[str, Any]:
    types = {c["type"] for c in cols}
    if len(types) == 1:
        t = types.pop()
        return {"type": t, "format": cols[0].get("format"), "decimal_comma": cols[0].get("decimal_comma", False)}
    if types <= NUMERIC_TYPES:
        return {"type": "currency" if "currency" in types else "float", "format": None,
                "decimal_comma": any(c.get("decimal_comma") for c in cols)}
    return {"type": "text", "format": None, "decimal_comma": False}


def resolve_all(schema: list[dict[str, Any]], recipe: list[dict[str, Any]]
                ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Walk the recipe, validating references against the evolving column set. Returns
    (final_schema, steps_with_source_columns, every_column_entry_ever_created); steps refer to source
    (physical) names. Unpivot creates derived columns with synthetic source names ``__unpivot<k>_*``."""
    out_schema = [dict(c) for c in schema]
    by_name = {c["name"]: c for c in out_schema}
    resolved: list[dict[str, Any]] = []
    for step in recipe:
        if step.get("disabled"):
            continue
        validate_step(step, set(by_name))
        s = copy.deepcopy(step)
        if "column" in s:
            s["column"] = by_name[s["column"]]["source_name"]
        if isinstance(s.get("columns"), list):
            s["columns"] = [by_name[c]["source_name"] for c in s["columns"]]
        op = step["op"]
        if op == "rename":
            entry = by_name.pop(step["column"])
            entry["name"] = step["to"].strip()
            by_name[entry["name"]] = entry
        elif op == "drop_column":
            entry = by_name.pop(step["column"])
            entry["dropped"] = True
        elif op == "cast":
            entry = by_name[step["column"]]
            entry["type"] = step["to"]
            entry["storage"] = storage_type(step["to"])
            if "format" in step:
                entry["format"] = step.get("format") or None
            entry["type_overridden"] = True
            from app.engine.ingest.inference import role_for

            entry["role"] = role_for(step["to"])
        elif op == "unpivot":
            from app.engine.ingest.inference import role_for

            k = sum(1 for r in resolved if r["op"] == "unpivot")
            src_cols = [by_name.pop(c) for c in step["columns"]]
            for e in src_cols:
                e["dropped"] = True
            vt = _unpivot_value_type(src_cols)
            label = {"name": step["names_to"].strip(), "source_name": f"__unpivot{k}_name", "type": "category",
                     "storage": storage_type("category"), "format": None, "role": role_for("category"),
                     "derived": True, "confidence": 1.0, "null_ratio": 0.0}
            value = {"name": step["values_to"].strip(), "source_name": f"__unpivot{k}_value", **vt,
                     "storage": storage_type(vt["type"]), "role": role_for(vt["type"]), "derived": True,
                     "confidence": 1.0, "null_ratio": 0.0}
            for e in (label, value):
                out_schema.append(e)
                by_name[e["name"]] = e
            s["names_src"], s["values_src"] = label["source_name"], value["source_name"]
        resolved.append(s)
    final = [c for c in out_schema if not c.get("dropped")]
    return final, resolved, out_schema


def compile_recipe(source_sql: str, schema: list[dict[str, Any]], recipe: list[dict[str, Any]]) -> CompiledRecipe:
    final_schema, steps, every = resolve_all(schema, recipe)
    all_src = [c["source_name"] for c in schema]
    type_of = {c["source_name"]: c for c in final_schema}
    for col_def in every:
        if col_def["source_name"] not in type_of:
            type_of[col_def["source_name"]] = {**col_def, "dropped": True}
    ctes: list[tuple[str, str, str]] = [("s0", f"SELECT * FROM {source_sql}", "source")]
    n = 0

    def add(sql: str, label: str) -> None:
        nonlocal n
        n += 1
        ctes.append((f"s{n}", sql, label))

    prev = lambda: ctes[-1][0]  # noqa: E731

    # ---- text stage (operates on raw text)
    for st in steps:
        op = st["op"]
        if op not in TEXT_STAGE:
            continue
        if op == "trim":
            targets = all_src if st.get("columns") in (None, "*") else st["columns"]
            repl = ", ".join(f"NULLIF(trim(regexp_replace({quote_ident(c)}, '\\s+', ' ', 'g')), '') AS {quote_ident(c)}"
                             for c in targets)
            add(f"SELECT * REPLACE ({repl}) FROM {prev()}", "Trim whitespace")
        elif op == "change_case":
            c = quote_ident(st["column"])
            fn = {"upper": f"upper({c})", "lower": f"lower({c})",
                  "title": f"list_aggregate(list_transform(string_split(lower({c}), ' '), lambda x: upper(x[1]) || x[2:]), 'string_agg', ' ')"}[st["mode"]]
            add(f"SELECT * REPLACE ({fn} AS {c}) FROM {prev()}", f"Change case of {st['column']}")
        elif op == "replace":
            c = quote_ident(st["column"])
            find = quote_literal(str(st.get("find", "")))
            rep = "NULL" if st.get("replace") is None else quote_literal(str(st.get("replace")))
            if st.get("match") == "contains":
                expr = f"replace({c}, {find}, {rep})" if st.get("replace") is not None else f"CASE WHEN strpos({c}, {find})>0 THEN NULL ELSE {c} END"
            else:
                expr = f"CASE WHEN {c} = {find} THEN {rep} ELSE {c} END"
            add(f"SELECT * REPLACE ({expr} AS {c}) FROM {prev()}", f"Replace values in {st['column']}")
        elif op == "remove_subtotals":
            targets = [st["column"]] if st.get("column") else all_src[:3]
            cond = " OR ".join(
                f"regexp_matches(coalesce({quote_ident(c)}, ''), '^\\s*(grand\\s+total|sub[\\s-]?total|total)\\b', 'i')"
                for c in targets)
            add(f"SELECT * FROM {prev()} WHERE NOT ({cond})", "Remove subtotal rows")
        elif op == "unpivot":
            cols = st["columns"]
            on = ", ".join(quote_ident(c) for c in cols)
            # one row per (original row, unpivoted column); empty cells are skipped (crosstab blanks)
            add(f"SELECT * REPLACE (row_number() OVER (ORDER BY __row) AS __row) FROM (UNPIVOT {prev()} ON {on} "
                f"INTO NAME {quote_ident(st['names_src'])} VALUE {quote_ident(st['values_src'])})", f"Unpivot {len(cols)} columns into {st['names_to']} / {st['values_to']}")
            all_src = [c for c in all_src if c not in cols] + [st["names_src"], st["values_src"]]

    # ---- typing stage
    invalid_checks = {st["column"] for st in steps if st["op"] == "drop_invalid"}
    sel = []
    raw_keep = []
    for c in all_src:
        info = type_of[c]
        if info.get("dropped") and c not in invalid_checks:
            continue
        e = typed_expr(quote_ident(c), info["type"], info.get("format"), info.get("decimal_comma", False))
        sel.append(f"{e} AS {quote_ident(c)}")
        if c in invalid_checks:
            raw_keep.append(f"{quote_ident(c)} AS {quote_ident('__raw_' + c)}")
    add(f"SELECT {', '.join(sel + raw_keep + ['__row'])} FROM {prev()}", "Apply column types")

    # ---- value stage
    live = [c for c in all_src if not type_of[c].get("dropped")]
    for st in steps:
        op = st["op"]
        if op not in VALUE_STAGE:
            continue
        if op == "drop_invalid":
            c = st["column"]
            add(
                f"SELECT * FROM {prev()} WHERE NOT ({quote_ident('__raw_' + c)} IS NOT NULL "
                f"AND trim({quote_ident('__raw_' + c)}) <> '' AND {quote_ident(c)} IS NULL)",
                f"Drop rows with invalid {c}",
            )
        elif op == "drop_nulls":
            targets = st.get("columns") or ([st["column"]] if st.get("column") else live)
            cond = " AND ".join(f"{quote_ident(c)} IS NOT NULL" for c in targets)
            add(f"SELECT * FROM {prev()} WHERE {cond}", "Drop rows with missing values")
        elif op == "remove_duplicates":
            targets = st.get("columns") or live
            part = ", ".join(quote_ident(c) for c in targets)
            add(
                f"SELECT * EXCLUDE (__dup) FROM (SELECT *, row_number() OVER (PARTITION BY {part} ORDER BY __row) AS __dup "
                f"FROM {prev()}) WHERE __dup = 1",
                "Remove duplicate rows",
            )
        elif op == "fill_nulls":
            c = st["column"]
            q = quote_ident(c)
            info = type_of[c]
            strategy = st["strategy"]
            if strategy == "zero":
                fill = "0" if info["type"] in NUMERIC_TYPES else "'0'"
                expr = f"COALESCE({q}, {fill})"
            elif strategy == "mean":
                expr = f"COALESCE({q}, avg({q}) OVER ())"
            elif strategy == "median":
                expr = f"COALESCE({q}, median({q}) OVER ())"
            elif strategy == "mode":
                expr = f"COALESCE({q}, mode({q}) OVER ())"
            elif strategy == "forward":
                expr = (f"COALESCE({q}, last_value({q} IGNORE NULLS) OVER (ORDER BY __row "
                        f"ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW))")
            elif strategy == "backward":
                expr = (f"COALESCE({q}, first_value({q} IGNORE NULLS) OVER (ORDER BY __row "
                        f"ROWS BETWEEN CURRENT ROW AND UNBOUNDED FOLLOWING))")
            else:
                expr = f"COALESCE({q}, TRY_CAST({quote_literal(str(st.get('value', '')))} AS {storage_type(info['type'])}))"
            if info["type"] == "integer" and strategy in ("mean", "median"):
                expr = f"CAST(round({expr}) AS BIGINT)"
            add(f"SELECT * REPLACE ({expr} AS {q}) FROM {prev()}", f"Fill missing {c} ({strategy})")
        elif op == "filter_rows":
            c = quote_ident(st["column"])
            v = st.get("value")
            info = type_of[st["column"]]
            lit = (f"TRY_CAST({quote_literal(str(v))} AS {storage_type(info['type'])})"
                   if info["type"] not in TEXT_TYPES else quote_literal(str(v)))
            op_sql = {"eq": "=", "neq": "<>", "gt": ">", "lt": "<", "gte": ">=", "lte": "<="}.get(st["operator"])
            if op_sql:
                cond = f"{c} {op_sql} {lit}"
            elif st["operator"] == "contains":
                cond = f"strpos(CAST({c} AS VARCHAR), {quote_literal(str(v))}) > 0"
            else:
                cond = f"strpos(CAST({c} AS VARCHAR), {quote_literal(str(v))}) = 0"
            add(f"SELECT * FROM {prev()} WHERE {cond}", f"Keep rows where {st['column']} {st['operator']} {v}")

    final_cols = [f"{quote_ident(c['source_name'])} AS {quote_ident(c['name'])}" for c in final_schema]
    with_sql = "WITH " + ", ".join(f"{name} AS ({sql})" for name, sql, _ in ctes)
    full = f"{with_sql} SELECT {', '.join(final_cols + ['__row'])} FROM {ctes[-1][0]}"
    return CompiledRecipe(sql=full, ctes=[(n_, lbl) for n_, _, lbl in ctes], schema=final_schema)


def step_effects_sql(compiled: CompiledRecipe) -> str:
    """SQL returning the row count after each CTE (to explain the effect of every step)."""
    with_part = compiled.sql[: compiled.sql.rfind(" SELECT ")]
    counts = ", ".join(f"(SELECT count(*) FROM {name})" for name, _ in compiled.ctes)
    return f"{with_part} SELECT {counts}"

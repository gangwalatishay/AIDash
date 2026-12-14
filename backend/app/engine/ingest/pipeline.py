"""Ingestion pipeline building blocks (storage-agnostic): raw file -> encrypted staging Parquet
(all text, immutable) -> schema inference -> recipe -> encrypted typed Parquet -> profile."""

from __future__ import annotations

import os
import shutil
import tempfile
import time
from dataclasses import dataclass, field
from typing import Any

from app.engine.analytics.duck import (
    copy_to_encrypted_parquet,
    execute,
    parquet_source,
    quote_ident,
    quote_literal,
)
from app.engine.ingest.cleaning import compile_recipe
from app.engine.ingest.inference import infer_schema
from app.engine.ingest.profiling import profile_table
from app.engine.ingest.reader import ExtractResult, TableSelection, extract_table


@dataclass
class StageResult:
    columns: list[str]
    extraction: dict[str, Any]
    timings: dict[str, float] = field(default_factory=dict)


def build_staging(raw_path: str, kind: str, sheets: list[str | None], selection: dict[str, Any],
                  out_path: str, org_id: str, max_rows: int, max_cols: int,
                  csv_meta: dict[str, Any] | None = None, combine_label: str = "Sheet") -> StageResult:
    """Extract one or several sheets into one encrypted staging parquet. Multiple sheets are
    combined by column name (UNION BY NAME) with an extra column naming the source sheet."""
    t0 = time.perf_counter()
    tmpdir = tempfile.mkdtemp(prefix="aidash-stage-")
    parts: list[str] = []
    totals = {"rows": 0, "empty_rows_removed": 0, "subtotal_rows_removed": 0}
    try:
        per_sheet = selection.get("per_sheet") or {}
        for i, sheet in enumerate(sheets):
            sel = TableSelection.from_dict(per_sheet.get(sheet or "", selection))
            p = os.path.join(tmpdir, f"part{i}.parquet")
            extra = (combine_label, sheet or "") if len(sheets) > 1 else None
            res: ExtractResult = extract_table(raw_path, kind, sheet, sel, p, max_rows, max_cols, csv_meta, extra)
            totals["rows"] += res.row_count
            totals["empty_rows_removed"] += res.empty_rows_removed
            totals["subtotal_rows_removed"] += res.subtotal_rows_removed
            if totals["rows"] > max_rows:
                from app.engine.ingest.reader import ParseError

                raise ParseError(f"The combined sheets exceed the {max_rows:,} row limit.")
            parts.append(p)
        t1 = time.perf_counter()
        if len(parts) == 1:
            sql = f"SELECT * FROM read_parquet({quote_literal(parts[0])})"
        else:
            sql = " UNION ALL BY NAME ".join(f"SELECT * FROM read_parquet({quote_literal(p)})" for p in parts)
            sql = f"SELECT * EXCLUDE (__row), row_number() OVER () AS __row FROM ({sql})"
        copy_to_encrypted_parquet(sql, out_path, org_id)
        cols = [c for c in execute(f"DESCRIBE SELECT * FROM {parquet_source(out_path, org_id)}", org_id=org_id).rows]
        columns = [c[0] for c in cols if c[0] != "__row"]
        t2 = time.perf_counter()
    finally:
        for p in parts:
            if os.path.exists(p):
                os.unlink(p)
        shutil.rmtree(tmpdir, ignore_errors=True)
    return StageResult(columns=columns, extraction=totals,
                       timings={"extract_s": round(t1 - t0, 3), "stage_write_s": round(t2 - t1, 3)})


def infer(staging_path: str, columns: list[str], org_id: str, rows: int) -> list[dict[str, Any]]:
    return infer_schema(parquet_source(staging_path, org_id), columns, org_id, rows)


def build_typed(staging_path: str, schema: list[dict[str, Any]], recipe: list[dict[str, Any]], out_path: str,
                org_id: str) -> tuple[list[dict[str, Any]], int]:
    """Apply the cleaning recipe to the immutable staging snapshot and write the typed, encrypted Parquet.
    (Append mode builds a cumulative staging file first - see append_staging - so it needs no special case.)"""
    compiled = compile_recipe(parquet_source(staging_path, org_id), schema, recipe)
    sql = compiled.sql
    final_schema = compiled.schema
    copy_to_encrypted_parquet(sql, out_path, org_id)
    n = execute(f"SELECT count(*) FROM {parquet_source(out_path, org_id)}", org_id=org_id).rows[0][0]
    return final_schema, n


def profile(typed_path: str, staging_path: str | None, schema: list[dict[str, Any]], org_id: str,
            extraction: dict[str, Any] | None) -> dict[str, Any]:
    return profile_table(parquet_source(typed_path, org_id),
                         parquet_source(staging_path, org_id) if staging_path else None,
                         schema, org_id, extraction)


def recipe_preview(staging_path: str, schema: list[dict[str, Any]], recipe: list[dict[str, Any]], org_id: str,
                   limit: int = 100) -> dict[str, Any]:
    from app.engine.analytics.query import jsonable
    from app.engine.ingest.cleaning import step_effects_sql

    compiled = compile_recipe(parquet_source(staging_path, org_id), schema, recipe)
    res = execute(f"SELECT * EXCLUDE (__row) FROM ({compiled.sql}) LIMIT {int(limit)}", org_id=org_id)
    counts = execute(step_effects_sql(compiled), org_id=org_id).rows[0]
    effects = []
    for i, (_name, label) in enumerate(compiled.ctes):
        effects.append({"step": label, "rows": counts[i], "delta": counts[i] - counts[i - 1] if i else 0})
    return {
        "columns": res.columns,
        "rows": [[jsonable(v) for v in r] for r in res.rows],
        "schema": compiled.schema,
        "effects": effects,
        "row_count": counts[-1],
        "source_rows": counts[0],
    }


def append_staging(prev_staging: str, new_staging: str, out_path: str, org_id: str) -> int:
    """Cumulative staging for append mode: previous rows + new rows (aligned by column name)."""
    prev = parquet_source(prev_staging, org_id)
    new = parquet_source(new_staging, org_id)
    sql = (f"SELECT * FROM {prev} UNION ALL BY NAME "
           f"SELECT * REPLACE (__row + (SELECT coalesce(max(__row), 0) FROM {prev}) AS __row) FROM {new}")
    copy_to_encrypted_parquet(sql, out_path, org_id)
    return execute(f"SELECT count(*) FROM {parquet_source(out_path, org_id)}", org_id=org_id).rows[0][0]


def rename_staging(src: str, out_path: str, mapping: dict[str, str], org_id: str) -> list[str]:
    """Apply a schema-drift column mapping (new name -> existing name) to a staging file."""
    cols = [r[0] for r in execute(f"DESCRIBE SELECT * FROM {parquet_source(src, org_id)}", org_id=org_id).rows]
    sel = [f"{quote_ident(c)} AS {quote_ident(mapping.get(c, c))}" for c in cols]
    copy_to_encrypted_parquet(f"SELECT {', '.join(sel)} FROM {parquet_source(src, org_id)}", out_path, org_id)
    return [mapping.get(c, c) for c in cols if c != "__row"]

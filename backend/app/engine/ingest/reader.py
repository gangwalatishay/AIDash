"""Spreadsheet reading: workbook inspection, header/range detection, merged cells and
streaming extraction of the selected table into a staging (all-text) Parquet file."""

from __future__ import annotations

import codecs
import csv
import datetime as dt
import math
import os
import re
import tempfile
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from app.engine.ingest.filesafety import UnsafeFileError

PREVIEW_ROWS = 40
PREVIEW_COLS = 80
BATCH_ROWS = 50_000
SUBTOTAL_RE = re.compile(r"^\s*(grand\s+total|sub[\s-]?total|total)\b", re.I)


class ParseError(Exception):
    """User-facing parse failure."""


@dataclass
class TableSelection:
    header_row: int = 0  # 0-based absolute row index of (first) header row; -1 = no header
    header_rows: int = 1
    first_col: int = 0
    last_col: int | None = None  # inclusive
    last_row: int | None = None  # inclusive, None = until end
    skip_subtotals: bool = False

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> TableSelection:
        d = d or {}
        return cls(**{k: d[k] for k in cls.__dataclass_fields__ if k in d})

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------- value helpers


def cell_to_text(v: Any) -> str | None:
    if v is None:
        return None
    if isinstance(v, str):
        return v if v != "" else None
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, float):
        if math.isnan(v) or math.isinf(v):
            return None
        if v.is_integer() and abs(v) < 1e15:
            return str(int(v))
        return repr(v)
    if isinstance(v, int):
        return str(v)
    if isinstance(v, dt.datetime):
        if v.hour == v.minute == v.second == v.microsecond == 0:
            return v.date().isoformat()
        return v.isoformat(sep=" ")
    if isinstance(v, dt.date):
        return v.isoformat()
    if isinstance(v, dt.time):
        return v.isoformat()
    if isinstance(v, dt.timedelta):
        return str(v.total_seconds())
    return str(v)


_NUM_RE = re.compile(r"^[\s$€£¥₹(+-]*\d[\d,\s]*(\.\d+)?\s*%?\)?\s*$")
_DATE_RE = re.compile(r"^\d{1,4}[-/.]\d{1,2}[-/.]\d{1,4}")


def _is_texty(v: Any) -> bool:
    if not isinstance(v, str) or v.strip() == "":
        return False
    s = v.strip()
    return not (_NUM_RE.match(s) or _DATE_RE.match(s))


def _nonempty(v: Any) -> bool:
    return v is not None and not (isinstance(v, str) and v.strip() == "")


# ---------------------------------------------------------------- merged cells


def merged_fill_map(merged: list[tuple[tuple[int, int], tuple[int, int]]], grid_get, limit: int = 200_000):
    """Map every covered (row, col) of merged ranges to the anchor cell value."""
    out: dict[tuple[int, int], Any] = {}
    count = 0
    for (r1, c1), (r2, c2) in merged:
        anchor = grid_get(r1, c1)
        for r in range(r1, r2 + 1):
            for c in range(c1, c2 + 1):
                if (r, c) != (r1, c1):
                    out[(r, c)] = anchor
                    count += 1
                    if count > limit:
                        return out
    return out


# ---------------------------------------------------------------- header / table detection


def detect_table(grid: list[list[Any]], merged: list | None = None) -> TableSelection:
    """Heuristically locate the header row and the column bounds of the main data table,
    skipping title banners, blank rows and leading empty columns."""
    merged = merged or []
    rows = [[c for c in r] for r in grid]
    if not rows:
        return TableSelection()
    widths = [sum(1 for c in r if _nonempty(c)) for r in rows]
    maxw = max(widths) if widths else 0
    if maxw == 0:
        return TableSelection()

    best: int | None = None
    best_score = -1.0
    for r, row in enumerate(rows[:30]):
        w = widths[r]
        if w < max(1, 0.5 * maxw) or (maxw >= 2 and w < 2):
            continue
        cells = [c for c in row if _nonempty(c)]
        text_frac = sum(1 for c in cells if _is_texty(c)) / len(cells)
        uniq = len({str(c).strip().lower() for c in cells}) / len(cells)
        below = rows[r + 1 : r + 6]
        below_w = [sum(1 for c in br if _nonempty(c)) for br in below]
        cont = (sum(1 for bw in below_w if bw >= 0.5 * w) / len(below)) if below else 0.0
        below_cells = [c for br in below for c in br if _nonempty(c)]
        below_num = (sum(1 for c in below_cells if not _is_texty(c)) / len(below_cells)) if below_cells else 0
        score = text_frac * 2 + uniq + cont + below_num * 0.5 + (w / maxw)
        if text_frac >= 0.6 and score > best_score + 0.25:
            best, best_score = r, score
            if text_frac >= 0.9 and cont >= 0.6 and w >= 0.8 * maxw:
                break
    has_header = best is not None
    hr = best if best is not None else next(i for i, w in enumerate(widths) if w > 0)

    # Column bounds from header row and a few data rows
    probe = rows[hr : hr + 10]
    cols = [c for row in probe for c, v in enumerate(row) if _nonempty(v)]
    first_col, last_col = (min(cols), max(cols)) if cols else (0, 0)

    header_rows = 1
    if has_header and hr + 1 < len(rows):
        # Two-row header: header row has horizontally merged group labels and the next row is text
        spans = [m for m in merged if m[0][0] == hr and m[1][1] > m[0][1]]
        nxt = rows[hr + 1]
        nxt_cells = [c for c in nxt[first_col : last_col + 1] if _nonempty(c)]
        if spans and nxt_cells and all(_is_texty(c) for c in nxt_cells) and len(nxt_cells) >= 0.6 * (
            last_col - first_col + 1
        ):
            header_rows = 2
    return TableSelection(
        header_row=hr if has_header else -1,
        header_rows=header_rows if has_header else 0,
        first_col=first_col,
        last_col=last_col,
    )


def build_column_names(header_cells: list[list[Any]], ncols: int) -> list[str]:
    names: list[str] = []
    for c in range(ncols):
        parts: list[str] = []
        for hrow in header_cells:
            v = hrow[c] if c < len(hrow) else None
            t = cell_to_text(v)
            if t and t.strip() and (not parts or parts[-1] != t.strip()):
                parts.append(t.strip())
        name = re.sub(r"\s+", " ", " ".join(parts)).strip()[:120]
        names.append(name or f"Column {c + 1}")
    seen: dict[str, int] = {}
    out = []
    for n in names:
        key = n.lower()
        if key in seen or key.startswith("__"):
            seen[key] = seen.get(key, 1) + 1
            n = f"{n} ({seen[key]})".lstrip("_")
        else:
            seen[key] = 1
        out.append(n)
    return out


# ---------------------------------------------------------------- CSV helpers


def normalize_csv(path: str) -> tuple[str, dict[str, Any]]:
    """Detect encoding & delimiter; transcode to UTF-8 if needed. Returns (path, meta)."""
    with open(path, "rb") as fh:
        head = fh.read(1024 * 1024)
    encoding = "utf-8"
    if head.startswith(codecs.BOM_UTF8):
        encoding = "utf-8-sig"
    elif head.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        encoding = "utf-16"
    else:
        dec = codecs.getincrementaldecoder("utf-8")()
        try:
            dec.decode(head, final=False)
        except UnicodeDecodeError:
            encoding = "cp1252"
            try:
                head.decode("cp1252")
            except UnicodeDecodeError:
                encoding = "latin-1"
    out_path = path
    if encoding != "utf-8":
        fd, out_path = tempfile.mkstemp(suffix=".csv")
        os.close(fd)
        with open(path, encoding=encoding, errors="replace", newline="") as src, open(
            out_path, "w", encoding="utf-8", newline=""
        ) as dst:
            for block in iter(lambda: src.read(1024 * 1024), ""):
                dst.write(block)
    with open(out_path, encoding="utf-8", errors="replace", newline="") as fh:
        sample = fh.read(65536)
    delimiter = ","
    try:
        delimiter = csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
    except csv.Error:
        counts = {d: sample.count(d) for d in ",;\t|"}
        delimiter = max(counts, key=lambda k: counts[k]) if any(counts.values()) else ","
    return out_path, {"encoding": encoding, "delimiter": delimiter}


def _csv_rows(path: str, delimiter: str) -> Iterator[list[str]]:
    csv.field_size_limit(10 * 1024 * 1024)
    with open(path, encoding="utf-8", errors="replace", newline="") as fh:
        yield from csv.reader(fh, delimiter=delimiter)


# ---------------------------------------------------------------- inspection


def inspect_file(path: str, kind: str) -> dict[str, Any]:
    if kind == "csv":
        norm, meta = normalize_csv(path)
        try:
            grid = []
            for i, row in enumerate(_csv_rows(norm, meta["delimiter"])):
                grid.append(row[:PREVIEW_COLS])
                if i + 1 >= PREVIEW_ROWS:
                    break
        finally:
            if norm != path:
                os.unlink(norm)
        if not grid:
            raise ParseError("The CSV file is empty.")
        sel = detect_table(grid)
        return {
            "kind": "csv",
            "csv": meta,
            "sheets": [_sheet_summary("Sheet1", grid, sel, None, None, [])],
        }
    wb = _open_workbook(path)
    sheets = []
    for meta in wb.sheets_metadata:
        name = meta.name
        typ = str(getattr(meta, "typ", ""))
        if "WorkSheet" not in typ:
            continue
        try:
            sheet = wb.get_sheet_by_name(name)
            grid = sheet.to_python(skip_empty_area=False, nrows=PREVIEW_ROWS)
            grid = [r[:PREVIEW_COLS] for r in grid]
            merged = [((a[0], a[1]), (b[0], b[1])) for a, b in (sheet.merged_cell_ranges or [])]
            fill = merged_fill_map(merged, lambda r, c, g=grid: g[r][c] if r < len(g) and c < len(g[r]) else None)
            hdr_grid = [[fill.get((r, c), v) if r < PREVIEW_ROWS else v for c, v in enumerate(row)]
                        for r, row in enumerate(grid)]
            sel = detect_table(_fill_header_only(grid, merged), merged)
            sheets.append(_sheet_summary(name, hdr_grid, sel, sheet.total_height, sheet.total_width, merged))
        except Exception as e:  # noqa: BLE001
            sheets.append({"name": name, "error": f"Sheet could not be read: {type(e).__name__}", "empty": True})
    if not sheets:
        raise ParseError("The workbook contains no worksheets.")
    return {"kind": "xlsx", "sheets": sheets, "hidden": [m.name for m in wb.sheets_metadata
                                                          if "Visible" not in str(getattr(m, "visible", "Visible"))]}


def _fill_header_only(grid: list[list[Any]], merged: list) -> list[list[Any]]:
    """For detection, horizontally-merged title banners must NOT be expanded (they would look
    like a wide header row); only vertical merges are filled."""
    g = [list(r) for r in grid]
    for (r1, c1), (r2, c2) in merged:
        if r2 > r1 and c1 == c2 and r1 < len(g):
            for r in range(r1 + 1, min(r2 + 1, len(g))):
                if c1 < len(g[r]):
                    g[r][c1] = g[r1][c1] if c1 < len(g[r1]) else None
    return g


def _sheet_summary(name, grid, sel: TableSelection, total_h, total_w, merged) -> dict[str, Any]:
    ncols = (sel.last_col or 0) - sel.first_col + 1
    if sel.header_row >= 0:
        hdr = [row[sel.first_col : (sel.last_col or 0) + 1] for row in grid[sel.header_row : sel.header_row + sel.header_rows]]
        columns = build_column_names(hdr, ncols)
    else:
        columns = [f"Column {i + 1}" for i in range(ncols)]
    start = sel.header_row + max(sel.header_rows, 0) if sel.header_row >= 0 else 0
    subtotal_rows = [
        i for i in range(start, len(grid))
        if any(isinstance(v, str) and SUBTOTAL_RE.match(v) for v in grid[i][sel.first_col : (sel.last_col or 0) + 1])
    ]
    return {
        "name": name,
        "rows": total_h if total_h is not None else None,
        "cols": total_w if total_w is not None else None,
        "preview": [[cell_to_text(v) for v in row] for row in grid],
        "merged": [[a[0], a[1], b[0], b[1]] for a, b in merged[:200]],
        "detected": sel.to_dict(),
        "columns": columns,
        "subtotal_rows": subtotal_rows,
        "empty": not any(any(_nonempty(v) for v in row) for row in grid),
    }


def _open_workbook(path: str):
    from python_calamine import CalamineWorkbook

    try:
        return CalamineWorkbook.from_path(path)
    except Exception as e:  # noqa: BLE001
        msg = str(e).lower()
        if "password" in msg or "encrypt" in msg:
            raise UnsafeFileError("This workbook is password-protected. Remove the password and upload again.") from e
        raise ParseError("The workbook could not be read; it may be corrupted. Re-export it from Excel.") from e


# ---------------------------------------------------------------- extraction


@dataclass
class ExtractResult:
    columns: list[str]
    row_count: int
    subtotal_rows_removed: int
    empty_rows_removed: int


def _rows_from_sheet(path: str, sheet_name: str) -> tuple[Iterator[list[Any]], list, int, int]:
    wb = _open_workbook(path)
    try:
        sheet = wb.get_sheet_by_name(sheet_name)
    except Exception as e:  # noqa: BLE001
        raise ParseError(f"Sheet '{sheet_name}' was not found in the workbook.") from e
    merged = [((a[0], a[1]), (b[0], b[1])) for a, b in (sheet.merged_cell_ranges or [])]
    start_r, start_c = sheet.start if sheet.start else (0, 0)

    def gen() -> Iterator[list[Any]]:
        # emit absolute-indexed rows (pad leading empty rows/cols)
        for _ in range(start_r):
            yield []
        for row in sheet.iter_rows():
            yield ([None] * start_c) + list(row) if start_c else list(row)

    return gen(), merged, start_r, start_c


def extract_table(
    path: str,
    kind: str,
    sheet_name: str | None,
    sel: TableSelection,
    out_parquet: str,
    max_rows: int,
    max_cols: int,
    csv_meta: dict[str, Any] | None = None,
    extra_constant: tuple[str, str] | None = None,
) -> ExtractResult:
    """Stream the selected table into a plain Parquet file of text columns plus ``__row``
    (source row number, 1-based like Excel). The caller re-encrypts it."""
    norm = path
    merged: list = []
    if kind == "csv":
        norm, meta = normalize_csv(path)
        delimiter = (csv_meta or meta).get("delimiter", meta["delimiter"])
        rows_iter: Iterator[list[Any]] = _csv_rows(norm, delimiter)
    else:
        rows_iter, merged, _, _ = _rows_from_sheet(path, sheet_name or "")

    # Merged cells: vertical merges in data are filled down; header merges are expanded.
    merged_anchor: dict[tuple[int, int], tuple[int, int]] = {}
    for (r1, c1), (r2, c2) in merged[:20000]:
        for r in range(r1, min(r2, r1 + 5000) + 1):
            for c in range(c1, c2 + 1):
                if (r, c) != (r1, c1):
                    merged_anchor[(r, c)] = (r1, c1)
    anchor_values: dict[tuple[int, int], Any] = {}
    anchors = set(merged_anchor.values())

    writer: pq.ParquetWriter | None = None
    columns: list[str] = []
    ncols = 0
    batch: list[list[str | None]] = []
    rownums: list[int] = []
    count = 0
    subtotals = 0
    empties = 0
    header_cells: list[list[Any]] = []
    hdr_end = sel.header_row + sel.header_rows - 1 if sel.header_row >= 0 else -1
    try:
        for r, raw in enumerate(rows_iter):
            if sel.last_row is not None and r > sel.last_row:
                break
            if anchors:
                for c, v in enumerate(raw):
                    if (r, c) in anchors:
                        anchor_values[(r, c)] = v
            if r < sel.header_row:
                continue
            last = sel.last_col if sel.last_col is not None else max(len(raw) - 1, sel.first_col)
            row = list(raw[sel.first_col : last + 1])
            if len(row) < last - sel.first_col + 1:
                row += [None] * (last - sel.first_col + 1 - len(row))
            if merged_anchor:
                for i in range(len(row)):
                    a = merged_anchor.get((r, sel.first_col + i))
                    if a is not None and (row[i] is None or row[i] == ""):
                        row[i] = anchor_values.get(a)
            if r <= hdr_end:
                header_cells.append(row)
                if r == hdr_end:
                    columns = build_column_names(header_cells, len(row))
                    ncols = len(columns)
                    if ncols > max_cols:
                        raise ParseError(f"The table has {ncols} columns; the limit is {max_cols}.")
                continue
            if not columns:
                ncols = len(row)
                if ncols > max_cols:
                    raise ParseError(f"The table has {ncols} columns; the limit is {max_cols}.")
                columns = [f"Column {i + 1}" for i in range(ncols)]
            texts = [cell_to_text(v) for v in row[:ncols]]
            if len(texts) < ncols:
                texts += [None] * (ncols - len(texts))
            if all(t is None or t.strip() == "" for t in texts):
                empties += 1
                continue
            if sel.skip_subtotals and any(t and SUBTOTAL_RE.match(t) for t in texts[:3]):
                subtotals += 1
                continue
            batch.append(texts)
            rownums.append(r + 1)
            count += 1
            if count > max_rows:
                raise ParseError(f"The table has more than {max_rows:,} rows, which exceeds the limit.")
            if len(batch) >= BATCH_ROWS:
                writer = _flush(writer, out_parquet, columns, batch, rownums, extra_constant)
                batch, rownums = [], []
        if not columns:
            raise ParseError("No data was found in the selected range.")
        if batch or writer is None:
            writer = _flush(writer, out_parquet, columns, batch, rownums, extra_constant)
    finally:
        if writer is not None:
            writer.close()
        if norm != path and os.path.exists(norm):
            os.unlink(norm)
    if count == 0:
        raise ParseError("The selected range contains a header but no data rows.")
    if extra_constant:
        columns = columns + [extra_constant[0]]
    return ExtractResult(columns=columns, row_count=count, subtotal_rows_removed=subtotals, empty_rows_removed=empties)


def _flush(writer, out_path, columns, batch, rownums, extra_constant):
    arrays = [pa.array([row[i] for row in batch], type=pa.string()) for i in range(len(columns))]
    names = list(columns)
    if extra_constant:
        arrays.append(pa.array([extra_constant[1]] * len(batch), type=pa.string()))
        names.append(extra_constant[0])
    arrays.append(pa.array(rownums, type=pa.int64()))
    names.append("__row")
    table = pa.Table.from_arrays(arrays, names=names)
    if writer is None:
        writer = pq.ParquetWriter(out_path, table.schema, compression="zstd")
    writer.write_table(table)
    return writer


def sheet_grid_preview(path: str, kind: str, sheet_name: str | None, rows: int = 60) -> list[list[str | None]]:
    if kind == "csv":
        norm, meta = normalize_csv(path)
        try:
            grid = []
            for i, row in enumerate(_csv_rows(norm, meta["delimiter"])):
                grid.append([cell_to_text(v) for v in row[:PREVIEW_COLS]])
                if i + 1 >= rows:
                    break
            return grid
        finally:
            if norm != path:
                os.unlink(norm)
    wb = _open_workbook(path)
    names = list(wb.sheet_names)
    if sheet_name is None and names:
        sheet_name = names[0]
    if sheet_name not in names:
        raise ParseError(f"Sheet '{sheet_name}' was not found in this workbook.")
    sheet = wb.get_sheet_by_name(sheet_name)
    return [[cell_to_text(v) for v in r[:PREVIEW_COLS]] for r in sheet.to_python(skip_empty_area=False, nrows=rows)]


__all__ = [
    "ExtractResult", "ParseError", "TableSelection", "detect_table", "extract_table", "inspect_file",
    "sheet_grid_preview", "build_column_names", "cell_to_text", "normalize_csv",
]

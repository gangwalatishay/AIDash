import codecs
import csv
import datetime as dt
import os
import zipfile

import pytest

from app.engine.analytics.duck import execute, parquet_source
from app.engine.ingest import pipeline
from app.engine.ingest.cleaning import RecipeError, compile_recipe, resolve
from app.engine.ingest.filesafety import UnsafeFileError, check_and_sanitize_xlsx, detect_kind
from app.engine.ingest.reader import (
    ParseError,
    TableSelection,
    build_column_names,
    cell_to_text,
    detect_table,
    extract_table,
    inspect_file,
)
from tests.conftest import FIXTURES

pytestmark = pytest.mark.nodb
ORG = "22222222-2222-2222-2222-222222222222"


def stage(tmp_path, path, kind, sheet=None, sel=None, csv_meta=None):
    out = str(tmp_path / "staging.parquet")
    ins = inspect_file(path, kind)
    s = ins["sheets"][0] if sheet is None else next(x for x in ins["sheets"] if x["name"] == sheet)
    res = pipeline.build_staging(path, kind, [sheet], sel or s["detected"], out, ORG, 1_000_000, 500, csv_meta or ins.get("csv"))
    return out, res


def typed(tmp_path, staging, cols, rows, recipe=None):
    schema = pipeline.infer(staging, cols, ORG, rows)
    out = str(tmp_path / "typed.parquet")
    final, n = pipeline.build_typed(staging, schema, recipe or [{"op": "trim", "columns": "*"}], out, ORG)
    return out, final, n, schema


# ---------------------------------------------------------------- reader


def test_cell_to_text():
    assert cell_to_text(3.0) == "3"
    assert cell_to_text(3.25) == "3.25"
    assert cell_to_text(True) == "TRUE"
    assert cell_to_text(dt.datetime(2024, 1, 2)) == "2024-01-02"
    assert cell_to_text(dt.datetime(2024, 1, 2, 3, 4, 5)) == "2024-01-02 03:04:05"
    assert cell_to_text("") is None
    assert cell_to_text(float("nan")) is None


def test_detect_offset_header_with_banner():
    grid = [["Company report", "", "", ""], ["", "", "", ""], ["", "", "", ""],
            ["", "Date", "Region", "Revenue"], ["", "2024-01-01", "West", 10], ["", "2024-01-02", "East", 12]]
    sel = detect_table(grid)
    assert sel.header_row == 3 and sel.first_col == 1 and sel.last_col == 3


def test_detect_no_header():
    sel = detect_table([[1, 2, 3], [4, 5, 6], [7, 8, 9]])
    assert sel.header_row == -1


def test_build_column_names_dedupes_and_fills():
    assert build_column_names([["A", "", "A", "__x"]], 4) == ["A", "Column 2", "A (2)", "__x (2)"] or \
        build_column_names([["A", "", "A"]], 3) == ["A", "Column 2", "A (2)"]
    assert build_column_names([["Q1", "Q1"], ["Jan", "Feb"]], 2) == ["Q1 Jan", "Q1 Feb"]


def test_xlsx_inspection_and_extraction(tmp_path):
    path = os.path.join(FIXTURES, "Q3_Sales_Report.xlsx")
    ins = inspect_file(path, "xlsx")
    names = [s["name"] for s in ins["sheets"]]
    assert names == ["Q3 Sales", "Targets", "Inventory"]
    sales = ins["sheets"][0]
    assert sales["detected"]["header_row"] == 3  # banner rows skipped
    assert sales["columns"][:3] == ["Order ID", "Order Date", "Region"]
    inv = ins["sheets"][2]
    assert inv["subtotal_rows"]  # subtotal rows detected
    staging, res = stage(tmp_path, path, "xlsx", "Q3 Sales")
    assert res.extraction["rows"] == 2000
    assert res.extraction["empty_rows_removed"] == 3


def test_merged_cells_filled_and_subtotals_skipped(tmp_path):
    path = os.path.join(FIXTURES, "Q3_Sales_Report.xlsx")
    sel = {"header_row": 0, "header_rows": 1, "first_col": 0, "last_col": 5, "skip_subtotals": True}
    staging, res = stage(tmp_path, path, "xlsx", "Inventory", sel=sel)
    assert res.extraction["subtotal_rows_removed"] == 2
    rows = execute(f'SELECT "Category", count(*) FROM {parquet_source(staging, ORG)} GROUP BY 1 ORDER BY 1', org_id=ORG).rows
    assert rows == [("Furniture", 6), ("Technology", 6)]  # vertical merges filled down


def test_multi_sheet_combine(tmp_path):
    path = os.path.join(FIXTURES, "Q3_Sales_Report.xlsx")
    out = str(tmp_path / "c.parquet")
    ins = inspect_file(path, "xlsx")
    sel = {"per_sheet": {s["name"]: s["detected"] for s in ins["sheets"]}}
    res = pipeline.build_staging(path, "xlsx", ["Targets", "Q3 Sales"], sel, out, ORG, 10**6, 500)
    cols = res.columns
    assert "Sheet" in cols and "Target Revenue" in cols and "Revenue" in cols
    assert res.extraction["rows"] == 2020


def test_xls_legacy(tmp_path):
    path = os.path.join(FIXTURES, "employees.xls")
    staging, res = stage(tmp_path, path, "xls", "Employees")
    out, final, n, schema = typed(tmp_path, staging, res.columns, res.extraction["rows"])
    types = {c["name"]: c["type"] for c in final}
    assert n == 300
    assert types["Hire Date"] == "date" and types["Salary"] == "currency" and types["Department"] == "category"


def test_csv_messy_inference(tmp_path):
    path = os.path.join(FIXTURES, "sales_messy.csv")
    staging, res = stage(tmp_path, path, "csv")
    out, final, n, schema = typed(tmp_path, staging, res.columns, res.extraction["rows"])
    t = {c["name"]: c for c in final}
    assert t["Order Date"]["type"] == "date" and t["Order Date"]["format"] == "%m/%d/%Y"
    assert t["Revenue"]["type"] == "currency"
    assert t["Discount"]["type"] == "percentage"
    assert t["Units"]["type"] == "integer"
    assert t["Order ID"]["type"] == "identifier"
    assert t["Country"]["type"] == "geo_country"
    r = execute(f'SELECT max("Discount"), min("Revenue") > 0 FROM {parquet_source(out, ORG)}', org_id=ORG).rows[0]
    assert r[0] == pytest.approx(0.2) and r[1] is True  # "20%" -> 0.2, "$1,234.50" -> 1234.5
    prof = pipeline.profile(out, staging, final, ORG, res.extraction)
    kinds = {i["kind"] for i in prof["issues"]}
    assert {"missing", "invalid", "duplicates", "inconsistent"} <= kinds
    units = next(c for c in prof["columns"] if c["name"] == "Units")
    assert units["invalid_count"] > 0 and "N/A" in units["invalid_examples"]


def test_csv_encodings_and_delimiters(tmp_path):
    p = tmp_path / "latin.csv"
    with open(p, "w", encoding="cp1252", newline="") as fh:
        w = csv.writer(fh, delimiter=";")
        w.writerow(["Café", "Montant"])
        w.writerow(["Crème", "1.234,50"])
        w.writerow(["Thé", "2.000,00"])
    staging, res = stage(tmp_path, str(p), "csv")
    assert res.columns == ["Café", "Montant"]
    out, final, n, _ = typed(tmp_path, staging, res.columns, 2)
    m = next(c for c in final if c["name"] == "Montant")
    assert m["decimal_comma"] is True
    v = execute(f'SELECT sum("Montant") FROM {parquet_source(out, ORG)}', org_id=ORG).rows[0][0]
    assert v == pytest.approx(3234.5)
    p16 = tmp_path / "u16.csv"
    p16.write_bytes(codecs.BOM_UTF16_LE + "a,b\n1,2\n".encode("utf-16-le"))
    staging, res = stage(tmp_path, str(p16), "csv")
    assert res.columns == ["a", "b"]


def test_limits_enforced(tmp_path):
    p = tmp_path / "wide.csv"
    p.write_text(",".join(f"c{i}" for i in range(20)) + "\n" + ",".join("1" for _ in range(20)) + "\n")
    with pytest.raises(ParseError):
        extract_table(str(p), "csv", None, TableSelection(), str(tmp_path / "o.parquet"), 100, 10)
    p2 = tmp_path / "long.csv"
    p2.write_text("a\n" + "\n".join(str(i) for i in range(50)) + "\n")
    with pytest.raises(ParseError):
        extract_table(str(p2), "csv", None, TableSelection(), str(tmp_path / "o2.parquet"), 10, 10)


def test_header_only_file_rejected(tmp_path):
    p = tmp_path / "h.csv"
    p.write_text("a,b\n")
    with pytest.raises(ParseError):
        extract_table(str(p), "csv", None, TableSelection(), str(tmp_path / "o.parquet"), 100, 10)


# ---------------------------------------------------------------- cleaning recipe


def test_recipe_steps(tmp_path):
    path = os.path.join(FIXTURES, "sales_messy.csv")
    staging, res = stage(tmp_path, path, "csv")
    schema = pipeline.infer(staging, res.columns, ORG, res.extraction["rows"])
    recipe = [
        {"op": "trim", "columns": "*"},
        {"op": "change_case", "column": "Region", "mode": "title"},
        {"op": "rename", "column": "Revenue", "to": "Sales"},
        {"op": "fill_nulls", "column": "Cost", "strategy": "zero"},
        {"op": "drop_invalid", "column": "Units"},
        {"op": "remove_duplicates"},
        {"op": "drop_column", "column": "Discount"},
        {"op": "cast", "column": "Units", "to": "float"},
        {"op": "replace", "column": "Channel", "find": "Partner", "replace": "Reseller"},
        {"op": "filter_rows", "column": "Sales", "operator": "gt", "value": "0"},
    ]
    out = str(tmp_path / "t.parquet")
    final, n = pipeline.build_typed(staging, schema, recipe, out, ORG)
    names = [c["name"] for c in final]
    assert "Sales" in names and "Revenue" not in names and "Discount" not in names
    src = parquet_source(out, ORG)
    regions = {r[0] for r in execute(f'SELECT DISTINCT "Region" FROM {src}', org_id=ORG).rows}
    assert regions == {"West", "East", "North", "South", "Central"}
    assert execute(f'SELECT count(*) FROM {src} WHERE "Cost" IS NULL', org_id=ORG).rows[0][0] == 0
    assert execute(f'SELECT count(*) FROM {src} WHERE "Channel" = \'Partner\'', org_id=ORG).rows[0][0] == 0
    # 2021 raw rows: 38 source rows have Units='N/A' (row 0 is also duplicated -> 39 invalid rows dropped),
    # then the 20 remaining duplicate rows are removed.
    assert n == 2021 - 39 - 20
    prev = pipeline.recipe_preview(staging, schema, recipe, ORG, 10)
    assert prev["row_count"] == n and len(prev["rows"]) == 10
    assert any(e["delta"] < 0 for e in prev["effects"])
    # original staging untouched
    assert execute(f"SELECT count(*) FROM {parquet_source(staging, ORG)}", org_id=ORG).rows[0][0] == 2021


def test_recipe_fill_strategies(tmp_path):
    p = tmp_path / "f.csv"
    p.write_text("d,v,c\n2024-01-01,1,a\n2024-01-02,,\n2024-01-03,3,a\n2024-01-04,,b\n")
    staging, res = stage(tmp_path, str(p), "csv")
    schema = pipeline.infer(staging, res.columns, ORG, 4)
    for strat, expected in [("mean", [1, 2, 3, 2]), ("forward", [1, 1, 3, 3]), ("backward", [1, 3, 3, None]),
                            ("median", [1, 2, 3, 2]), ("value", [1, 9, 3, 9])]:
        out = str(tmp_path / f"{strat}.parquet")
        pipeline.build_typed(staging, schema, [{"op": "fill_nulls", "column": "v", "strategy": strat, "value": "9"}], out, ORG)
        vals = [r[0] for r in execute(f'SELECT "v" FROM {parquet_source(out, ORG)} ORDER BY __row', org_id=ORG).rows]
        assert vals == expected, strat
    out = str(tmp_path / "mode.parquet")
    pipeline.build_typed(staging, schema, [{"op": "fill_nulls", "column": "c", "strategy": "mode"}], out, ORG)
    assert [r[0] for r in execute(f'SELECT "c" FROM {parquet_source(out, ORG)} ORDER BY __row', org_id=ORG).rows] == ["a", "a", "a", "b"]


def test_recipe_validation():
    schema = [{"name": "A", "source_name": "A", "type": "integer", "storage": "BIGINT"}]
    with pytest.raises(RecipeError):
        resolve(schema, [{"op": "rename", "column": "Z", "to": "Y"}])
    with pytest.raises(RecipeError):
        resolve(schema, [{"op": "explode"}])
    with pytest.raises(RecipeError):
        resolve(schema, [{"op": "cast", "column": "A", "to": "blob"}])
    final, steps = resolve(schema, [{"op": "rename", "column": "A", "to": "B"}, {"op": "fill_nulls", "column": "B", "strategy": "zero"}])
    assert final[0]["name"] == "B" and steps[1]["column"] == "A"
    c = compile_recipe("tbl", schema, [{"op": "rename", "column": "A", "to": 'B"; DROP'}])
    assert '"B""; DROP"' in c.sql


# ---------------------------------------------------------------- file safety


def _xlsx(tmp_path, name="a.xlsx", extra=None, ct=b"<Types/>"):
    p = tmp_path / name
    with zipfile.ZipFile(p, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", ct)
        z.writestr("xl/workbook.xml", "<workbook/>")
        for k, v in (extra or {}).items():
            z.writestr(k, v)
    return str(p)


def test_detect_kind_rejects_mismatch(tmp_path):
    p = _xlsx(tmp_path)
    with pytest.raises(UnsafeFileError):
        detect_kind(p, "data.csv")
    exe = tmp_path / "x.xlsx"
    exe.write_bytes(b"MZ\x90\x00" + b"\x00" * 100)
    with pytest.raises(UnsafeFileError):
        detect_kind(str(exe), "x.xlsx")
    ole = tmp_path / "enc.xlsx"
    ole.write_bytes(bytes.fromhex("D0CF11E0A1B11AE1") + b"\x00" * 512)
    with pytest.raises(UnsafeFileError, match="password"):
        detect_kind(str(ole), "enc.xlsx")
    b = tmp_path / "bin.csv"
    b.write_bytes(b"a,b\x00\x01")
    with pytest.raises(UnsafeFileError):
        detect_kind(str(b), "bin.csv")
    with pytest.raises(UnsafeFileError):
        detect_kind(str(b), "evil.exe")


def test_macros_stripped(tmp_path):
    p = _xlsx(tmp_path, extra={"xl/vbaProject.bin": b"\x00VBA", "xl/_rels/workbook.xml.rels":
                               '<Relationships><Relationship Id="r9" Target="vbaProject.bin"/><Relationship Id="r1" Target="worksheets/sheet1.xml"/></Relationships>'},
              ct=b"<Types>application/vnd.ms-excel.sheet.macroEnabled.main+xml</Types>")
    rep = check_and_sanitize_xlsx(p)
    assert rep.removed_parts == ["xl/vbaProject.bin"]
    with zipfile.ZipFile(p) as z:
        assert "xl/vbaProject.bin" not in z.namelist()
        rels = z.read("xl/_rels/workbook.xml.rels")
        assert b"vbaProject" not in rels and b"sheet1" in rels
        assert b"macroEnabled" not in z.read("[Content_Types].xml")


def test_xxe_rejected(tmp_path):
    p = _xlsx(tmp_path, extra={"xl/sharedStrings.xml": '<?xml version="1.0"?><!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]><sst>&e;</sst>'})
    with pytest.raises(UnsafeFileError, match="DTD"):
        check_and_sanitize_xlsx(p)


def test_zip_bomb_rejected(tmp_path):
    p = _xlsx(tmp_path, extra={"xl/worksheets/sheet1.xml": b"0" * (60 * 1024 * 1024)})
    with pytest.raises(UnsafeFileError, match="zip bomb"):
        check_and_sanitize_xlsx(p)


def test_path_traversal_rejected(tmp_path):
    p = _xlsx(tmp_path, extra={"../evil.xml": "<x/>"})
    with pytest.raises(UnsafeFileError):
        check_and_sanitize_xlsx(p)


def test_corrupt_zip(tmp_path):
    p = tmp_path / "c.xlsx"
    p.write_bytes(b"PK\x03\x04garbage")
    with pytest.raises(UnsafeFileError):
        check_and_sanitize_xlsx(str(p))


def test_unpivot_crosstab(tmp_path):
    """A pivoted crosstab (Product x months) becomes long data that charts and time series can use."""
    path = tmp_path / "crosstab.csv"
    path.write_text(
        "Product,Region,Jan 2024,Feb 2024,Mar 2024\n"
        "Widget,West,\"$1,200\",$900,\n"  # blank Mar cell -> skipped
        "Gadget,East,$300,$450,$600\n"
        "Total,,\"$1,500\",\"$1,350\",$600\n"
    )
    staging, res = stage(tmp_path, str(path), "csv")
    schema = pipeline.infer(staging, res.columns, ORG, res.extraction["rows"])
    recipe = [
        {"op": "trim", "columns": "*"},
        {"op": "remove_subtotals", "column": "Product"},
        {"op": "unpivot", "columns": ["Jan 2024", "Feb 2024", "Mar 2024"], "names_to": "Month", "values_to": "Sales"},
        {"op": "cast", "column": "Month", "to": "date"},
        {"op": "filter_rows", "column": "Sales", "operator": "gt", "value": "0"},
    ]
    out = str(tmp_path / "t.parquet")
    final, n = pipeline.build_typed(staging, schema, recipe, out, ORG)
    by = {c["name"]: c for c in final}
    assert set(by) == {"Product", "Region", "Month", "Sales"}
    assert by["Sales"]["type"] == "currency" and by["Month"]["type"] == "date"
    assert n == 5  # 2 products x 3 months, minus the blank cell; Total row removed
    src = parquet_source(out, ORG)
    rows = execute(f'SELECT "Product", CAST("Month" AS VARCHAR), "Sales" FROM {src} ORDER BY 1, 2', org_id=ORG).rows
    assert rows[0][0] == "Gadget" and rows[0][1] == "2024-01-01" and float(rows[0][2]) == 300
    assert float(rows[-1][2]) == 900  # Widget Feb
    assert execute(f"SELECT count(DISTINCT __row) FROM {src}", org_id=ORG).rows[0][0] == n
    prev = pipeline.recipe_preview(staging, schema, recipe, ORG, 10)
    assert prev["row_count"] == n and any("Unpivot" in e["step"] for e in prev["effects"])


def test_unpivot_validation():
    from app.engine.ingest.cleaning import RecipeError, validate_step

    cols = {"Product", "Jan", "Feb"}
    with pytest.raises(RecipeError, match="at least two"):
        validate_step({"op": "unpivot", "columns": ["Jan"], "names_to": "M", "values_to": "V"}, cols)
    with pytest.raises(RecipeError, match="identifier"):
        validate_step({"op": "unpivot", "columns": ["Product", "Jan", "Feb"], "names_to": "M", "values_to": "V"}, cols)
    with pytest.raises(RecipeError, match="already exists"):
        validate_step({"op": "unpivot", "columns": ["Jan", "Feb"], "names_to": "Product", "values_to": "V"}, cols)
    with pytest.raises(RecipeError, match="different names"):
        validate_step({"op": "unpivot", "columns": ["Jan", "Feb"], "names_to": "M", "values_to": "M"}, cols)


def test_profile_flags_crosstab_and_unpivot_clears_it(tmp_path):
    path = tmp_path / "ct.csv"
    path.write_text("Product,Jan 2024,Feb 2024,Mar 2024\nWidget,10,20,30\nGadget,5,6,7\n")
    staging, res = stage(tmp_path, str(path), "csv")
    schema = pipeline.infer(staging, res.columns, ORG, res.extraction["rows"])
    out = str(tmp_path / "wide.parquet")
    final, _ = pipeline.build_typed(staging, schema, [], out, ORG)
    prof = pipeline.profile(out, staging, final, ORG, res.extraction)
    ct = [i for i in prof["issues"] if i["kind"] == "crosstab"]
    assert ct and ct[0]["columns"] == ["Jan 2024", "Feb 2024", "Mar 2024"]
    long_out = str(tmp_path / "long.parquet")
    step = {"op": "unpivot", "columns": ct[0]["columns"], "names_to": "Month", "values_to": "Units"}
    final2, n = pipeline.build_typed(staging, schema, [step], long_out, ORG)
    assert n == 6
    prof2 = pipeline.profile(long_out, staging, final2, ORG, res.extraction)
    assert not any(i["kind"] == "crosstab" for i in prof2["issues"])

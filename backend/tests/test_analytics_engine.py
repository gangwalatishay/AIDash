import os

import pytest

from app.engine.analytics import query as q
from app.engine.analytics.duck import QueryTimeout, execute, parquet_source
from app.engine.autodash.generator import (
    classify,
    detect_domain,
    generate_dashboard,
    pick_granularity,
    suggested_calc_fields,
)
from app.engine.autodash.insights import compute_insights, fmt_num
from app.engine.exports.render import (
    build_pdf,
    build_pptx,
    fmt_value,
    render_widget_png,
    safe_csv_cell,
    to_csv,
)
from app.engine.ingest import pipeline
from app.engine.ingest.reader import inspect_file
from tests.conftest import FIXTURES

pytestmark = pytest.mark.nodb
ORG = "33333333-3333-3333-3333-333333333333"


@pytest.fixture(scope="module")
def sales(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("sales")
    path = os.path.join(FIXTURES, "sales_clean.csv")
    ins = inspect_file(path, "csv")
    st = str(tmp / "s.parquet")
    res = pipeline.build_staging(path, "csv", [None], ins["sheets"][0]["detected"], st, ORG, 10**6, 500, ins["csv"])
    schema = pipeline.infer(st, res.columns, ORG, res.extraction["rows"])
    out = str(tmp / "t.parquet")
    final, n = pipeline.build_typed(st, schema, [], out, ORG)
    prof = pipeline.profile(out, st, final, ORG, res.extraction)
    calcs = [{"name": "Margin", "expression": "SUM([Profit]) / SUM([Revenue])", "kind": "aggregate"},
             {"name": "Big", "expression": "IF([Revenue] > 1000, 'big', 'small')", "kind": "row"}]
    ctx = q.DatasetContext(parquet_source(out, ORG), final, calcs, ORG)
    return {"ctx": ctx, "schema": final, "profile": prof, "path": out}


def total(ctx, where=""):
    return execute(f'SELECT sum("Revenue") FROM {ctx.source_sql} {where}', org_id=ORG).rows[0][0]


def test_all_aggregations(sales):
    ctx = sales["ctx"]
    spec = {"measures": [{"field": "Revenue", "agg": a} for a in ("sum", "avg", "count", "count_distinct", "min", "max", "median")]}
    r = q.run_aggregate(ctx, spec)
    row = r["rows"][0]
    assert row[0] == pytest.approx(total(ctx))
    assert row[2] == 2000 and row[4] <= row[6] <= row[5]


def test_group_sort_limit_and_breakdown(sales):
    ctx = sales["ctx"]
    r = q.run_aggregate(ctx, {"dimensions": [{"field": "Region"}], "measures": [{"field": "Revenue", "agg": "sum"}],
                              "sort": [{"by": "m0", "dir": "desc"}], "limit": 3})
    assert len(r["rows"]) == 3 and r["truncated"] is True
    assert r["rows"][0][1] >= r["rows"][1][1] >= r["rows"][2][1]
    r = q.run_aggregate(ctx, {"dimensions": [{"field": "Order Date", "granularity": "quarter"}],
                              "measures": [{"field": "Revenue"}], "breakdown": {"field": "Product", "limit": 3}})
    series = {row[1] for row in r["rows"]}
    assert "Other" in series and len(series) == 4
    assert sum(row[2] for row in r["rows"]) == pytest.approx(total(ctx))


def test_filters(sales):
    ctx = sales["ctx"]

    def run(filters):
        return q.run_aggregate(ctx, {"measures": [{"field": "Revenue"}], "filters": filters})["rows"][0][0]

    west = run([{"field": "Region", "op": "in", "values": ["West"]}])
    assert west == pytest.approx(total(ctx, "WHERE \"Region\" = 'West'"))
    assert run([{"field": "Region", "op": "not_in", "values": ["West"]}]) == pytest.approx(total(ctx) - west)
    assert run([{"field": "Order Date", "op": "date_range", "value": {"from": "2024-01-01", "to": "2024-12-31"}}]) == pytest.approx(
        total(ctx, "WHERE \"Order Date\" BETWEEN DATE '2024-01-01' AND DATE '2024-12-31'"))
    assert run([{"field": "Units", "op": "between", "value": [5, 8]}]) == pytest.approx(total(ctx, 'WHERE "Units" BETWEEN 5 AND 8'))
    assert run([{"field": "Product", "op": "contains", "value": "tech"}]) == pytest.approx(total(ctx, "WHERE \"Product\" ILIKE '%tech%'"))
    assert run([{"field": "Order Date", "op": "period", "granularity": "month", "value": "2024-11-01"}]) == pytest.approx(
        total(ctx, "WHERE date_trunc('month', \"Order Date\") = DATE '2024-11-01'"))
    assert run([{"field": "Big", "op": "in", "values": ["big"]}]) == pytest.approx(total(ctx, 'WHERE "Revenue" > 1000'))
    assert run([{"field": "Region", "op": "in", "values": ["Atlantis"]}]) is None  # zero-result state
    assert run([{"field": "Order Date", "op": "relative", "value": {"last": 3, "unit": "month", "anchor": "data"}}]) > 0


@pytest.mark.parametrize("spec,msg", [
    ({"measures": [{"field": "Nope"}]}, "Unknown field"),
    ({"measures": [{"field": "Region", "agg": "sum"}]}, "numeric"),
    ({"measures": [{"field": "Revenue", "agg": "variance"}]}, "Unsupported aggregation"),
    ({"dimensions": [{"field": "Region", "granularity": "month"}]}, "date"),
    ({"filters": [{"field": "Revenue", "op": "gt", "value": "abc"}]}, "number"),
    ({"filters": [{"field": "Revenue", "op": "regex", "value": "1"}]}, "operator"),
    ({"dimensions": [{"field": "Region"}], "sort": [{"by": "x; DROP"}]}, "sort"),
    ({"measures": [{"calc": "Ghost"}]}, "Unknown calculated"),
])
def test_spec_errors(sales, spec, msg):
    with pytest.raises(q.SpecError, match=f"(?i){msg}"):
        q.run_aggregate(sales["ctx"], spec)


def test_injection_values_are_bound(sales):
    ctx = sales["ctx"]
    r = q.run_aggregate(ctx, {"measures": [{"agg": "count"}],
                              "filters": [{"field": "Region", "op": "in", "values": ["x') OR 1=1 --"]}]})
    assert r["rows"][0][0] == 0


def test_kpi_comparison_and_calc_metric(sales):
    ctx = sales["ctx"]
    k = q.run_kpi(ctx, {"measures": [{"field": "Revenue"}], "comparison": {"time_field": "Order Date", "granularity": "month"}})
    assert k["value"] == pytest.approx(total(ctx))
    assert k["current_period"].startswith("2024-12") and len(k["series"]) == 24
    assert k["change"] == pytest.approx((k["current"] - k["previous"]) / abs(k["previous"]))
    m = q.run_aggregate(ctx, {"dimensions": [{"field": "Region"}], "measures": [{"calc": "Margin"}]})
    assert all(0 < row[1] < 1 for row in m["rows"])


def test_records_and_values(sales):
    ctx = sales["ctx"]
    r = q.run_records(ctx, [{"field": "Region", "op": "in", "values": ["East"]}], [{"field": "Revenue", "dir": "desc"}], 25, 10)
    assert len(r["rows"]) == 25 and r["total"] > 25
    assert "Big" in r["columns"]
    v = q.field_values(ctx, "Region", "e", None)
    assert {x["value"] for x in v["values"]} >= {"West", "East"}
    rng = q.field_range(ctx, "Units")
    assert rng["min"] == 1 and rng["max"] == 12


def test_timeout():
    with pytest.raises(QueryTimeout):
        execute("SELECT count(*) FROM range(1000000000) a, range(1000) b WHERE a.range * b.range = -1", timeout_s=0.3)


def test_classify_domain_and_generation(sales):
    schema, prof = sales["schema"], sales["profile"]
    cls = classify(schema, prof)
    assert cls.times[0]["name"] == "Order Date"
    assert {"Revenue", "Profit", "Units"} <= {m["name"] for m in cls.measures}
    assert {"Region", "Category"} <= {d["name"] for d in cls.dims}
    assert detect_domain(schema)[0] == "sales"
    assert pick_granularity(prof, "Order Date") == "month"
    calcs = suggested_calc_fields(schema, "sales")
    assert {c["name"] for c in calcs} == {"Profit Margin", "Avg Order Value"}
    gen = generate_dashboard(schema, prof, "Sales", [{**c, "kind": "aggregate"} for c in calcs])
    types = [w["type"] for w in gen["config"]["widgets"]]
    assert types.count("kpi") == 4 and {"line", "bar", "donut", "map", "scatter", "table", "insights"} <= set(types)
    # every generated widget query must execute
    ctx = q.DatasetContext(sales["ctx"].source_sql, schema, [{**c, "kind": "aggregate"} for c in calcs], ORG)
    for w in gen["config"]["widgets"]:
        if w["type"] == "kpi":
            assert q.run_kpi(ctx, w["query"])["value"] is not None
        elif w["type"] != "insights":
            assert q.run_aggregate(ctx, w["query"])["rows"], w["title"]
    for w in gen["config"]["widgets"]:
        L = w["layout"]
        assert 0 <= L["x"] and L["x"] + L["w"] <= 12


@pytest.mark.parametrize("cols,domain", [
    (["Campaign", "Impressions", "Clicks", "Spend", "Conversions"], "marketing"),
    (["Employee", "Department", "Salary", "Hire Date", "Gender"], "hr"),
    (["SKU", "Warehouse", "Stock On Hand", "Reorder Level", "Supplier"], "inventory"),
    (["Deal", "Stage", "Close Date", "Probability", "Owner", "Amount"], "pipeline"),
    (["Account", "Budget", "Actual", "Variance", "Cost Center"], "finance"),
    (["Ticket", "Priority", "Resolution Time", "SLA", "Status"], "operations"),
    (["Foo", "Bar"], "general"),
])
def test_domain_detection(cols, domain):
    assert detect_domain([{"name": c, "type": "text"} for c in cols])[0] == domain


def test_insights_are_grounded(sales):
    ctx = sales["ctx"]
    ins = compute_insights(ctx, sales["profile"])
    kinds = {i["kind"] for i in ins}
    assert {"top_performer", "trend", "anomaly"} <= kinds
    top = next(i for i in ins if i["kind"] == "top_performer" and i["dimension"] == "Region")
    expected = execute(f'SELECT "Region", sum("Revenue") FROM {ctx.source_sql} GROUP BY 1 ORDER BY 2 DESC LIMIT 1', org_id=ORG).rows[0]
    assert top["evidence"]["category"] == expected[0] and top["evidence"]["value"] == pytest.approx(expected[1])
    anomaly = next(i for i in ins if i["kind"] == "anomaly")
    assert "Nov 2024" in anomaly["title"]  # the seeded holiday spike
    empty = compute_insights(ctx, sales["profile"], [{"field": "Region", "op": "in", "values": ["Mars"]}])
    assert empty[0]["kind"] == "empty"


def test_formatting():
    assert fmt_num(1234567, "currency") == "$1.2M"
    assert fmt_num(0.256, "percent") == "25.6%"
    assert fmt_value(1500, {"style": "currency", "currency": "EUR"}) == "€1,500"
    assert fmt_value(-2_500_000, {"style": "number", "compact": True}) == "-2.5M"
    assert fmt_value(0.1234, {"style": "percent", "decimals": 1}) == "12.3%"


def test_csv_injection_neutralized():
    assert safe_csv_cell("=HYPERLINK(\"http://x\")") == "'=HYPERLINK(\"http://x\")"
    for p in ("+1", "-1+1", "@SUM(A1)", "\tcmd", "\rx"):
        assert safe_csv_cell(p).startswith("'")
    assert safe_csv_cell(-5) == -5 and safe_csv_cell("normal") == "normal"
    data = to_csv(["a", "=b"], [["=cmd|' /C calc'!A0", 1], [None, 2.5]]).decode("utf-8-sig")
    assert "'=cmd" in data and "'=b" in data


def test_renderers(sales):
    ctx = sales["ctx"]
    gen = generate_dashboard(sales["schema"], sales["profile"], "Sales", [])
    items = []
    for w in gen["config"]["widgets"]:
        if w["type"] == "kpi":
            r = q.run_kpi(ctx, w["query"])
        elif w["type"] == "insights":
            ins = compute_insights(ctx, sales["profile"])
            items.append({"widget": w, "result": {"lines": [i["text"] for i in ins]}, "insights": ins})
            continue
        else:
            r = q.run_aggregate(ctx, w["query"])
        png = render_widget_png(w, r) if w["type"] != "kpi" else None
        if png:
            assert png[:8] == b"\x89PNG\r\n\x1a\n"
        items.append({"widget": w, "result": r, "png": png})
    pdf = build_pdf("Sales", "All data", items)
    assert pdf[:5] == b"%PDF-" and len(pdf) > 20000
    pptx = build_pptx("Sales", "All data", items)
    assert pptx[:2] == b"PK"
    from io import BytesIO

    from pptx import Presentation

    prs = Presentation(BytesIO(pptx))
    charts = sum(1 for s in prs.slides for sh in s.shapes if sh.has_chart)
    assert charts >= 5  # native, editable charts


def test_export_renders_editor_target_lines(sales):
    """The editor stores `target` as a number (+ target_label); exports must draw it, not crash."""
    from app.engine.exports.render import target_of

    assert target_of({"target": 5000, "target_label": "Quota"}) == (5000.0, "Quota")
    assert target_of({"target": {"value": 10, "label": "Goal"}}) == (10.0, "Goal")
    assert target_of({"target": ""})[0] is None and target_of({"target": True})[0] is None
    assert target_of({})[0] is None
    ctx = sales["ctx"]
    spec = {"dimensions": [{"field": "Region"}], "measures": [{"field": "Revenue", "agg": "sum"}]}
    r = q.run_aggregate(ctx, spec)
    for t in ("column", "bar", "line"):
        w = {"id": "w", "type": t, "title": "Rev", "query": spec, "options": {"target": 5000, "target_label": "Quota"}}
        assert render_widget_png(w, r)[:8] == b"\x89PNG\r\n\x1a\n"


def test_data_driven_target_per_category_and_kpi(sales):
    ctx = sales["ctx"]
    spec = {"dimensions": [{"field": "Region"}], "measures": [{"field": "Revenue", "agg": "sum"}],
            "target": {"field": "Cost", "agg": "sum", "label": "Budget"}}
    r = q.run_aggregate(ctx, spec)
    kinds = [f["kind"] for f in r["fields"]]
    assert kinds == ["dimension", "measure", "target"] and r["fields"][2]["label"] == "Budget"
    plain = q.run_aggregate(ctx, {"dimensions": [{"field": "Region"}], "measures": [{"field": "Cost", "agg": "sum"}]})
    expected = {row[0]: row[1] for row in plain["rows"]}
    for row in r["rows"]:
        assert abs(row[2] - expected[row[0]]) < 1e-6  # target aggregated per region with the same filters
    with pytest.raises(q.SpecError, match="breakdown"):
        q.run_aggregate(ctx, {**spec, "breakdown": {"field": "Channel"}})
    k = q.run_kpi(ctx, {"measures": [{"field": "Revenue", "agg": "sum"}], "target": {"field": "Cost", "agg": "sum"},
                        "comparison": {"time_field": "Order Date", "granularity": "month"}})
    total_cost = sum(expected.values())
    assert abs(k["target"]["value"] - total_cost) < 1e-6 and k["target"]["current"] is not None
    assert k["target"]["current"] < k["target"]["value"]
    k2 = q.run_kpi(ctx, {"measures": [{"field": "Revenue", "agg": "sum"}], "target": {"field": "Cost", "agg": "sum"}})
    assert abs(k2["target"]["value"] - total_cost) < 1e-6


def test_exports_with_data_driven_targets(sales):
    from app.engine.exports.render import split_target

    ctx = sales["ctx"]
    spec = {"dimensions": [{"field": "Region"}], "measures": [{"field": "Revenue", "agg": "sum"}],
            "target": {"field": "Cost", "agg": "sum", "label": "Budget"}}
    r = q.run_aggregate(ctx, spec)
    stripped, tser = split_target(r)
    assert tser["label"] == "Budget" and len(tser["values"]) == len(r["rows"])
    assert all(len(row) == 2 for row in stripped["rows"]) and [f["kind"] for f in stripped["fields"]] == ["dimension", "measure"]
    items = []
    for t in ("column", "bar", "line", "donut"):
        w = {"id": t, "type": t, "title": t, "query": spec, "options": {}}
        png = render_widget_png(w, r)
        assert png[:8] == b"\x89PNG\r\n\x1a\n"
        items.append({"widget": w, "result": r, "png": png})
    kspec = {"measures": [{"field": "Revenue", "agg": "sum"}], "target": {"field": "Cost", "agg": "sum"}}
    k = q.run_kpi(ctx, kspec)
    kw = {"id": "k", "type": "kpi", "title": "Revenue", "query": kspec, "options": {}}
    assert render_widget_png(kw, k)[:4] == b"\x89PNG"
    items.append({"widget": kw, "result": k, "png": None})
    assert build_pdf("T", "s", items)[:5] == b"%PDF-"
    assert build_pptx("T", "s", items)[:2] == b"PK"

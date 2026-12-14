"""Business semantic layer + intelligence modules, checked against independently computed numbers."""

import csv
import datetime as dt
import random

import pytest

from app.engine.analytics import query as q
from app.engine.analytics.duck import parquet_source
from app.engine.ingest import pipeline
from app.engine.ingest.reader import inspect_file
from app.engine.intel.common import comparison_windows
from app.engine.intel.sales import analyze_sales
from app.engine.semantic.roles import infer_roles, merge_user_overrides, validate_override

pytestmark = pytest.mark.nodb
ORG = "44444444-4444-4444-4444-444444444444"


def build(tmp, name, header, rows):
    p = tmp / f"{name}.csv"
    with open(p, "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)
    ins = inspect_file(str(p), "csv")
    st = str(tmp / f"{name}_s.parquet")
    res = pipeline.build_staging(str(p), "csv", [None], ins["sheets"][0]["detected"], st, ORG, 10**6, 500, ins["csv"])
    schema = pipeline.infer(st, res.columns, ORG, res.extraction["rows"])
    out = str(tmp / f"{name}.parquet")
    final, _ = pipeline.build_typed(st, schema, [], out, ORG)
    prof = pipeline.profile(out, st, final, ORG, res.extraction)
    return q.DatasetContext(parquet_source(out, ORG), final, [], ORG), final, prof


@pytest.fixture(scope="module")
def sales_data(tmp_path_factory):
    rnd = random.Random(7)
    rows = []
    products = ["Widget", "Gadget", "Doohickey", "Sprocket", "Gizmo"]
    reps = ["Asha", "Ben", "Chen"]
    day = dt.date(2025, 1, 1)
    order = 1000
    while day <= dt.date(2025, 7, 10):  # July is partial
        for _ in range(6):
            p = rnd.choice(products)
            qty = rnd.randint(1, 5)
            price = {"Widget": 100, "Gadget": 60, "Doohickey": 20, "Sprocket": 35, "Gizmo": 80}[p]
            if p == "Widget" and day.month == 6:
                qty = 1  # Widget collapses in June
            rev = qty * price
            rows.append([f"SO-{order}", day.isoformat(), f"C{rnd.randint(1, 60):03d}", p, rnd.choice(reps),
                         rnd.choice(["North", "South"]), qty, rev, round(rev * 0.6, 2)])
            order += 1
        day += dt.timedelta(days=1)
    header = ["Order ID", "Order Date", "Customer", "Product", "Sales Rep", "Region", "Qty", "Revenue", "COGS"]
    ctx, schema, prof = build(tmp_path_factory.mktemp("intel"), "sales", header, rows)
    return {"ctx": ctx, "schema": schema, "profile": prof, "rows": rows}


def test_role_inference_on_typical_headers(sales_data):
    m = infer_roles(sales_data["schema"], sales_data["profile"])
    assert m.col("date") == "Order Date"
    assert m.col("revenue") == "Revenue"
    assert m.col("cost") == "COGS"
    assert m.col("quantity") == "Qty"
    assert m.col("order_id") == "Order ID"
    assert m.col("customer") == "Customer"
    assert m.col("product") == "Product"
    assert m.col("salesperson") == "Sales Rep"
    assert m.col("region") == "Region"
    assert all(0.35 <= v["confidence"] <= 0.99 and v["source"] == "auto" for v in m.roles.values())


def test_role_inference_ignores_lookalikes():
    schema = [{"name": "Unit Price", "type": "currency"}, {"name": "Sales Target", "type": "currency"},
              {"name": "Net Sales", "type": "currency"}, {"name": "Due Date", "type": "date"},
              {"name": "Invoice Date", "type": "date"}, {"name": "Qty On Hand", "type": "integer"},
              {"name": "Units Sold", "type": "integer"}]
    m = infer_roles(schema)
    assert m.col("revenue") == "Net Sales"
    assert m.col("unit_price") == "Unit Price"
    assert m.col("target") == "Sales Target"
    assert m.col("date") == "Invoice Date" and m.col("due_date") == "Due Date"
    assert m.col("stock_on_hand") == "Qty On Hand" and m.col("quantity") == "Units Sold"


def test_user_overrides_win_and_are_validated(sales_data):
    schema = sales_data["schema"]
    auto = infer_roles(schema, sales_data["profile"])
    saved = {"roles": {"revenue": {"column": "COGS", "source": "user"}, "region": {"column": None, "source": "user"},
                       "customer": {"column": "Gone column", "source": "user"}}}
    m = merge_user_overrides(auto, saved, schema)
    assert m.col("revenue") == "COGS" and m.roles["revenue"]["source"] == "user"
    assert m.col("cost") is None  # COGS can only hold one role
    assert m.col("region") is None and m.roles["region"]["source"] == "user"
    assert m.col("customer") == "Customer"  # override to a vanished column falls back to auto
    assert validate_override("revenue", "Product", schema) is not None
    assert validate_override("nonsense", "Product", schema) is not None
    assert validate_override("product", "Product", schema) is None and validate_override("revenue", None, schema) is None


def test_comparison_windows_skip_partial_period():
    cur, prev, partial = comparison_windows(dt.date(2025, 1, 1), dt.date(2025, 7, 10), "month")
    assert partial and (cur.start, cur.end) == (dt.date(2025, 6, 1), dt.date(2025, 6, 30))
    assert (prev.start, prev.end) == (dt.date(2025, 5, 1), dt.date(2025, 5, 31))
    cur, prev, partial = comparison_windows(dt.date(2025, 1, 1), dt.date(2025, 6, 30), "month")
    assert not partial and cur.label == "Jun 2025" and prev.label == "May 2025"
    cur, _, _ = comparison_windows(dt.date(2024, 1, 3), dt.date(2025, 3, 31), "quarter")
    assert cur.label == "Q1 2025"


def test_sales_analysis_numbers_match_independent_calculation(sales_data):
    rows = sales_data["rows"]
    m = infer_roles(sales_data["schema"], sales_data["profile"])
    r = analyze_sales(sales_data["ctx"], m)
    assert r["status"] == "ready" and r["period"]["granularity"] == "month" and r["period"]["latest_partial"]

    def rev(month, product=None):
        return sum(x[7] for x in rows if x[1][:7] == month and (product is None or x[3] == product))

    k = {x["key"]: x for x in r["kpis"]}
    assert k["primary"]["value"] == pytest.approx(rev("2025-06"))
    assert k["primary"]["previous"] == pytest.approx(rev("2025-05"))
    assert k["primary"]["change"] == pytest.approx((rev("2025-06") - rev("2025-05")) / rev("2025-05"))
    june_orders = len({x[0] for x in rows if x[1][:7] == "2025-06"})
    assert k["orders"]["value"] == june_orders
    assert k["aov"]["value"] == pytest.approx(rev("2025-06") / june_orders)
    cogs = sum(x[8] for x in rows if x[1][:7] == "2025-06")
    assert k["margin"]["value"] == pytest.approx((rev("2025-06") - cogs) / rev("2025-06"))
    # the partial July is in the trend but nowhere in comparisons
    assert r["trend"]["points"][-1]["period"] == "2025-07-01"
    assert any("part-way" in s for s in r["assumptions"])
    # Widget's June collapse is found and grounded in evidence
    widget = next(f for f in r["findings"] if f.get("entity", {}).get("value") == "Widget")
    assert widget["kind"] == "decline" and widget["tone"] == "negative"
    assert widget["value"] == pytest.approx((rev("2025-06", "Widget") - rev("2025-05", "Widget")) / rev("2025-05", "Widget"))
    ev_ids = {e["id"] for e in r["evidence"]}
    for f in r["findings"]:
        assert f["evidence"] and set(f["evidence"]) <= ev_ids
    for e in r["evidence"]:  # evidence is a replayable query spec, never SQL
        assert "sql" not in str(e["spec"]).lower() and q.build_aggregate(sales_data["ctx"], e["spec"])
    prod = next(b for b in r["breakdowns"] if b["role"] == "product")
    assert sum(x["metric"] for x in prod["rows"]) == pytest.approx(rev("2025-06"))
    assert {b["role"] for b in r["breakdowns"]} >= {"product", "customer", "salesperson", "region"}
    conc = next(c for c in r["concentration"] if c["role"] == "customer")
    assert conc["distinct"] == len({x[2] for x in rows}) and 0 < conc["top_share"] < 1


def test_sales_analysis_degrades_honestly(sales_data):
    ctx = sales_data["ctx"]
    m = infer_roles(sales_data["schema"], sales_data["profile"])
    no_date = merge_user_overrides(m, {"roles": {"date": {"column": None, "source": "user"}}}, sales_data["schema"])
    r = analyze_sales(ctx, no_date)
    assert r["status"] == "ready" and "period" not in r and "trend" not in r
    assert any("No transaction date" in s for s in r["limitations"])
    assert all(x["previous"] is None for x in r["kpis"])
    none = merge_user_overrides(m, {"roles": {"revenue": {"column": None, "source": "user"},
                                              "quantity": {"column": None, "source": "user"}}}, sales_data["schema"])
    assert analyze_sales(ctx, none)["status"] == "insufficient"


# ---------------------------------------------------------------- inventory

from app.engine.intel.inventory import DEFAULT_LEAD_DAYS, analyze_inventory  # noqa: E402


@pytest.fixture(scope="module")
def inventory_data(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("inv")
    # stock snapshot: Fast is about to run out, Dead hasn't moved for a year, Bulk is overstocked
    stock = [
        ["SKU-FAST", "Fast", 20, 10.0, 15, 10, "2025-06-28", "Acme"],
        ["SKU-DEAD", "Dead", 50, 40.0, 5, 30, "2024-06-01", "Acme"],
        ["SKU-SLOW", "Slow", 10, 5.0, 2, 14, "2025-03-01", "Bolt"],
        ["SKU-BULK", "Bulk", 900, 2.0, 10, None, "2025-06-25", "Bolt"],
        ["SKU-NEG", "Neg", -3, 1.0, 0, 5, "2025-06-20", "Bolt"],
    ]
    sctx, sschema, sprof = build(tmp, "stock", ["SKU", "Item Name", "Qty On Hand", "Unit Cost", "Reorder Point",
                                               "Lead Time (days)", "Last Movement Date", "Supplier"], stock)
    # 90 days of demand ending 2025-06-30: Fast sells 3/day, Bulk 1/day, Slow sold once in March
    demand = []
    day = dt.date(2025, 4, 2)
    while day <= dt.date(2025, 6, 30):
        demand.append([day.isoformat(), "sku-fast ", 3])  # different case/spacing still matches
        demand.append([day.isoformat(), "SKU-BULK", 1])
        day += dt.timedelta(days=1)
    demand.append(["2025-03-01", "SKU-SLOW", 2])
    dctx, dschema, dprof = build(tmp, "demand", ["Order Date", "SKU", "Units Sold"], demand)
    return {"stock": (sctx, sschema, sprof), "demand": (dctx, dschema, dprof)}


def test_inventory_roles_and_insufficient_without_stock(inventory_data):
    sctx, sschema, sprof = inventory_data["stock"]
    m = infer_roles(sschema, sprof)
    assert m.col("stock_on_hand") == "Qty On Hand" and m.col("unit_cost") == "Unit Cost"
    assert m.col("reorder_point") == "Reorder Point" and m.col("lead_time_days") == "Lead Time (days)"
    assert m.col("last_movement_date") == "Last Movement Date" and m.col("supplier") == "Supplier"
    assert m.col("product") in ("SKU", "Item Name")
    dctx, dschema, dprof = inventory_data["demand"]
    assert analyze_inventory(dctx, infer_roles(dschema, dprof))["status"] == "insufficient"


def test_inventory_analysis_with_linked_demand(inventory_data):
    sctx, sschema, sprof = inventory_data["stock"]
    dctx, dschema, dprof = inventory_data["demand"]
    roles = merge_user_overrides(infer_roles(sschema, sprof), {"roles": {"product": {"column": "SKU", "source": "user"}}}, sschema)
    r = analyze_inventory(sctx, roles, demand=(dctx, infer_roles(dschema, dprof)))
    assert r["status"] == "ready" and r["as_of"] == "2025-06-30"
    k = {x["key"]: x["value"] for x in r["kpis"]}
    assert k["value"] == pytest.approx(20 * 10 + 50 * 40 + 10 * 5 + 900 * 2)  # negative stock excluded
    assert k["items"] == 4
    assert r["demand"]["matched_items"] == 3
    risk = {x["product"]: x for x in r["stockout_risk"]}
    assert set(risk) == {"SKU-FAST"} and risk["SKU-FAST"]["cover_days"] == pytest.approx(20 / 3)
    re = {x["product"]: x for x in r["reorder"]}
    assert re["SKU-FAST"]["suggested_qty"] == 3 * (10 + 30) - 20 and re["SKU-FAST"]["suggested_cost"] == pytest.approx(100 * 10)
    assert "SKU-BULK" not in re
    assert [x["product"] for x in r["overstock"]] == ["SKU-BULK"]
    assert [x["product"] for x in r["dead_stock"]] == ["SKU-DEAD"]
    assert [x["product"] for x in r["slow_stock"]] == ["SKU-SLOW"]
    assert r["dead_stock"][0]["days_since_activity"] == (dt.date(2025, 6, 30) - dt.date(2024, 6, 1)).days
    kinds = {f["kind"] for f in r["findings"]}
    assert {"dead_stock", "slow_stock", "stockout_risk", "overstock", "data_quality"} <= kinds
    abc = {c["class"]: c for c in r["abc"]["classes"]}
    assert r["abc"]["basis"] == "demand value" and abc["A"]["items"] == 1  # Fast: 270×10 of 270×10+90×2
    assert any(str(DEFAULT_LEAD_DAYS) in s for s in r["assumptions"])  # Bulk has no lead time
    assert {e["source"] for e in r["evidence"]} == {"dataset", "demand"}
    turnover = k["turnover"]
    assert turnover == pytest.approx((270 + 90 + 0) * (365 / 90) / (20 + 50 + 10 + 900))


def test_inventory_without_demand_states_what_is_missing(inventory_data):
    sctx, sschema, sprof = inventory_data["stock"]
    r = analyze_inventory(sctx, infer_roles(sschema, sprof))
    assert r["status"] == "ready" and "stockout_risk" not in r and "reorder" not in r
    assert any("No sales/demand data is linked" in s for s in r["limitations"])
    assert r["abc"]["basis"] == "stock value"
    assert any(x["product"] in ("SKU-DEAD", "Dead") for x in r["dead_stock"])


# ---------------------------------------------------------------- finance

from app.engine.intel.finance import analyze_finance  # noqa: E402


@pytest.fixture(scope="module")
def finance_data(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("fin")
    # P&L by month: revenue + COGS in one sheet, opex lines in another layout (one row per expense)
    pnl = []
    for m in range(1, 7):
        pnl.append([f"2025-{m:02d}-15", "Sales", 10000 + 1000 * m, 6000, 0])
        pnl.append([f"2025-{m:02d}-20", "Rent", 0, 0, 2000])
        pnl.append([f"2025-{m:02d}-21", "Marketing", 0, 0, 500 if m < 6 else 3000])  # marketing spikes in June
    ledger = build(tmp, "pnl", ["Posting Date", "Expense Category", "Revenue", "COGS", "Expense"], pnl)
    exp_only = build(tmp, "exp", ["Date", "Expense Category", "Amount"], [[r[0], r[1], r[4]] for r in pnl if r[4]])
    budget = build(tmp, "budget", ["Department", "Budget", "Actual"],
                   [["Sales", 1000, 1300], ["IT", 2000, 1900], ["HR", 500, 500]])
    ar = build(tmp, "ar", ["Invoice No", "Customer", "Invoice Date", "Due Date", "Invoice Amount", "Amount Due", "Paid Date"], [
        ["INV-1", "Acme", "2025-05-01", "2025-05-31", 1000, 1000, ""],     # 30 days overdue at 2025-06-30
        ["INV-2", "Acme", "2025-02-01", "2025-03-01", 4000, 4000, ""],     # 121 days overdue
        ["INV-3", "Bolt", "2025-06-20", "2025-07-20", 2500, 2500, ""],     # not yet due
        ["INV-4", "Bolt", "2025-04-01", "2025-05-01", 800, 0, "2025-05-03"],  # paid
        ["INV-5", "Cord", "2025-06-01", "2025-06-30", 300, 300, ""],       # due today: not overdue
    ])
    return {"ledger": ledger, "exp": exp_only, "budget": budget, "ar": ar}


def test_finance_roles_disambiguate_generic_amount(finance_data):
    _, schema, prof = finance_data["exp"]
    m = infer_roles(schema, prof)
    assert m.col("expense") == "Amount" and m.col("revenue") is None and m.roles["expense"]["confidence"] < 0.7
    _, schema, prof = finance_data["budget"]
    m = infer_roles(schema, prof)
    assert m.col("budget") == "Budget" and m.col("expense") == "Actual"
    _, schema, prof = finance_data["ar"]
    m = infer_roles(schema, prof)
    assert (m.col("amount_due"), m.col("due_date"), m.col("paid_date"), m.col("date")) == \
        ("Amount Due", "Due Date", "Paid Date", "Invoice Date")


def test_finance_pnl_and_expenses(finance_data):
    ctx, schema, prof = finance_data["ledger"]
    r = analyze_finance(ctx, infer_roles(schema, prof))
    assert r["status"] == "ready" and r["sections"] == {"pnl": True, "expenses": True}
    # monthly rows dated the 15th–21st: June is as complete as earlier months, so it is the current period
    assert r["pnl"]["scope"] == "Jun 2025" and not r["pnl"]["period"]["latest_partial"]
    k = {x["key"]: x for x in r["pnl"]["kpis"]}
    assert k["revenue"]["value"] == 16000 and k["revenue"]["previous"] == 15000
    assert k["gross_profit"]["value"] == 10000 and k["net_profit"]["value"] == 16000 - 6000 - 5000
    assert k["net_margin"]["value"] == pytest.approx(5000 / 16000)
    assert k["net_margin"]["change"] == pytest.approx(5000 / 16000 - (15000 - 6000 - 2500) / 15000)
    assert len(r["pnl"]["trend"]["points"]) == 6
    kinds = {f["kind"]: f for f in r["findings"]}
    assert kinds["expense_growth"]["value"] == pytest.approx(5000 / 2500 - 1)
    assert kinds["expense_category"]["entity"]["value"] == "Marketing"
    exp = {x["value"]: x for x in r["expenses"]["rows"]}
    assert exp["Marketing"]["amount"] == 3000 and exp["Marketing"]["previous"] == 500
    assert any("Cash flow" in s for s in r["limitations"])


def test_sales_daily_data_ending_mid_month_is_still_partial(sales_data):
    m = infer_roles(sales_data["schema"], sales_data["profile"])
    assert analyze_sales(sales_data["ctx"], m)["period"]["current"]["label"] == "Jun 2025"  # July 1–10 excluded


def test_finance_budget_vs_actual(finance_data):
    ctx, schema, prof = finance_data["budget"]
    r = analyze_finance(ctx, infer_roles(schema, prof))
    b = r["budget"]
    assert (b["budget"], b["actual"], b["variance"]) == (3500, 3700, 200)
    assert b["lines"][0]["value"] == "Sales" and b["lines"][0]["variance_pct"] == pytest.approx(0.3)
    assert any(f["kind"] == "overspend" for f in r["findings"])
    assert "pnl" in r["sections"] and r["sections"]["budget"]


def test_finance_receivables_ageing(finance_data):
    ctx, schema, prof = finance_data["ar"]
    r = analyze_finance(ctx, infer_roles(schema, prof), as_of=dt.date(2025, 6, 30))
    ag = r["ageing"]
    assert ag["total"] == 1000 + 4000 + 2500 + 300 and ag["open_items"] == 4  # INV-4 paid
    b = {x["label"]: x["amount"] for x in ag["buckets"]}
    assert b == {"Not yet due": 2800, "1–30 days overdue": 1000, "31–60 days overdue": 0,
                 "61–90 days overdue": 0, "Over 90 days overdue": 4000}
    assert ag["overdue"] == 5000 and ag["top_overdue"][0] == {"value": "Acme", "amount": 5000}
    assert any(f["kind"] == "overdue" for f in r["findings"])
    # default as-of: the latest date in the data, never in the future
    r2 = analyze_finance(ctx, infer_roles(schema, prof))
    assert r2["ageing"]["as_of"] == "2025-06-20"


def test_finance_insufficient(sales_data):
    m = merge_user_overrides(infer_roles(sales_data["schema"], sales_data["profile"]),
                             {"roles": {"revenue": {"column": None, "source": "user"}}}, sales_data["schema"])
    r = analyze_finance(sales_data["ctx"], m)
    assert r["status"] == "insufficient" and "pnl" in r["skipped"]


# ---------------------------------------------------------------- recommendations

from app.engine.intel.recommend import build as build_recs  # noqa: E402

PARTS = ("finding", "evidence", "impact", "action", "confidence", "assumptions", "records")


def test_recommendations_have_all_parts_and_real_numbers(inventory_data, finance_data, sales_data):
    sctx, sschema, sprof = inventory_data["stock"]
    dctx, dschema, dprof = inventory_data["demand"]
    roles = merge_user_overrides(infer_roles(sschema, sprof), {"roles": {"product": {"column": "SKU", "source": "user"}}}, sschema)
    inv = analyze_inventory(sctx, roles, demand=(dctx, infer_roles(dschema, dprof)))
    actx, aschema, aprof = finance_data["ar"]
    fin = analyze_finance(actx, infer_roles(aschema, aprof), as_of=dt.date(2025, 6, 30))
    sal = analyze_sales(sales_data["ctx"], infer_roles(sales_data["schema"], sales_data["profile"]))
    recs = build_recs({"inventory": inv, "finance": fin, "sales": sal},
                      {"inventory:dead_stock": {"status": "dismissed", "note": "seasonal", "by": None, "at": "x"}})
    by = {r["key"]: r for r in recs}
    for r in recs:
        assert all(p in r for p in PARTS) and r["action"] and r["confidence"]["level"] in ("low", "medium", "high")
        assert r["confidence"]["reasons"]
    reorder = by["inventory:reorder"]
    assert reorder["impact"]["amount"] == pytest.approx(100 * 10.0)  # 100 units of SKU-FAST at 10
    assert reorder["confidence"]["level"] == "medium"  # one item had no lead time -> default used
    assert reorder["records"]["rows"][0]["product"] == "SKU-FAST" and reorder["evidence"]
    assert "Nothing is ordered automatically" in reorder["action"]
    assert by["inventory:dead_stock"]["impact"]["amount"] == pytest.approx(50 * 40.0)
    assert by["inventory:dead_stock"]["status"] == "dismissed" and recs[-1]["status"] == "dismissed"  # decided ones last
    assert by["inventory:overstock"]["impact"]["amount"] == pytest.approx((900 - 1 * 90) * 2.0)
    assert by["finance:overdue"]["impact"]["amount"] == 5000 and by["finance:overdue"]["confidence"]["level"] == "high"
    widget = by["sales:decline:product:Widget"]
    assert widget["impact"]["amount"] > 0 and widget["confidence"]["level"] == "medium"
    assert any("hypotheses" in s for s in widget["assumptions"])


def test_no_recommendations_without_enough_data(inventory_data, sales_data):
    sctx, sschema, sprof = inventory_data["stock"]
    inv = analyze_inventory(sctx, infer_roles(sschema, sprof))  # no demand linked
    assert "inventory:reorder" not in {r["key"] for r in build_recs({"inventory": inv})}
    m = merge_user_overrides(infer_roles(sales_data["schema"], sales_data["profile"]),
                             {"roles": {"date": {"column": None, "source": "user"}}}, sales_data["schema"])
    keys = {r["key"] for r in build_recs({"sales": analyze_sales(sales_data["ctx"], m)})}
    assert not any(k.startswith("sales:decline") or k.startswith("sales:growth") for k in keys)  # trends need periods
    assert build_recs({"sales": {"status": "insufficient"}}) == []


# ---------------------------------------------------------------- forecasting

from app.engine.intel import forecast as fc  # noqa: E402


def _months(n, start=dt.date(2022, 1, 1)):
    return [fc.shift(start, "month", i) for i in range(n)]


def test_forecast_picks_seasonal_method_and_intervals_cover_truth():
    import math as _m

    rnd = random.Random(3)
    truth = [1000 + 10 * i + 200 * _m.sin(2 * _m.pi * i / 12) + rnd.gauss(0, 20) for i in range(42)]
    r = fc.forecast_series(_months(36), truth[:36], "month", 6)
    assert r["status"] == "ready" and r["method"] in ("holt_winters", "seasonal_naive")
    assert r["reliability"] == "good" and r["accuracy"]["mase"] < 0.8
    inside = sum(p["low"] <= t <= p["high"] for p, t in zip(r["points"], truth[36:], strict=True))
    assert inside >= 4  # an 80% band should hold most of the 6 real values
    assert r["points"][0]["label"] == "Jan 2025" and all(p["low"] <= p["value"] <= p["high"] for p in r["points"])
    assert {c["method"] for c in r["compared"]} >= {"naive", "holt", "seasonal_naive"}


def test_forecast_is_honest_about_noise_and_short_history():
    rnd = random.Random(5)
    noise = [rnd.uniform(0, 1000) for _ in range(30)]
    r = fc.forecast_series(_months(30), noise, "month", 6)
    assert r["status"] == "ready" and r["reliability"] == "low"
    assert all(p["low"] >= 0 for p in r["points"])  # non-negative data never gets negative bounds
    short = fc.forecast_series(_months(5), [1, 2, 3, 4, 5], "month", 3)
    assert short["status"] == "insufficient" and "5" in short["message"]
    assert fc.forecast_series(_months(12), list(range(12)), "month", 99)["horizon"] == fc.MAX_HORIZON["month"]


def test_forecast_trend_method_extrapolates():
    y = [100.0 + 5 * i for i in range(20)]
    assert fc.holt(y, 3) == pytest.approx([200.0, 205.0, 210.0], rel=0.02)
    r = fc.forecast_series(_months(20), y, "month", 3)
    assert r["method"] == "holt" and r["points"][0]["value"] == pytest.approx(200, rel=0.02)


def test_anomaly_detection():
    y = [100.0, 102, 98, 101, 99, 400, 100, 103, 97, 100]
    out = fc.anomalies(_months(10), y, "month")
    assert [a["label"] for a in out] == ["Jun 2022"] and out[0]["direction"] == "high"
    assert fc.anomalies(_months(10), [100.0] * 10, "month") == []


def test_analyze_forecast_on_dataset(sales_data):
    m = infer_roles(sales_data["schema"], sales_data["profile"])
    r = fc.analyze_forecast(sales_data["ctx"], m, "revenue", horizon=4, granularity="week")
    assert r["status"] == "ready" and r["granularity"] == "week" and len(r["points"]) == 4
    weekly = {}
    for row in sales_data["rows"]:
        d = dt.date.fromisoformat(row[1])
        wk = d - dt.timedelta(days=d.weekday())
        weekly[wk] = weekly.get(wk, 0) + row[7]
    hist = {h["period"]: h["value"] for h in r["history"]}
    first_week = min(weekly)
    assert hist[first_week.isoformat()] == pytest.approx(weekly[first_week])
    assert max(hist) < max(weekly).isoformat()  # the partial last week (ends Thursday 10 Jul) is excluded
    assert "units" not in r["metric"]["label"].lower() and "quantity" in r["available_metrics"]
    monthly = fc.analyze_forecast(sales_data["ctx"], m, "revenue")
    assert monthly["status"] == "insufficient"  # 6 complete months < 8

import pytest

from app.engine.analytics import duck
from app.engine.formula.engine import (
    FieldInfo,
    FormulaError,
    build_field_env,
    compile_formula,
    parse,
    tokenize,
    validate,
)

pytestmark = pytest.mark.nodb

ENV = {
    "Revenue": FieldInfo("number"), "Cost": FieldInfo("number"), "Units": FieldInfo("number"),
    "Region": FieldInfo("string"), "Order Date": FieldInfo("date"), "Ship Date": FieldInfo("date"),
    "Active": FieldInfo("boolean"), "Order ID": FieldInfo("string"),
}

ROWS = """SELECT * FROM (VALUES
 (100.0, 60.0, 2, 'West', DATE '2024-01-05', DATE '2024-01-09', true, 'A1'),
 (50.0, 55.0, 1, 'East', DATE '2024-02-10', DATE '2024-02-11', false, 'A2'),
 (0.0, 10.0, 0, 'West', DATE '2024-03-01', NULL, true, 'A3'),
 (NULL, 5.0, 3, NULL, NULL, NULL, NULL, 'A3')
) t("Revenue", "Cost", "Units", "Region", "Order Date", "Ship Date", "Active", "Order ID")"""


def run_row(expr):
    c = compile_formula(expr, ENV)
    assert c.kind == "row"
    return [r[0] for r in duck.execute(f"SELECT {c.sql} FROM ({ROWS})").rows]


def run_agg(expr):
    c = compile_formula(expr, ENV)
    assert c.kind == "aggregate"
    return duck.execute(f"SELECT {c.sql} FROM ({ROWS})").rows[0][0]


def test_arithmetic_precedence_and_parentheses():
    assert run_row("1 + 2 * 3")[0] == 7
    assert run_row("(1 + 2) * 3")[0] == 9
    assert run_row("2 ^ 3 ^ 2")[0] == 512  # right associative
    assert run_row("-2 ^ 2")[0] == -4
    assert run_row("10 / 4")[0] == 2.5


def test_profit_margin_with_safe_division():
    vals = run_row("([Revenue] - [Cost]) / [Revenue]")
    assert vals[0] == pytest.approx(0.4)
    assert vals[1] == pytest.approx(-0.1)
    assert vals[2] is None  # division by zero yields NULL, not an error
    assert vals[3] is None


def test_aggregate_formula():
    assert run_agg("SUM([Revenue]) / SUM([Units])") == pytest.approx(150 / 6)
    assert run_agg("COUNTD([Order ID])") == 3
    assert run_agg("MEDIAN([Cost])") == pytest.approx(32.5)
    assert run_agg("(SUM([Revenue]) - SUM([Cost])) / SUM([Revenue])") == pytest.approx((150 - 130) / 150)
    assert run_agg("COUNT()") == 4


def test_conditionals_and_logic():
    assert run_row('IF([Region] = "West", 1, 0)') == [1, 0, 1, 0]
    assert run_row("IF([Revenue] > 60 AND [Active], 'big', 'small')")[:2] == ["big", "small"]
    assert run_row("IF(NOT [Active], 1, 2)")[:2] == [2, 1]
    assert run_row("IFNULL([Revenue], -1)")[3] == -1
    assert run_row("ISNULL([Region])") == [False, False, False, True]
    assert run_row("COALESCE([Revenue], [Cost])")[3] == 5


def test_text_functions():
    assert run_row('UPPER([Region]) & "-" & [Order ID]')[0] == "WEST-A1"
    assert run_row("LEN([Region])")[0] == 4
    assert run_row('CONTAINS([Region], "ST")')[:2] == [True, True]
    assert run_row('LEFT([Region], 2)')[1] == "Ea"


def test_date_functions():
    assert run_row("YEAR([Order Date])")[0] == 2024
    assert run_row("MONTH([Order Date])")[1] == 2
    assert run_row("QUARTER([Order Date])")[2] == 1
    assert run_row('DATEDIFF([Order Date], [Ship Date], "day")')[0] == 4
    assert run_row("[Ship Date] - [Order Date]")[0] == 4
    assert str(run_row('DATEADD([Order Date], 1, "month")')[0])[:10] == "2024-02-05"
    assert str(run_row('DATETRUNC("month", [Order Date])')[1])[:10] == "2024-02-01"


def test_bare_and_case_insensitive_field_names():
    assert run_row("revenue * 2")[0] == 200


def test_numeric_functions():
    assert run_row("ROUND(2.345, 2)")[0] == pytest.approx(2.35)
    assert run_row("ABS(-3)")[0] == 3
    assert run_row("SQRT(-1)")[0] is None
    assert run_row("MOD(7, 0)")[0] is None
    assert run_row("MAX([Revenue], [Cost])")[1] == 55
    assert run_row("DIVIDE([Revenue], 0, 0)")[0] == 0


@pytest.mark.parametrize("expr,needle", [
    ("[Revenue] +", "ended unexpectedly"),
    ("(1 + 2", "closing parenthesis"),
    ("[Nope] * 2", "Unknown field"),
    ("FOO(1)", "Unknown function"),
    ("SUM([Revenue]) - [Cost]", "outside an aggregation"),
    ("SUM(SUM([Revenue]))", "cannot be nested"),
    ("[Region] * 2", "expects a number"),
    ('IF(1, 2, 3)', "expects a boolean"),
    ("ROUND()", "expects 1–2 argument"),
    ('DATEDIFF([Order Date], [Ship Date], "fortnight")', "unit"),
    ("[Revenue] = [Region]", "Cannot compare"),
    ("1 < 2 < 3", "Chained"),
    ("[Unclosed", "missing ']'"),
    ("'abc", "Unclosed text"),
    ("", "empty"),
    ("1 $ 2", "Unexpected character"),
])
def test_errors(expr, needle):
    with pytest.raises(FormulaError) as e:
        compile_formula(expr, ENV)
    assert needle.lower() in e.value.message.lower()


def test_injection_is_impossible():
    # identifiers are quoted and strings escaped - SQL metacharacters stay data
    c = compile_formula("""IF([Region] = "x'); DROP TABLE t; --", 1, 0)""", ENV)
    assert "DROP TABLE" in c.sql and "'x''); DROP TABLE t; --'" in c.sql
    env = {'we"ird': FieldInfo("number")}
    c = compile_formula('[we"ird] + 1', env)
    assert '"we""ird"' in c.sql
    assert duck.execute(f'SELECT {c.sql} FROM (SELECT 1 AS "we""ird")').rows[0][0] == 2


def test_limits():
    with pytest.raises(FormulaError):
        tokenize("1+" * 2000)
    with pytest.raises(FormulaError):
        parse("(" * 60 + "1" + ")" * 60)


def test_field_brackets_escape():
    assert tokenize("[a]]b]")[0].value == "a]b"


def test_calc_fields_referencing_calc_fields_and_cycles():
    schema = [{"name": "Revenue", "type": "currency"}, {"name": "Cost", "type": "currency"}]
    calcs = [{"name": "Profit", "expression": "[Revenue] - [Cost]", "kind": "row"},
             {"name": "Margin", "expression": "[Profit] / [Revenue]", "kind": "row"},
             {"name": "Loop", "expression": "[Loop2] + 1", "kind": "row"},
             {"name": "Loop2", "expression": "[Loop] + 1", "kind": "row"}]
    env = build_field_env(schema, calcs)
    assert "Margin" in env and "Profit" in env
    assert "Loop" not in env and "Loop2" not in env
    r = validate("SUM([Profit])", schema, calcs)
    assert r.kind == "aggregate"
    with pytest.raises(FormulaError):
        validate("[Self] + 1", schema, calcs, name="Self")


def test_aggregate_filter_injection():
    c = compile_formula("SUM([Revenue]) / COUNT()", ENV, agg_filter='"Region" = \'West\'')
    v = duck.execute(f"SELECT {c.sql} FROM ({ROWS})").rows[0][0]
    assert v == pytest.approx(100 / 2)

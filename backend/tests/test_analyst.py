"""AI analyst: grounding rules, tool sandbox and the tool-use loop (with a scripted fake model)."""

import json
from types import SimpleNamespace as NS

import pytest

from app.engine.analyst.grounding import number_tokens, ungrounded_numbers
from app.engine.analyst.tools import AnalystSession, ToolError
from app.engine.semantic.roles import infer_roles
from tests.test_intel import sales_data  # noqa: F401  (module fixture)

pytestmark = pytest.mark.nodb


def test_number_tokens_and_precision():
    toks = {t.text: t for t in number_tokens("Revenue was $1.2M (+12.5%), 3,400 orders on 2025-06-30, AOV 352.94, -4%")}
    assert toks["1.2M"].value == 1.2e6 and toks["1.2M"].tol == 50_000
    assert toks["12.5%"].percent and toks["3,400"].value == 3400 and toks["352.94"].tol == pytest.approx(0.005)
    assert not any("2025" in t for t in toks)  # ISO dates are not numbers to verify
    assert toks["-4%"].value == -4


@pytest.mark.parametrize("answer,ok", [
    ("Revenue was 1.2M in June.", True),              # 1,234,567 rounds to 1.2M
    ("Revenue was 1.3M in June.", False),
    ("Revenue was 1,234,567.", True),
    ("Revenue grew 12.5%.", True),                    # ratio 0.12499 shown as a percentage
    ("Revenue grew 13%.", False),
    ("Top 3 regions, in 2024.", True),                # small counts and years are allowed
    ("Average order was 41.15.", True),
    ("Average order was 41.2.", True),
    ("Average order was 41.3.", False),
    ("Sold 57 units.", False),                        # invented count
    ("SKU-100 sold best.", True),                     # numbers inside identifiers come from the data labels
    ("You asked about 250 stores; 1.2M revenue.", True),  # the question's own numbers are allowed
])
def test_ungrounded_numbers(answer, ok):
    sources = [1234567.0, 0.12499, 41.15, 100.0]
    assert (ungrounded_numbers(answer, sources, question="what about 250 stores?") == []) is ok


@pytest.fixture
def session(sales_data):  # noqa: F811
    return AnalystSession(sales_data["ctx"], infer_roles(sales_data["schema"], sales_data["profile"]), "USD")


def test_tools_are_sandboxed_and_record_evidence(session, sales_data):  # noqa: F811
    out = json.loads(session.execute("run_query", {"title": "Revenue by region", "spec": {
        "dimensions": [{"field": "Region"}], "measures": [{"field": "Revenue", "agg": "sum"}], "limit": 100000,
        "sql": "DROP TABLE x"}}))
    ev = session.evidence[0]
    assert out["evidence_id"] == "e1" and "sql" not in ev["spec"] and ev["spec"]["limit"] == 200
    north = sum(r[7] for r in sales_data["rows"] if r[5] == "North")
    assert dict((r[0], r[1]) for r in out["rows"])["North"] == pytest.approx(north)
    with pytest.raises(ToolError, match="Invalid query"):
        session.execute("run_query", {"title": "x", "spec": {"measures": [{"field": "Nope", "agg": "sum"}]}})
    with pytest.raises(ToolError, match="Invalid query"):
        session.execute("run_query", {"title": "x", "spec": {"measures": [{"field": "Region", "agg": "sum"}]}})
    with pytest.raises(ToolError):
        session.execute("run_query", {"title": "x", "spec": {"filters": [{"field": "Region", "op": "regex", "value": ".*"}]}})
    with pytest.raises(ToolError, match="Unknown tool"):
        session.execute("execute_sql", {"sql": "select 1"})
    # calculate only works on cells that were really returned
    rows = out["rows"]
    c = json.loads(session.execute("calculate", {"op": "share", "operands": [
        {"evidence": "e1", "row": 0, "column": 1}, {"evidence": "e1", "row": 1, "column": 1}]}))
    assert c["result"] == pytest.approx(rows[0][1] / (rows[0][1] + rows[1][1]))
    with pytest.raises(ToolError):
        session.execute("calculate", {"op": "sum", "operands": [{"evidence": "e1", "row": 0, "column": 0}]})  # a label
    with pytest.raises(ToolError):
        session.execute("calculate", {"op": "ratio", "operands": [{"evidence": "e9", "row": 0, "column": 1}, {"calc": "c1"}]})
    vals = json.loads(session.execute("field_values", {"field": "Region", "search": "nor"}))
    assert vals["values"] == ["North"]
    f = json.loads(session.execute("business_findings", {"module": "sales"}))
    assert f["evidence_id"].startswith("e") and f["kpis"]
    assert pytest.approx(c["result"]) in session.grounding_values()


def test_query_budget(session):
    from app.engine.analyst import tools

    for _ in range(tools.MAX_QUERIES):
        session.execute("run_query", {"title": "n", "spec": {"measures": [{"agg": "count"}]}})
    with pytest.raises(ToolError, match="budget"):
        session.execute("run_query", {"title": "n", "spec": {"measures": [{"agg": "count"}]}})


# ---------------------------------------------------------------- the loop, with a scripted model


class FakeClient:
    def __init__(self, script):
        self.script = list(script)
        self.calls = []
        self.messages = self

    def with_options(self, **_):
        return self

    def create(self, **kw):
        self.calls.append(json.loads(json.dumps(kw["messages"], default=lambda o: o.__dict__)))
        step = self.script.pop(0)
        return step(self.calls[-1]) if callable(step) else step


def tool_use(name, inp, i="t1"):
    return NS(stop_reason="tool_use", model="fake-model", content=[NS(type="tool_use", id=i, name=name, input=inp)])


def text(t):
    return NS(stop_reason="end_turn", model="fake-model", content=[NS(type="text", text=t)])


def total_rev(sales_data):  # noqa: F811
    return sum(r[7] for r in sales_data["rows"])


def run_ask(monkeypatch, session, script, question="What is total revenue?"):
    from app.services import analyst

    fake = FakeClient(script)
    monkeypatch.setattr(analyst, "_client", lambda: fake)
    return analyst.ask(session, question, [], "Sales", None), fake


def test_loop_answers_with_grounded_numbers(monkeypatch, session, sales_data):  # noqa: F811
    tot = total_rev(sales_data)
    res, fake = run_ask(monkeypatch, session, [
        tool_use("run_query", {"title": "Total revenue", "spec": {"measures": [{"field": "Revenue", "agg": "sum"}]}}),
        text(f"Total revenue is {tot:,.0f} [e1], the sum of Revenue over all rows.\nFOLLOW-UP: Which region grew fastest?"),
    ])
    assert res["status"] == "answered" and res["followups"] == ["Which region grew fastest?"]
    assert "FOLLOW-UP" not in res["answer"] and res["evidence"][0]["cited"]
    assert fake.calls[1][-1]["content"][0]["type"] == "tool_result"


def test_loop_rejects_invented_numbers_after_one_correction(monkeypatch, session):
    res, fake = run_ask(monkeypatch, session, [
        tool_use("run_query", {"title": "Total revenue", "spec": {"measures": [{"field": "Revenue", "agg": "sum"}]}}),
        text("Total revenue is 987,654,321 and growing 37%."),
        text("Revenue is 987,654,321."),
    ])
    assert res["status"] == "unverified" and "987,654,321" in res["unverified"]
    assert "987" not in res["answer"] and res["evidence"]  # the evidence is still shown
    assert "not in any tool result" in fake.calls[2][-1]["content"]


def test_loop_correction_succeeds(monkeypatch, session, sales_data):  # noqa: F811
    tot = total_rev(sales_data)
    res, _ = run_ask(monkeypatch, session, [
        tool_use("run_query", {"title": "Total revenue", "spec": {"measures": [{"field": "Revenue", "agg": "sum"}]}}),
        text("Total revenue is 987,654,321."),
        text(f"Total revenue is {tot / 1e6:.1f}M [e1]."),
    ])
    assert res["status"] == "answered"


def test_loop_returns_tool_errors_to_the_model(monkeypatch, session):
    def check_error(messages):
        last = messages[-1]["content"][0]
        assert last["is_error"] is True and "Invalid query" in last["content"]
        return text("The dataset has no column called Profit Margin, so I can't answer that.")

    res, _ = run_ask(monkeypatch, session, [
        tool_use("run_query", {"title": "x", "spec": {"measures": [{"field": "Profit Margin", "agg": "avg"}]}}),
        check_error,
    ])
    assert res["status"] == "answered" and res["evidence"] == []


def test_loop_step_limit(monkeypatch, session):
    from app.services import analyst

    script = [tool_use("field_values", {"field": "Region"}, i=f"t{i}") for i in range(analyst.MAX_TURNS)]
    res, _ = run_ask(monkeypatch, session, script)
    assert res["status"] == "incomplete"

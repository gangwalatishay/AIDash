"""The only capabilities the AI analyst has. Each tool runs inside the caller's dataset context (tenant-scoped,
read-only) and goes through the same validator as dashboard widgets: the model never sees or writes SQL.

Every successful call adds an evidence item (query spec + full result) to the session ledger; the final answer is
checked against that ledger (``grounding``).
"""

from __future__ import annotations

import json
import math
from typing import Any

from app.engine.analytics import query as q
from app.engine.analytics.duck import QueryError, QueryTimeout
from app.engine.intel.finance import analyze_finance
from app.engine.intel.inventory import analyze_inventory
from app.engine.intel.sales import analyze_sales
from app.engine.semantic.roles import ROLES, RoleMapping

MAX_ROWS_TO_MODEL = 60
MAX_QUERIES = 12

SPEC_HELP = """A query spec is JSON:
{"dimensions": [{"field": "<column>", "granularity": "year|quarter|month|week|day"?}],   // 0-4 group-by fields; granularity only for dates
 "measures": [{"field": "<column>", "agg": "sum|avg|count|count_distinct|min|max|median"} | {"calc": "<aggregate calculated field>"} | {"agg": "count"}],
 "filters": [{"field": "<column>", "op": "in|not_in", "values": [...]}
           | {"field": "<column>", "op": "eq|neq|gt|gte|lt|lte", "value": x}
           | {"field": "<column>", "op": "between", "value": [min, max]}
           | {"field": "<date column>", "op": "date_range", "value": {"from": "YYYY-MM-DD", "to": "YYYY-MM-DD"}}   // inclusive
           | {"field": "<column>", "op": "contains|starts_with", "value": "text"} | {"field": "<column>", "op": "is_null|not_null"}],
 "sort": [{"by": "d0|m0|m1...", "dir": "asc|desc"}],   // d0 = first dimension, m0 = first measure
 "limit": 1-200}
Results come back as rows: dimension values first, then measures, in spec order."""

TOOLS: list[dict[str, Any]] = [
    {"name": "run_query",
     "description": "Run an aggregate query on the dataset and get the result rows. This is the only way to get "
                    "numbers. " + SPEC_HELP,
     "input_schema": {"type": "object", "properties": {
         "title": {"type": "string", "description": "Short plain-English title of what this query measures."},
         "spec": {"type": "object", "description": "The query spec."}}, "required": ["title", "spec"]}},
    {"name": "field_values",
     "description": "List distinct values of a column (most frequent first), optionally filtered by a search text. Use it "
                    "to find the exact spelling of a value before filtering on it.",
     "input_schema": {"type": "object", "properties": {"field": {"type": "string"}, "search": {"type": "string"}},
                      "required": ["field"]}},
    {"name": "calculate",
     "description": "Do arithmetic on numbers you already received. Operands must reference cells of earlier results "
                    "({\"evidence\": \"e1\", \"row\": 0, \"column\": 1}, 0-based) or earlier calculations "
                    "({\"calc\": \"c1\"}). Operations: percent_change (from first to second), difference (second minus "
                    "first), ratio (first / second), share (first / sum of all), sum, average. Use it for every derived "
                    "figure (growth rates, shares, differences) you state in your answer.",
     "input_schema": {"type": "object", "properties": {
         "op": {"type": "string", "enum": ["percent_change", "difference", "ratio", "share", "sum", "average"]},
         "operands": {"type": "array", "items": {"type": "object"}, "minItems": 1, "maxItems": 50},
         "label": {"type": "string"}}, "required": ["op", "operands"]}},
    {"name": "business_findings",
     "description": "Get the platform's pre-computed findings for a business module (sales, inventory or finance): headline "
                    "figures, changes vs the previous period, top movers, risks. Good for broad questions like 'how is the "
                    "business doing?'.",
     "input_schema": {"type": "object", "properties": {"module": {"type": "string", "enum": ["sales", "inventory", "finance"]}},
                      "required": ["module"]}},
]


class ToolError(Exception):
    pass


class AnalystSession:
    def __init__(self, ctx: q.DatasetContext, roles: RoleMapping, currency: str = ""):
        self.ctx = ctx
        self.roles = roles
        self.currency = currency
        self.evidence: list[dict[str, Any]] = []
        self.calcs: list[dict[str, Any]] = []
        self.queries = 0

    # ------------------------------------------------------------------ context for the system prompt
    def describe(self, dataset_name: str, profile: dict[str, Any] | None) -> str:
        role_of = {v["column"]: k for k, v in self.roles.roles.items() if v.get("column")}
        prof = {c["name"]: c for c in (profile or {}).get("columns", [])}
        lines = [f'Dataset: "{dataset_name}", {(profile or {}).get("row_count", "?")} rows.', "Columns:"]
        for c in self.ctx.schema:
            p = prof.get(c["name"], {})
            extra = []
            if c["name"] in role_of:
                extra.append(f"business role: {ROLES[role_of[c['name']]].label}")
            if p.get("min") is not None and c["type"] in ("date", "datetime"):
                extra.append(f"from {p['min']} to {p['max']}")
            if p.get("distinct_count"):
                extra.append(f"~{p['distinct_count']} distinct")
            lines.append(f'- "{c["name"]}" ({c["type"]}){": " + ", ".join(extra) if extra else ""}')
        aggs = [c for c in self.ctx.calc_fields if c.get("kind") == "aggregate"]
        rows = [c for c in self.ctx.calc_fields if c.get("kind") != "aggregate"]
        if rows:
            lines.append("Row-level calculated fields (usable like columns): " + ", ".join(f'"{c["name"]}"' for c in rows))
        if aggs:
            lines.append("Aggregate calculated metrics (use as {\"calc\": name}): "
                         + ", ".join(f'"{c["name"]}" = {c["expression"]}' for c in aggs))
        if self.currency:
            lines.append(f"Money amounts are in {self.currency}.")
        return "\n".join(lines)

    # ------------------------------------------------------------------ dispatch
    def execute(self, name: str, args: dict[str, Any]) -> str:
        try:
            if name == "run_query":
                return self._run_query(args)
            if name == "field_values":
                return self._field_values(args)
            if name == "calculate":
                return self._calculate(args)
            if name == "business_findings":
                return self._findings(args)
            raise ToolError(f"Unknown tool '{name}'.")
        except q.SpecError as e:
            raise ToolError(f"Invalid query: {e}") from e
        except QueryTimeout as e:
            raise ToolError("The query took too long. Aggregate more (fewer dimensions, coarser dates) or filter.") from e
        except QueryError as e:
            raise ToolError(f"Query failed: {e}") from e

    def _add(self, kind: str, title: str, payload: dict[str, Any]) -> dict[str, Any]:
        ev = {"id": f"e{len(self.evidence) + 1}", "kind": kind, "title": title[:200], **payload}
        self.evidence.append(ev)
        return ev

    def _run_query(self, args: dict[str, Any]) -> str:
        spec = args.get("spec")
        if not isinstance(spec, dict):
            raise ToolError("'spec' must be an object.")
        self.queries += 1
        if self.queries > MAX_QUERIES:
            raise ToolError(f"Query budget used up ({MAX_QUERIES}). Answer with the results you have.")
        allowed = {"dimensions", "measures", "filters", "sort", "limit", "breakdown"}
        spec = {k: v for k, v in spec.items() if k in allowed}
        spec["limit"] = max(1, min(int(spec.get("limit") or 50), 200))
        res = q.run_aggregate(self.ctx, spec)
        ev = self._add("query", str(args.get("title") or "Query"), {"spec": spec, "fields": res["fields"], "rows": res["rows"],
                                                                    "truncated": res.get("truncated", False)})
        cols = [(f"{f['field']} by {f['granularity']}" if f.get("granularity") else f["field"]) if f["kind"] in ("dimension", "breakdown")
                else f"{f.get('agg') or 'value'}({f.get('field') or f.get('calc') or 'rows'})" for f in res["fields"]]
        shown = res["rows"][:MAX_ROWS_TO_MODEL]
        note = ""
        if len(res["rows"]) > MAX_ROWS_TO_MODEL:
            note = f" Showing the first {MAX_ROWS_TO_MODEL} of {len(res['rows'])} rows."
        elif res.get("truncated"):
            note = " More rows exist beyond the limit."
        return json.dumps({"evidence_id": ev["id"], "columns": cols, "rows": shown, "row_count": len(res["rows"]), "note": note.strip()},
                          default=str)

    def _field_values(self, args: dict[str, Any]) -> str:
        field = str(args.get("field") or "")
        res = q.field_values(self.ctx, field, (args.get("search") or None), None, 50)
        values = [v["value"] for v in res.get("values", [])[:50]]
        self._add("values", f"Values of {field}", {"field": field, "values": values})
        return json.dumps({"field": field, "values": values}, default=str)

    def _cell(self, ref: dict[str, Any]) -> float:
        if "calc" in ref:
            c = next((c for c in self.calcs if c["id"] == ref["calc"]), None)
            if c is None:
                raise ToolError(f"Unknown calculation '{ref['calc']}'.")
            return float(c["result"])
        ev = next((e for e in self.evidence if e["id"] == ref.get("evidence")), None)
        if ev is None or ev["kind"] != "query":
            raise ToolError(f"Unknown query result '{ref.get('evidence')}'.")
        try:
            v = ev["rows"][int(ref.get("row", -1))][int(ref.get("column", -1))]
        except (IndexError, ValueError, TypeError) as e:
            raise ToolError(f"No cell row {ref.get('row')}, column {ref.get('column')} in {ev['id']}.") from e
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise ToolError(f"Cell row {ref.get('row')}, column {ref.get('column')} of {ev['id']} is not a number.")
        return float(v)

    def _calculate(self, args: dict[str, Any]) -> str:
        op = args.get("op")
        refs = args.get("operands") or []
        if not isinstance(refs, list) or not refs or not all(isinstance(r, dict) for r in refs):
            raise ToolError("'operands' must be a list of cell references.")
        vals = [self._cell(r) for r in refs]
        if op in ("percent_change", "difference", "ratio") and len(vals) != 2:
            raise ToolError(f"{op} needs exactly two operands.")
        if op == "percent_change":
            if vals[0] == 0:
                raise ToolError("Percent change from zero is undefined.")
            result = (vals[1] - vals[0]) / abs(vals[0])
        elif op == "difference":
            result = vals[1] - vals[0]
        elif op == "ratio":
            if vals[1] == 0:
                raise ToolError("Division by zero.")
            result = vals[0] / vals[1]
        elif op == "share":
            tot = sum(vals)
            if tot == 0:
                raise ToolError("The total is zero.")
            result = vals[0] / tot
        elif op == "sum":
            result = sum(vals)
        elif op == "average":
            result = sum(vals) / len(vals)
        else:
            raise ToolError(f"Unknown operation '{op}'.")
        if not math.isfinite(result):
            raise ToolError("The result is not a finite number.")
        c = {"id": f"c{len(self.calcs) + 1}", "op": op, "operands": refs, "inputs": vals, "result": result,
             "label": str(args.get("label") or op)[:120]}
        self.calcs.append(c)
        shown = {"calc_id": c["id"], "result": result}
        if op in ("percent_change", "ratio", "share"):
            shown["as_percent"] = round(result * 100, 4)
        return json.dumps(shown)

    def _findings(self, args: dict[str, Any]) -> str:
        mod = args.get("module")
        fn = {"sales": analyze_sales, "inventory": analyze_inventory, "finance": analyze_finance}.get(str(mod))
        if fn is None:
            raise ToolError("module must be sales, inventory or finance.")
        r = fn(self.ctx, self.roles, currency=self.currency)  # type: ignore[operator]
        if r.get("status") != "ready":
            return json.dumps({"status": r.get("status"), "message": r.get("message")})
        keep = {k: r.get(k) for k in ("period", "kpis", "findings", "assumptions", "limitations", "ageing", "budget", "targets")
                if r.get(k) is not None}
        for k in keep.get("kpis") or []:
            k.pop("evidence", None)
        ev = self._add("module", f"{mod} findings", {"module": mod, "result": keep})
        return json.dumps({"evidence_id": ev["id"], **keep}, default=str)

    # ------------------------------------------------------------------ grounding sources
    def grounding_values(self) -> list[float]:
        from app.engine.analyst.grounding import collect_values

        vals: list[float] = []
        for e in self.evidence:
            collect_values(e.get("rows") if e["kind"] == "query" else e.get("values") if e["kind"] == "values"
                           else e.get("result"), vals)
        for c in self.calcs:
            vals.append(c["result"])
        return vals

"""Safe, Excel-like formula language for calculated fields.

Formulas are tokenized and parsed into an AST by a hand-written recursive-descent parser, type
checked against the dataset schema, and compiled into a DuckDB SQL expression from a fixed
whitelist of functions. Nothing is ever evaluated with ``eval`` and user text never reaches SQL
except as bound/escaped literals and quoted identifiers.

Examples::

    ([Revenue] - [Cost]) / [Revenue]
    SUM([Revenue]) / COUNTD([Order ID])
    IF([Region] = "West", [Sales] * 1.1, [Sales])
    DATEDIFF([Order Date], [Ship Date], "day")
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from app.engine.analytics.duck import quote_ident, quote_literal

MAX_LEN = 2000
MAX_DEPTH = 40
MAX_TOKENS = 600

NUMBER, STRING, BOOLEAN, DATE, ANY = "number", "string", "boolean", "date", "any"


class FormulaError(Exception):
    def __init__(self, message: str, position: int | None = None):
        super().__init__(message)
        self.message = message
        self.position = position


# ---------------------------------------------------------------- lexer


@dataclass
class Token:
    kind: str  # num str field ident op lparen rparen comma eof
    value: Any
    pos: int


_OPS = ["<=", ">=", "<>", "!=", "==", "+", "-", "*", "/", "^", "&", "=", "<", ">"]
_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_\.]*")
_NUM_RE = re.compile(r"(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?")


def tokenize(src: str) -> list[Token]:
    if len(src) > MAX_LEN:
        raise FormulaError(f"Formula is too long (max {MAX_LEN} characters).")
    toks: list[Token] = []
    i, n = 0, len(src)
    while i < n:
        ch = src[i]
        if ch.isspace():
            i += 1
            continue
        if ch == "[":
            j = i + 1
            buf = []
            while j < n:
                if src[j] == "]":
                    if j + 1 < n and src[j + 1] == "]":
                        buf.append("]")
                        j += 2
                        continue
                    break
                buf.append(src[j])
                j += 1
            if j >= n:
                raise FormulaError("Unclosed field reference: missing ']'.", i)
            name = "".join(buf).strip()
            if not name:
                raise FormulaError("Empty field reference '[]'.", i)
            toks.append(Token("field", name, i))
            i = j + 1
            continue
        if ch in "\"'":
            q = ch
            j = i + 1
            buf = []
            while j < n:
                if src[j] == q:
                    if j + 1 < n and src[j + 1] == q:
                        buf.append(q)
                        j += 2
                        continue
                    break
                buf.append(src[j])
                j += 1
            if j >= n:
                raise FormulaError("Unclosed text literal.", i)
            toks.append(Token("str", "".join(buf), i))
            i = j + 1
            continue
        m = _NUM_RE.match(src, i)
        if m and (ch.isdigit() or ch == "."):
            text = m.group(0)
            toks.append(Token("num", float(text) if any(c in text for c in ".eE") else int(text), i))
            i = m.end()
            continue
        m = _IDENT_RE.match(src, i)
        if m:
            toks.append(Token("ident", m.group(0), i))
            i = m.end()
            continue
        if ch == "(":
            toks.append(Token("lparen", ch, i))
            i += 1
            continue
        if ch == ")":
            toks.append(Token("rparen", ch, i))
            i += 1
            continue
        if ch in ",;":
            toks.append(Token("comma", ch, i))
            i += 1
            continue
        for op in _OPS:
            if src.startswith(op, i):
                toks.append(Token("op", op, i))
                i += len(op)
                break
        else:
            raise FormulaError(f"Unexpected character '{ch}'.", i)
        if len(toks) > MAX_TOKENS:
            raise FormulaError("Formula is too complex.")
    toks.append(Token("eof", None, n))
    return toks


# ---------------------------------------------------------------- AST


@dataclass
class Node:
    pos: int


@dataclass
class Num(Node):
    value: float | int


@dataclass
class Str(Node):
    value: str


@dataclass
class Bool(Node):
    value: bool


@dataclass
class Null(Node):
    pass


@dataclass
class FieldRef(Node):
    name: str


@dataclass
class Unary(Node):
    op: str
    operand: Node


@dataclass
class Binary(Node):
    op: str
    left: Node
    right: Node


@dataclass
class Call(Node):
    name: str
    args: list[Node] = field(default_factory=list)


# ---------------------------------------------------------------- parser


class Parser:
    def __init__(self, tokens: list[Token]):
        self.toks = tokens
        self.i = 0
        self.depth = 0

    def peek(self) -> Token:
        return self.toks[self.i]

    def next(self) -> Token:
        t = self.toks[self.i]
        self.i += 1
        return t

    def accept_op(self, *ops: str) -> Token | None:
        t = self.peek()
        if t.kind == "op" and t.value in ops:
            self.i += 1
            return t
        return None

    def accept_kw(self, kw: str) -> Token | None:
        t = self.peek()
        if t.kind == "ident" and t.value.upper() == kw and not (self.toks[self.i + 1].kind == "lparen"):
            self.i += 1
            return t
        return None

    def parse(self) -> Node:
        if self.peek().kind == "eof":
            raise FormulaError("Formula is empty.", 0)
        node = self.or_()
        t = self.peek()
        if t.kind != "eof":
            raise FormulaError(f"Unexpected '{t.value}'.", t.pos)
        return node

    def _enter(self, pos: int) -> None:
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise FormulaError("Formula is nested too deeply.", pos)

    def or_(self) -> Node:
        left = self.and_()
        while (t := self.accept_kw("OR")) is not None:
            left = Binary(t.pos, "OR", left, self.and_())
        return left

    def and_(self) -> Node:
        left = self.not_()
        while (t := self.accept_kw("AND")) is not None:
            left = Binary(t.pos, "AND", left, self.not_())
        return left

    def not_(self) -> Node:
        t = self.accept_kw("NOT")
        if t is not None:
            self._enter(t.pos)
            node = Unary(t.pos, "NOT", self.not_())
            self.depth -= 1
            return node
        return self.comparison()

    def comparison(self) -> Node:
        left = self.concat()
        t = self.accept_op("=", "==", "<>", "!=", "<", ">", "<=", ">=")
        if t is not None:
            op = {"==": "=", "!=": "<>"}.get(t.value, t.value)
            left = Binary(t.pos, op, left, self.concat())
            if self.peek().kind == "op" and self.peek().value in ("=", "<>", "<", ">", "<=", ">=", "!=", "=="):
                raise FormulaError("Chained comparisons are not supported; use AND.", self.peek().pos)
        return left

    def concat(self) -> Node:
        left = self.additive()
        while (t := self.accept_op("&")) is not None:
            left = Binary(t.pos, "&", left, self.additive())
        return left

    def additive(self) -> Node:
        left = self.mult()
        while (t := self.accept_op("+", "-")) is not None:
            left = Binary(t.pos, t.value, left, self.mult())
        return left

    def mult(self) -> Node:
        left = self.unary()
        while (t := self.accept_op("*", "/")) is not None:
            left = Binary(t.pos, t.value, left, self.unary())
        return left

    def unary(self) -> Node:
        t = self.accept_op("-", "+")
        if t is not None:
            self._enter(t.pos)
            node = Unary(t.pos, t.value, self.unary())
            self.depth -= 1
            return node
        return self.power()

    def power(self) -> Node:
        base = self.primary()
        t = self.accept_op("^")
        if t is not None:
            return Binary(t.pos, "^", base, self.unary())
        return base

    def primary(self) -> Node:
        t = self.next()
        if t.kind == "num":
            return Num(t.pos, t.value)
        if t.kind == "str":
            return Str(t.pos, t.value)
        if t.kind == "field":
            return FieldRef(t.pos, t.value)
        if t.kind == "lparen":
            self._enter(t.pos)
            node = self.or_()
            self.depth -= 1
            if self.next().kind != "rparen":
                raise FormulaError("Missing closing parenthesis ')'.", t.pos)
            return node
        if t.kind == "ident":
            up = t.value.upper()
            if self.peek().kind == "lparen":
                self.next()
                self._enter(t.pos)
                args: list[Node] = []
                if self.peek().kind != "rparen":
                    while True:
                        args.append(self.or_())
                        if self.peek().kind == "comma":
                            self.next()
                            continue
                        break
                close = self.next()
                self.depth -= 1
                if close.kind != "rparen":
                    raise FormulaError(f"Missing ')' after arguments of {up}.", close.pos)
                return Call(t.pos, up, args)
            if up == "TRUE":
                return Bool(t.pos, True)
            if up == "FALSE":
                return Bool(t.pos, False)
            if up == "NULL":
                return Null(t.pos)
            if up in ("AND", "OR", "NOT"):
                raise FormulaError(f"Unexpected '{t.value}'.", t.pos)
            # bare identifiers are allowed as field references (e.g. Revenue)
            return FieldRef(t.pos, t.value)
        if t.kind == "eof":
            raise FormulaError("Formula ended unexpectedly.", t.pos)
        raise FormulaError(f"Unexpected '{t.value}'.", t.pos)


def parse(src: str) -> Node:
    return Parser(tokenize(src)).parse()


# ---------------------------------------------------------------- functions


@dataclass
class Fn:
    min_args: int
    max_args: int | None
    ret: str | Callable[[list[str]], str]
    sql: Callable[[list[str], list[Node]], str]
    arg_types: list[str] | None = None  # per-arg expected type (last repeats)
    aggregate: bool = False
    literal_args: tuple[int, ...] = ()  # arguments that must be string literals (e.g. units)


DATE_UNITS = {"year", "quarter", "month", "week", "day", "hour", "minute", "second"}


def _unit(nodes: list[Node], idx: int, fname: str) -> str:
    n = nodes[idx]
    if not isinstance(n, Str) or n.value.lower() not in DATE_UNITS:
        raise FormulaError(f"{fname} expects a unit like \"day\", \"month\" or \"year\".", n.pos)
    return n.value.lower()


def _same(types: list[str]) -> str:
    known = [t for t in types if t != ANY]
    return known[0] if known else ANY


FUNCTIONS: dict[str, Fn] = {
    # numeric
    "ABS": Fn(1, 1, NUMBER, lambda a, n: f"abs({a[0]})", [NUMBER]),
    "ROUND": Fn(1, 2, NUMBER, lambda a, n: f"round({a[0]}, CAST({a[1] if len(a) > 1 else 0} AS INTEGER))", [NUMBER]),
    "CEILING": Fn(1, 1, NUMBER, lambda a, n: f"ceil({a[0]})", [NUMBER]),
    "CEIL": Fn(1, 1, NUMBER, lambda a, n: f"ceil({a[0]})", [NUMBER]),
    "FLOOR": Fn(1, 1, NUMBER, lambda a, n: f"floor({a[0]})", [NUMBER]),
    "SQRT": Fn(1, 1, NUMBER, lambda a, n: f"(CASE WHEN {a[0]} >= 0 THEN sqrt({a[0]}) END)", [NUMBER]),
    "POWER": Fn(2, 2, NUMBER, lambda a, n: f"pow({a[0]}, {a[1]})", [NUMBER]),
    "EXP": Fn(1, 1, NUMBER, lambda a, n: f"exp({a[0]})", [NUMBER]),
    "LN": Fn(1, 1, NUMBER, lambda a, n: f"(CASE WHEN {a[0]} > 0 THEN ln({a[0]}) END)", [NUMBER]),
    "LOG10": Fn(1, 1, NUMBER, lambda a, n: f"(CASE WHEN {a[0]} > 0 THEN log10({a[0]}) END)", [NUMBER]),
    "LOG": Fn(1, 2, NUMBER, lambda a, n: (f"(CASE WHEN {a[0]} > 0 THEN ln({a[0]}) / NULLIF(ln({a[1]}), 0) END)"
                                         if len(a) > 1 else f"(CASE WHEN {a[0]} > 0 THEN log10({a[0]}) END)"), [NUMBER]),
    "MOD": Fn(2, 2, NUMBER, lambda a, n: f"({a[0]} % NULLIF({a[1]}, 0))", [NUMBER]),
    "SIGN": Fn(1, 1, NUMBER, lambda a, n: f"sign({a[0]})", [NUMBER]),
    "DIVIDE": Fn(2, 3, NUMBER, lambda a, n: (f"COALESCE(({a[0]}) / NULLIF({a[1]}, 0), {a[2]})" if len(a) > 2
                                             else f"(({a[0]}) / NULLIF({a[1]}, 0))"), [NUMBER]),
    "GREATEST": Fn(2, None, lambda t: _same(t), lambda a, n: f"greatest({', '.join(a)})"),
    "LEAST": Fn(2, None, lambda t: _same(t), lambda a, n: f"least({', '.join(a)})"),
    # logical
    "IF": Fn(2, 3, lambda t: _same(t[1:]), lambda a, n: f"(CASE WHEN {a[0]} THEN {a[1]} ELSE {a[2] if len(a) > 2 else 'NULL'} END)",
             [BOOLEAN, ANY, ANY]),
    "AND": Fn(1, None, BOOLEAN, lambda a, n: "(" + " AND ".join(a) + ")", [BOOLEAN]),
    "OR": Fn(1, None, BOOLEAN, lambda a, n: "(" + " OR ".join(a) + ")", [BOOLEAN]),
    "NOT": Fn(1, 1, BOOLEAN, lambda a, n: f"(NOT {a[0]})", [BOOLEAN]),
    "ISNULL": Fn(1, 1, BOOLEAN, lambda a, n: f"({a[0]} IS NULL)"),
    "ISBLANK": Fn(1, 1, BOOLEAN, lambda a, n: f"({a[0]} IS NULL)"),
    "IFNULL": Fn(2, 2, lambda t: _same(t), lambda a, n: f"COALESCE({a[0]}, {a[1]})"),
    "COALESCE": Fn(1, None, lambda t: _same(t), lambda a, n: f"COALESCE({', '.join(a)})"),
    "NULLIF": Fn(2, 2, lambda t: _same(t[:1]), lambda a, n: f"NULLIF({a[0]}, {a[1]})"),
    # text
    "UPPER": Fn(1, 1, STRING, lambda a, n: f"upper(CAST({a[0]} AS VARCHAR))"),
    "LOWER": Fn(1, 1, STRING, lambda a, n: f"lower(CAST({a[0]} AS VARCHAR))"),
    "TRIM": Fn(1, 1, STRING, lambda a, n: f"trim(CAST({a[0]} AS VARCHAR))"),
    "LEN": Fn(1, 1, NUMBER, lambda a, n: f"length(CAST({a[0]} AS VARCHAR))"),
    "LENGTH": Fn(1, 1, NUMBER, lambda a, n: f"length(CAST({a[0]} AS VARCHAR))"),
    "LEFT": Fn(2, 2, STRING, lambda a, n: f"left(CAST({a[0]} AS VARCHAR), CAST({a[1]} AS INTEGER))", [ANY, NUMBER]),
    "RIGHT": Fn(2, 2, STRING, lambda a, n: f"right(CAST({a[0]} AS VARCHAR), CAST({a[1]} AS INTEGER))", [ANY, NUMBER]),
    "CONCAT": Fn(1, None, STRING, lambda a, n: "concat(" + ", ".join(f"CAST({x} AS VARCHAR)" for x in a) + ")"),
    "CONTAINS": Fn(2, 2, BOOLEAN, lambda a, n: f"(strpos(lower(CAST({a[0]} AS VARCHAR)), lower(CAST({a[1]} AS VARCHAR))) > 0)"),
    "STARTSWITH": Fn(2, 2, BOOLEAN, lambda a, n: f"starts_with(CAST({a[0]} AS VARCHAR), CAST({a[1]} AS VARCHAR))"),
    "SUBSTITUTE": Fn(3, 3, STRING, lambda a, n: f"replace(CAST({a[0]} AS VARCHAR), CAST({a[1]} AS VARCHAR), CAST({a[2]} AS VARCHAR))"),
    "TEXT": Fn(1, 1, STRING, lambda a, n: f"CAST({a[0]} AS VARCHAR)"),
    "VALUE": Fn(1, 1, NUMBER, lambda a, n: f"TRY_CAST({a[0]} AS DOUBLE)"),
    # dates
    "YEAR": Fn(1, 1, NUMBER, lambda a, n: f"year({a[0]})", [DATE]),
    "QUARTER": Fn(1, 1, NUMBER, lambda a, n: f"quarter({a[0]})", [DATE]),
    "MONTH": Fn(1, 1, NUMBER, lambda a, n: f"month({a[0]})", [DATE]),
    "DAY": Fn(1, 1, NUMBER, lambda a, n: f"day({a[0]})", [DATE]),
    "WEEK": Fn(1, 1, NUMBER, lambda a, n: f"week({a[0]})", [DATE]),
    "WEEKDAY": Fn(1, 1, NUMBER, lambda a, n: f"(dayofweek({a[0]}) + 1)", [DATE]),
    "HOUR": Fn(1, 1, NUMBER, lambda a, n: f"hour({a[0]})", [DATE]),
    "TODAY": Fn(0, 0, DATE, lambda a, n: "current_date"),
    "NOW": Fn(0, 0, DATE, lambda a, n: "CAST(now() AS TIMESTAMP)"),
    "DATE": Fn(3, 3, DATE, lambda a, n: f"TRY_CAST(make_date(CAST({a[0]} AS BIGINT), CAST({a[1]} AS BIGINT), CAST({a[2]} AS BIGINT)) AS DATE)", [NUMBER]),
    "DATEDIFF": Fn(3, 3, NUMBER, lambda a, n: f"date_diff('{_unit(n, 2, 'DATEDIFF')}', {a[0]}, {a[1]})", [DATE, DATE, STRING], literal_args=(2,)),
    "DATEADD": Fn(3, 3, DATE, lambda a, n: f"({a[0]} + to_{_unit(n, 2, 'DATEADD')}s(CAST({a[1]} AS INTEGER)))".replace("to_quarters(", "to_months(3 * ").replace("to_weeks(", "to_days(7 * "), [DATE, NUMBER, STRING], literal_args=(2,)),
    "DATETRUNC": Fn(2, 2, DATE, lambda a, n: f"date_trunc('{_unit(n, 0, 'DATETRUNC')}', {a[1]})", [STRING, DATE], literal_args=(0,)),
    # aggregates
    "SUM": Fn(1, 1, NUMBER, lambda a, n: f"sum({a[0]})", [NUMBER], aggregate=True),
    "AVG": Fn(1, 1, NUMBER, lambda a, n: f"avg({a[0]})", [NUMBER], aggregate=True),
    "AVERAGE": Fn(1, 1, NUMBER, lambda a, n: f"avg({a[0]})", [NUMBER], aggregate=True),
    "MEDIAN": Fn(1, 1, NUMBER, lambda a, n: f"median({a[0]})", [NUMBER], aggregate=True),
    "STDEV": Fn(1, 1, NUMBER, lambda a, n: f"stddev_samp({a[0]})", [NUMBER], aggregate=True),
    "COUNT": Fn(0, 1, NUMBER, lambda a, n: f"count({a[0]})" if a else "count(*)", aggregate=True),
    "COUNTD": Fn(1, 1, NUMBER, lambda a, n: f"count(DISTINCT {a[0]})", aggregate=True),
    "COUNT_DISTINCT": Fn(1, 1, NUMBER, lambda a, n: f"count(DISTINCT {a[0]})", aggregate=True),
    "MIN": Fn(1, None, lambda t: _same(t), lambda a, n: f"min({a[0]})" if len(a) == 1 else f"least({', '.join(a)})", aggregate=True),
    "MAX": Fn(1, None, lambda t: _same(t), lambda a, n: f"max({a[0]})" if len(a) == 1 else f"greatest({', '.join(a)})", aggregate=True),
}
AGGREGATES = {k for k, v in FUNCTIONS.items() if v.aggregate}


# ---------------------------------------------------------------- compiler


def field_kind(sem_type: str) -> str:
    if sem_type in ("integer", "float", "currency", "percentage", "latitude", "longitude", "year"):
        return NUMBER
    if sem_type in ("date", "datetime"):
        return DATE
    if sem_type == "boolean":
        return BOOLEAN
    return STRING


@dataclass
class CompiledFormula:
    sql: str
    result_type: str
    kind: str  # row | aggregate
    references: set[str]


@dataclass
class FieldInfo:
    """A field visible to formulas: a physical column or a row-level calculated field."""

    type: str  # number|string|boolean|date
    sql: str | None = None  # SQL for calc fields; physical columns use quoted identifier
    formula: str | None = None


class Compiler:
    def __init__(self, fields: dict[str, FieldInfo], agg_filter: str | None = None):
        self.fields = {k: v for k, v in fields.items()}
        self.lower = {k.lower(): k for k in fields}
        self.agg_filter = agg_filter
        self.refs: set[str] = set()

    def compile(self, node: Node) -> CompiledFormula:
        sql, typ, has_agg, bare = self._c(node, in_agg=False)
        if has_agg and bare:
            name = sorted(bare)[0]
            raise FormulaError(
                f"[{name}] is used outside an aggregation. Wrap it in SUM([{name}]), AVG([{name}]) etc., "
                "or remove the aggregation to make a row-level formula.", node.pos)
        return CompiledFormula(sql=sql, result_type=typ, kind="aggregate" if has_agg else "row", references=self.refs)

    def _resolve(self, name: str, pos: int) -> str:
        if name in self.fields:
            return name
        k = self.lower.get(name.lower())
        if k is None:
            raise FormulaError(f"Unknown field [{name}].", pos)
        return k

    # returns (sql, type, contains_aggregate, set_of_bare_field_refs_outside_aggregates)
    def _c(self, node: Node, in_agg: bool) -> tuple[str, str, bool, set[str]]:
        if isinstance(node, Num):
            v = node.value
            if isinstance(v, float) and (math.isinf(v) or math.isnan(v)):
                raise FormulaError("Invalid number.", node.pos)
            return (f"CAST({float(v)!r} AS DOUBLE)" if isinstance(v, float) else str(int(v))), NUMBER, False, set()
        if isinstance(node, Str):
            return quote_literal(node.value), STRING, False, set()
        if isinstance(node, Bool):
            return ("TRUE" if node.value else "FALSE"), BOOLEAN, False, set()
        if isinstance(node, Null):
            return "NULL", ANY, False, set()
        if isinstance(node, FieldRef):
            name = self._resolve(node.name, node.pos)
            self.refs.add(name)
            info = self.fields[name]
            sql = f"({info.sql})" if info.sql else quote_ident(name)
            return sql, info.type, False, (set() if in_agg else {name})
        if isinstance(node, Unary):
            s, t, a, b = self._c(node.operand, in_agg)
            if node.op == "NOT":
                self._expect(t, BOOLEAN, node.pos, "NOT")
                return f"(NOT {s})", BOOLEAN, a, b
            self._expect(t, NUMBER, node.pos, f"unary '{node.op}'")
            return f"({node.op}{s})", NUMBER, a, b
        if isinstance(node, Binary):
            ls, lt, la, lb = self._c(node.left, in_agg)
            rs, rt, ra, rb = self._c(node.right, in_agg)
            agg, bare = la or ra, lb | rb
            op = node.op
            if op in ("+", "-", "*", "/", "^"):
                if op in ("+", "-") and lt == DATE and rt == NUMBER:
                    return f"({ls} {op} to_days(CAST({rs} AS INTEGER)))", DATE, agg, bare
                if op == "-" and lt == DATE and rt == DATE:
                    return f"date_diff('day', {rs}, {ls})", NUMBER, agg, bare
                self._expect(lt, NUMBER, node.pos, f"'{op}'")
                self._expect(rt, NUMBER, node.pos, f"'{op}'")
                if op == "/":
                    return f"(CAST({ls} AS DOUBLE) / NULLIF({rs}, 0))", NUMBER, agg, bare
                if op == "^":
                    return f"pow({ls}, {rs})", NUMBER, agg, bare
                return f"({ls} {op} {rs})", NUMBER, agg, bare
            if op == "&":
                return f"(CAST({ls} AS VARCHAR) || CAST({rs} AS VARCHAR))", STRING, agg, bare
            if op in ("AND", "OR"):
                self._expect(lt, BOOLEAN, node.pos, op)
                self._expect(rt, BOOLEAN, node.pos, op)
                return f"({ls} {op} {rs})", BOOLEAN, agg, bare
            # comparison
            if ANY not in (lt, rt) and lt != rt:
                if {lt, rt} == {DATE, STRING}:
                    ls = f"CAST({ls} AS TIMESTAMP)" if lt == DATE else ls
                    rs = f"TRY_CAST({rs} AS TIMESTAMP)" if rt == STRING else f"CAST({rs} AS TIMESTAMP)"
                    ls = ls if lt == DATE else f"TRY_CAST({ls} AS TIMESTAMP)"
                else:
                    raise FormulaError(f"Cannot compare {lt} with {rt}.", node.pos)
            return f"({ls} {op} {rs})", BOOLEAN, agg, bare
        if isinstance(node, Call):
            fn = FUNCTIONS.get(node.name)
            if fn is None:
                close = [k for k in FUNCTIONS if k.startswith(node.name[:3])][:3]
                hint = f" Did you mean {', '.join(close)}?" if close else ""
                raise FormulaError(f"Unknown function {node.name}.{hint}", node.pos)
            nargs = len(node.args)
            if nargs < fn.min_args or (fn.max_args is not None and nargs > fn.max_args):
                expect = (f"{fn.min_args}" if fn.min_args == fn.max_args else
                          f"{fn.min_args}–{fn.max_args}" if fn.max_args else f"at least {fn.min_args}")
                raise FormulaError(f"{node.name} expects {expect} argument(s), got {nargs}.", node.pos)
            is_agg_call = fn.aggregate and not (node.name in ("MIN", "MAX") and nargs > 1)
            if is_agg_call and in_agg:
                raise FormulaError(f"Aggregations cannot be nested ({node.name} inside another aggregation).", node.pos)
            parts = []
            types = []
            agg = is_agg_call
            bare = set()
            for idx, arg in enumerate(node.args):
                if idx in fn.literal_args:
                    if not isinstance(arg, Str):
                        raise FormulaError(f"Argument {idx + 1} of {node.name} must be a text literal.", arg.pos)
                    parts.append(quote_literal(arg.value))
                    types.append(STRING)
                    continue
                s, t, a, b = self._c(arg, in_agg or is_agg_call)
                if fn.arg_types:
                    exp = fn.arg_types[min(idx, len(fn.arg_types) - 1)]
                    if exp != ANY:
                        self._expect(t, exp, arg.pos, node.name)
                parts.append(s)
                types.append(t)
                agg = agg or a
                bare |= b
            sql = fn.sql(parts, node.args)
            if is_agg_call and self.agg_filter:
                sql = f"{sql} FILTER (WHERE {self.agg_filter})"
            ret = fn.ret(types) if callable(fn.ret) else fn.ret
            return sql, ret, agg, bare
        raise FormulaError("Unsupported expression.", node.pos)

    @staticmethod
    def _expect(actual: str, expected: str, pos: int, ctx: str) -> None:
        if actual == ANY or expected == ANY or actual == expected:
            return
        raise FormulaError(f"{ctx} expects a {expected} value but got {actual}.", pos)


def compile_formula(src: str, fields: dict[str, FieldInfo], agg_filter: str | None = None) -> CompiledFormula:
    return Compiler(fields, agg_filter).compile(parse(src))


def build_field_env(schema: list[dict[str, Any]], calc_fields: list[dict[str, Any]],
                    exclude: str | None = None) -> dict[str, FieldInfo]:
    """Fields available to formulas: physical columns + row-level calculated fields (compiled in
    dependency order; cycles are reported as errors)."""
    env: dict[str, FieldInfo] = {c["name"]: FieldInfo(type=field_kind(c["type"])) for c in schema}
    pending = {cf["name"]: cf for cf in calc_fields if cf.get("kind") == "row" and cf["name"] != exclude}
    resolved_any = True
    while pending and resolved_any:
        resolved_any = False
        for name, cf in list(pending.items()):
            try:
                out = compile_formula(cf["expression"], env)
            except FormulaError:
                continue
            if out.kind == "row":
                env[name] = FieldInfo(type=out.result_type, sql=out.sql, formula=cf["expression"])
            pending.pop(name)
            resolved_any = True
    return env


def validate(src: str, schema: list[dict[str, Any]], calc_fields: list[dict[str, Any]],
             name: str | None = None) -> CompiledFormula:
    env = build_field_env(schema, calc_fields, exclude=name)
    result = compile_formula(src, env)
    if name and name in result.references:
        raise FormulaError("A calculated field cannot reference itself.")
    return result

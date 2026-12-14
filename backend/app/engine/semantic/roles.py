"""Business semantic layer: map dataset columns to business roles (revenue, product, stock on hand, due date…).

Every intelligence module, the AI analyst and the recommendation engine work in terms of roles, never raw column
names, so one analysis works for any spreadsheet layout. Inference is a transparent, rule-based scorer (column name
patterns + semantic type + profile); each mapping carries a confidence and a source ("auto" or "user") and users can
override it. Nothing here touches data values.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

NUMERIC = {"integer", "float", "currency", "percentage"}
TIME = {"date", "datetime"}
TEXTUAL = {"category", "text", "identifier", "geo_country", "geo_state", "geo_city", "boolean", "year"}
ENTITY = {"category", "text", "identifier"}
GEO = {"geo_country", "geo_state", "geo_city"}


@dataclass(frozen=True)
class RoleDef:
    key: str
    label: str
    group: str  # sales | inventory | finance | entity | time
    types: frozenset[str]
    patterns: tuple[str, ...]  # regexes on the normalised column name, strongest first
    exclude: tuple[str, ...] = ()
    description: str = ""


def _r(key: str, label: str, group: str, types: set[str], patterns: list[str], exclude: list[str] | None = None,
       description: str = "") -> RoleDef:
    return RoleDef(key, label, group, frozenset(types), tuple(patterns), tuple(exclude or []), description)


ROLES: dict[str, RoleDef] = {r.key: r for r in [
    # time
    _r("date", "Transaction date", "time", TIME,
       [r"^(order|invoice|transaction|sale|sales|posting|txn|bill|document|doc|entry|booking) ?date$", r"^date$",
        r"^(order|invoice|transaction|sale|posting) (date|time)", r"date", r"^(period|month|day|week)$"],
       ["due", "paid", "payment", "ship", "deliver", "hire", "birth", "expiry", "expir", "receiv", "last", "close",
        "start", "end", "created", "updated", "modified"],
       "When each transaction happened. Drives trends and period comparisons."),
    # sales measures
    _r("revenue", "Revenue", "sales", NUMERIC,
       [r"^(net |gross |total )?(revenue|sales|turnover)( amount| value| \(.*\))?$", r"^(line |order |invoice )?(total|amount|value)$",
        r"revenue", r"sales( amount| value)?$", r"^amount$", r"turnover"],
       ["cost", "profit", "margin", "budget", "target", "quota", "plan", "forecast", "tax", "discount", "price",
        "count", "qty", "quantity", "units", "due", "outstanding", "balance", "paid", "expense", "%", "rate",
        "growth", "per", "avg", "average"],
       "Money received from sales (one value per row)."),
    _r("cost", "Cost of goods", "sales", NUMERIC,
       [r"^(cogs|cost of (goods|sales)( sold)?)$", r"^(total |line )?cost$", r"cogs", r"cost of"],
       ["unit cost", "per unit", "budget", "center", "centre", "%", "price"],
       "Cost of the goods sold in each row (not per unit)."),
    _r("profit", "Profit", "sales", NUMERIC,
       [r"^(gross |net )?profit$", r"^(gross |net )?margin( amount)?$", r"profit"],
       ["%", "pct", "percent", "ratio", "rate"],
       "Profit per row (revenue minus cost)."),
    _r("quantity", "Quantity sold", "sales", {"integer", "float"},
       [r"^(units|quantity|qty)( sold| ordered)?$", r"^(units|qty|quantity)", r"(units|qty|quantity)"],
       ["on hand", "stock", "reorder", "available", "inventory", "price", "cost", "per", "returned", "min", "max",
        "safety", "lead"],
       "Number of units in each transaction."),
    _r("unit_price", "Unit price", "sales", {"currency", "float", "integer"},
       [r"^(unit |selling |sale |list )?price$", r"price"], ["cost", "purchase"]),
    _r("discount", "Discount", "sales", NUMERIC, [r"discount"]),
    _r("target", "Sales target", "sales", NUMERIC, [r"^(sales |revenue )?(target|quota|goal)$", r"target|quota|goal"]),
    # entities
    _r("order_id", "Order / invoice number", "entity", {"identifier", "text", "category", "integer"},
       [r"^(order|invoice|transaction|receipt|bill|txn|sales order|so)( ?(id|no|number|#|num))$", r"^(order|invoice|receipt)$",
        r"(order|invoice|receipt|transaction) ?(id|no|number|#)"], ["line", "customer", "product", "item"]),
    _r("product", "Product", "entity", ENTITY,
       [r"^(product|item|sku|article|material|part)( name| id| code| no| number)?$", r"product|sku|item"],
       ["category", "group", "family", "type", "line ?no", "count"]),
    _r("category", "Product category", "entity", {"category", "text"},
       [r"^(product )?(category|categories|family|product line|product group|group)$", r"categor", r"family"],
       ["customer", "expense", "cost", "account"]),
    _r("customer", "Customer", "entity", ENTITY,
       [r"^(customer|client|buyer|account|shopper)( name| id| code| no)?$", r"customer|client|buyer"],
       ["type", "segment", "category", "group", "since", "count"]),
    _r("customer_segment", "Customer segment", "entity", {"category", "text"},
       [r"^(customer )?(segment|tier|type)$", r"segment"]),
    _r("salesperson", "Salesperson", "entity", {"category", "text", "identifier"},
       [r"^(sales ?(rep|person|man|woman|executive|agent)|rep|agent|seller|account manager|sales owner|owner)( name)?$",
        r"sales ?(rep|person)|account manager|seller"]),
    _r("region", "Region / location", "entity", {"category", "text"} | GEO,
       [r"^(region|territory|zone|area|branch|store|outlet|location|market)( name)?$", r"region|territor|branch|store",
        r"^(country|state|city|province)$"]),
    _r("channel", "Sales channel", "entity", {"category", "text"}, [r"^(sales )?channel$", r"channel"]),
    _r("supplier", "Supplier", "entity", ENTITY, [r"^(supplier|vendor|manufacturer)( name| id| code)?$", r"supplier|vendor"]),
    # inventory
    _r("stock_on_hand", "Stock on hand", "inventory", {"integer", "float"},
       [r"^(qty |quantity |units |stock )?(on ?hand)( qty| quantity| units)?$", r"^(closing |current |available )?(stock|inventory)( qty| quantity| units| level)?$",
        r"on ?hand", r"(closing|current|available) (stock|qty|quantity)", r"stock (qty|quantity|level)", r"^(balance|available)( qty)?$"],
       ["value", "cost", "price", "reorder", "safety", "min", "max", "days", "lead", "turn"],
       "Units currently in stock per product."),
    _r("reorder_point", "Reorder point", "inventory", {"integer", "float"},
       [r"reorder( point| level| qty)?", r"(minimum|min) (stock|qty|level)", r"safety stock"]),
    _r("lead_time_days", "Supplier lead time (days)", "inventory", {"integer", "float"}, [r"lead ?time"]),
    _r("unit_cost", "Unit cost", "inventory", {"currency", "float", "integer"},
       [r"^(unit|item|purchase|average|avg|standard|std) cost$", r"cost price|purchase price|cost per unit|unit cost"]),
    _r("stock_value", "Stock value", "inventory", {"currency", "float"},
       [r"(stock|inventory|on hand) value", r"^(total )?value$"], ["sales", "order"]),
    _r("last_movement_date", "Last movement date", "inventory", TIME,
       [r"last (sale|sold|movement|moved|issue|issued|transaction|activity)( date)?", r"last sold"]),
    _r("received_date", "Received / stocked date", "inventory", TIME,
       [r"(received|receipt|grn|stocked|purchase|inward|arrival) date", r"date (received|in)"]),
    # finance
    _r("expense", "Expense amount", "finance", NUMERIC,
       [r"^(expense|expenses|spend|spending|expenditure|opex|outflow|debit)( amount)?$", r"expense|expenditure|spend"],
       ["category", "type", "account", "budget", "%"]),
    _r("expense_category", "Expense category", "finance", {"category", "text"},
       [r"^(expense )?(category|type|head|account|gl account|ledger|cost (center|centre)|nature)$",
        r"expense (category|type|head)|gl|ledger|cost (center|centre)"], ["product", "customer"]),
    _r("budget", "Budget", "finance", NUMERIC, [r"^budget( amount)?$", r"budget|plan(ned)?"]),
    _r("amount_due", "Amount outstanding", "finance", NUMERIC,
       [r"(amount|balance) (due|outstanding|owed)|outstanding( amount| balance)?$|^balance$|open amount",
        r"receivable|payable|unpaid"]),
    _r("invoice_amount", "Invoice amount", "finance", NUMERIC, [r"^(invoice|bill) ?(amount|total|value)$"]),
    _r("due_date", "Due date", "finance", TIME, [r"due( date)?$", r"payment due"]),
    _r("paid_date", "Payment date", "finance", TIME, [r"(paid|payment|settled|settlement|receipt) date", r"date paid"]),
    _r("direction", "Receivable or payable", "finance", {"category", "text", "boolean"},
       [r"^(type|direction|ar ?/ ?ap|document type)$"], ["product", "expense", "customer"]),
]}

# a column is only assigned to its best role; ties are broken in this order (more specific roles first)
ROLE_ORDER = ["date", "order_id", "stock_on_hand", "reorder_point", "lead_time_days", "unit_cost", "stock_value",
              "last_movement_date", "received_date", "due_date", "paid_date", "amount_due", "invoice_amount",
              "revenue", "cost", "profit", "quantity", "unit_price", "discount", "target", "budget", "expense",
              "expense_category", "product", "category", "customer_segment", "customer", "salesperson", "supplier",
              "channel", "region", "direction"]


def norm(name: str) -> str:
    s = re.sub(r"[_\-./]+", " ", str(name).strip().lower())
    return re.sub(r"\s+", " ", s)


def _score(role: RoleDef, col: dict[str, Any], prof: dict[str, Any]) -> float:
    if col.get("type") not in role.types:
        return 0.0
    n = norm(col["name"])
    if any(re.search(x, n) for x in role.exclude):
        return 0.0
    for i, p in enumerate(role.patterns):
        if re.search(p, n):
            base = 0.95 - 0.12 * i  # earlier (stricter) patterns are stronger evidence
            break
    else:
        return 0.0
    # profile sanity checks
    nulls = prof.get("null_ratio", col.get("null_ratio", 0) or 0)
    if nulls >= 0.9:
        return 0.0
    distinct = prof.get("distinct_count", col.get("distinct_estimate") or 0)
    if role.key in ("product", "customer", "salesperson", "supplier") and distinct and distinct < 2:
        return 0.0
    if role.key == "region" and col.get("type") in GEO:
        base -= 0.05  # prefer an explicit "Region" column over Country when both exist
    if role.key in ("category", "channel", "region", "customer_segment", "expense_category") and distinct > 500:
        base -= 0.3
    return max(0.0, round(base - 0.2 * nulls, 3))


@dataclass
class RoleMapping:
    roles: dict[str, dict[str, Any]] = field(default_factory=dict)  # role -> {column, confidence, source}

    def col(self, role: str) -> str | None:
        r = self.roles.get(role)
        return r["column"] if r else None

    def has(self, *roles: str) -> bool:
        return all(self.col(r) for r in roles)

    def to_json(self) -> dict[str, Any]:
        return {"roles": self.roles}


def infer_roles(schema: list[dict[str, Any]], profile: dict[str, Any] | None = None) -> RoleMapping:
    prof = {c["name"]: c for c in (profile or {}).get("columns", [])}
    candidates: list[tuple[float, int, str, str]] = []
    for col in schema:
        for role_key in ROLE_ORDER:
            s = _score(ROLES[role_key], col, prof.get(col["name"], {}))
            if s > 0:
                candidates.append((s, -ROLE_ORDER.index(role_key), role_key, col["name"]))
    candidates.sort(reverse=True)
    out: dict[str, dict[str, Any]] = {}
    used: set[str] = set()
    for s, _o, role_key, colname in candidates:
        if role_key in out or colname in used or s < 0.35:
            continue
        out[role_key] = {"column": colname, "confidence": round(min(s, 0.99), 2), "source": "auto"}
        used.add(colname)
    _context_rules(out, schema)
    return RoleMapping(out)


GENERIC_MONEY = {"amount", "total", "value", "amount (inr)", "amount (usd)", "net amount", "total amount"}
ACTUAL_NAMES = re.compile(r"^(actual|actuals|actual (amount|spend|spent|cost|expense|value))$")


def _context_rules(out: dict[str, dict[str, Any]], schema: list[dict[str, Any]]) -> None:
    """Disambiguate generic headers using the other columns, e.g. a bare "Amount" next to an expense category is an
    expense, not revenue. Confidence is lowered so the UI flags these for review."""
    rev = out.get("revenue")
    cat = out.get("expense_category")
    if rev and cat and norm(rev["column"]) in GENERIC_MONEY and "expense" not in out and not out.get("product") \
            and re.search(r"expense|gl|ledger|account|cost (center|centre)|head", norm(cat["column"])):
        out["expense"] = {**out.pop("revenue"), "confidence": 0.6}
    if out.get("budget") and "expense" not in out and "revenue" not in out:
        for c in schema:
            if c.get("type") in NUMERIC and ACTUAL_NAMES.match(norm(c["name"])) and \
                    c["name"] not in {v["column"] for v in out.values()}:
                out["expense"] = {"column": c["name"], "confidence": 0.5, "source": "auto"}
                break


def merge_user_overrides(auto: RoleMapping, saved: dict[str, Any] | None, schema: list[dict[str, Any]]) -> RoleMapping:
    """User choices win while their column still exists; an explicit ``None`` means "this role is not in my data"."""
    names = {c["name"] for c in schema}
    roles = dict(auto.roles)
    for role, v in ((saved or {}).get("roles") or {}).items():
        if role not in ROLES or not isinstance(v, dict) or v.get("source") != "user":
            continue
        if v.get("column") is None:
            roles.pop(role, None)
            roles[role] = {"column": None, "confidence": 1.0, "source": "user"}
        elif v["column"] in names:
            # a column can hold only one role: drop any auto role that pointed at it
            for k in [k for k, x in roles.items() if x.get("column") == v["column"] and x.get("source") != "user"]:
                roles.pop(k)
            roles[role] = {"column": v["column"], "confidence": 1.0, "source": "user"}
    return RoleMapping({k: v for k, v in roles.items() if v.get("column") or v.get("source") == "user"})


def validate_override(role: str, column: str | None, schema: list[dict[str, Any]]) -> str | None:
    """Return an error message, or None if the user's mapping is acceptable."""
    if role not in ROLES:
        return f"Unknown business role '{role}'."
    if column is None:
        return None
    col = next((c for c in schema if c["name"] == column), None)
    if col is None:
        return f"Column '{column}' does not exist."
    if col["type"] not in ROLES[role].types:
        allowed = "a date" if ROLES[role].types <= TIME else "a number" if ROLES[role].types <= NUMERIC else "a text/category"
        return f"'{column}' can't be used as {ROLES[role].label}: it must be {allowed} column."
    return None

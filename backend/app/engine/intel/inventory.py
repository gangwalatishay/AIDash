"""Inventory intelligence: stock value, ageing, dead and slow-moving stock, days of cover, stock-out risk,
reorder suggestions, turnover and ABC classification.

Inputs:
- the **stock dataset** (one row per item, or per item and location): roles ``product`` + ``stock_on_hand``, and
  optionally ``unit_cost`` / ``stock_value``, ``reorder_point``, ``lead_time_days``, ``last_movement_date``,
  ``received_date``, ``category``, ``supplier``;
- optionally a **demand dataset** (sales or issue transactions): roles ``product`` + ``quantity`` + ``date``. It can be
  the same dataset when it holds both. Items are matched on the trimmed, case-folded product key.

All figures come from validated query specs (evidence). Per-item arithmetic (value, cover, reorder quantity) is done
in Python on those results and every assumption (thresholds, demand window, lead time default) is reported.
Reorder quantities are suggestions for a person to review; nothing is ordered.
"""

from __future__ import annotations

import datetime as dt
import math
from dataclasses import dataclass
from typing import Any

from app.engine.analytics import query as q
from app.engine.intel.common import Analysis, fmt_money, fmt_pct, parse_date
from app.engine.semantic.roles import RoleMapping

DEMAND_WINDOW_DAYS = 90
DEAD_DAYS = 180
SLOW_DAYS = 90
DEFAULT_LEAD_DAYS = 14
REVIEW_DAYS = 30  # reorder up to cover lead time + one review cycle
OVERSTOCK_DAYS = 180
AGE_BUCKETS = [(30, "0–30 days"), (90, "31–90 days"), (180, "91–180 days"), (365, "181–365 days"), (None, "Over 1 year")]
MAX_ITEMS = 20000


def items_n(n: int) -> str:
    return f"{n:,} item" if n == 1 else f"{n:,} items"


def key(v: Any) -> str:
    return " ".join(str(v).split()).casefold() if v is not None else ""


@dataclass
class Item:
    product: Any
    on_hand: float
    unit_cost: float | None
    value: float | None
    reorder_point: float | None
    lead_days: float | None
    last_move: dt.date | None
    received: dt.date | None
    category: Any = None
    supplier: Any = None
    demand_qty: float | None = None  # units in the demand window
    last_sale: dt.date | None = None

    @property
    def daily(self) -> float | None:
        return None if self.demand_qty is None else self.demand_qty / DEMAND_WINDOW_DAYS

    def to_json(self, as_of: dt.date) -> dict[str, Any]:
        last = self.last_activity
        cover = self.cover_days
        return {"product": self.product, "on_hand": self.on_hand, "unit_cost": self.unit_cost, "value": self.value,
                "reorder_point": self.reorder_point, "category": self.category, "supplier": self.supplier,
                "last_activity": last.isoformat() if last else None,
                "days_since_activity": (as_of - last).days if last else None,
                "demand_per_day": self.daily, "cover_days": None if cover is None or math.isinf(cover) else cover}

    @property
    def last_activity(self) -> dt.date | None:
        dates = [d for d in (self.last_move, self.last_sale) if d]
        return max(dates) if dates else None

    @property
    def cover_days(self) -> float | None:
        if self.daily is None:
            return None
        return math.inf if self.daily == 0 else self.on_hand / self.daily


def _num(v: Any) -> float | None:
    return float(v) if isinstance(v, (int, float)) and not (isinstance(v, float) and math.isnan(v)) else None


def analyze_inventory(ctx: q.DatasetContext, roles: RoleMapping, demand: tuple[q.DatasetContext, RoleMapping] | None = None,
                      as_of: dt.date | None = None, currency: str = "") -> dict[str, Any]:
    a = Analysis(ctx, roles)
    prod, oh = a.col("product"), a.col("stock_on_hand")
    if not prod or not oh:
        missing = [r for r, c in (("product", prod), ("stock_on_hand", oh)) if not c]
        return {"module": "inventory", "status": "insufficient", "missing": missing,
                "message": "Map a product column and a stock-on-hand column to analyse inventory.", "roles_used": {}}

    # ------------------------------------------------------------ per-item stock
    measures: list[dict[str, Any]] = [{"field": oh, "agg": "sum"}]
    names = ["on_hand"]
    for role, agg in (("unit_cost", "avg"), ("stock_value", "sum"), ("reorder_point", "sum"), ("lead_time_days", "max"),
                      ("last_movement_date", "max"), ("received_date", "min")):
        if a.col(role):
            measures.append({"field": a.col(role), "agg": agg})
            names.append(role)
    dims = [{"field": prod}]
    extra_dims = [r for r in ("category", "supplier") if a.col(r) and a.col(r) != prod]
    ev_items = a.run("Stock per item", {"dimensions": dims, "measures": measures, "limit": MAX_ITEMS,
                                        "filters": [{"field": prod, "op": "not_null"}]})
    if ev_items.truncated:
        a.limitations.append(f"Only the first {MAX_ITEMS:,} items were analysed.")
    attrs: dict[str, dict[str, Any]] = {}
    for r in extra_dims:
        ev_attr = a.run(f"{r.title()} of each item", {"dimensions": [{"field": prod}, {"field": a.col(r)}],
                                                      "measures": [{"agg": "count"}], "limit": MAX_ITEMS})
        for row in ev_attr.rows:
            attrs.setdefault(key(row[0]), {}).setdefault(r, row[1])
    items: list[Item] = []
    for row in ev_items.rows:
        vals = dict(zip(names, row[1:], strict=False))
        on_hand = _num(vals.get("on_hand")) or 0.0
        uc = _num(vals.get("unit_cost"))
        value = _num(vals.get("stock_value"))
        if value is None and uc is not None:
            value = on_hand * uc
        at = attrs.get(key(row[0]), {})
        items.append(Item(row[0], on_hand, uc, value, _num(vals.get("reorder_point")), _num(vals.get("lead_time_days")),
                          parse_date(vals.get("last_movement_date")), parse_date(vals.get("received_date")),
                          at.get("category"), at.get("supplier")))
    has_value = any(i.value is not None for i in items)
    if not has_value:
        a.limitations.append("No unit cost or stock value is mapped, so stock is measured in units, not money.")
    evs_stock = [ev_items]

    # ------------------------------------------------------------ demand
    demand_info: dict[str, Any] | None = None
    ev_demand = None
    if demand is not None:
        dctx, droles = demand
        dp, dq, dd = droles.col("product"), droles.col("quantity"), droles.col("date")
        if dp and dq and dd:
            ev_rng = a.run("Demand data date range", {"measures": [{"field": dd, "agg": "max"}, {"field": dd, "agg": "min"}]},
                           ctx=dctx, source="demand")
            d_last, d_first = parse_date(ev_rng.rows[0][0]), parse_date(ev_rng.rows[0][1])
            if d_last and d_first:
                start = d_last - dt.timedelta(days=DEMAND_WINDOW_DAYS - 1)
                ev_demand = a.run(f"Units sold per item, last {DEMAND_WINDOW_DAYS} days of demand data", {
                    "dimensions": [{"field": dp}], "measures": [{"field": dq, "agg": "sum"}], "limit": MAX_ITEMS,
                    "filters": [{"field": dd, "op": "date_range", "value": {"from": start.isoformat(), "to": d_last.isoformat()}}]},
                    ctx=dctx, source="demand")
                ev_last = a.run("Last sale date per item", {"dimensions": [{"field": dp}], "measures": [{"field": dd, "agg": "max"}],
                                                           "filters": [{"field": dq, "op": "gt", "value": 0}], "limit": MAX_ITEMS},
                                ctx=dctx, source="demand")
                qty = {key(r[0]): _num(r[1]) or 0.0 for r in ev_demand.rows}
                last_sale = {key(r[0]): parse_date(r[1]) for r in ev_last.rows}
                matched = 0
                for it in items:
                    k = key(it.product)
                    it.demand_qty = qty.get(k, 0.0)
                    it.last_sale = last_sale.get(k)
                    matched += k in qty or k in last_sale
                demand_info = {"from": start.isoformat(), "to": d_last.isoformat(), "window_days": DEMAND_WINDOW_DAYS,
                               "matched_items": matched, "items": len(items)}
                evs_stock += [ev_demand, ev_last]
                if d_last - d_first < dt.timedelta(days=DEMAND_WINDOW_DAYS - 1):
                    a.limitations.append(f"The demand data covers only {(d_last - d_first).days + 1} days; average daily "
                                         f"demand is still divided by {DEMAND_WINDOW_DAYS} days, so it is understated.")
                if items and matched / len(items) < 0.5:
                    a.limitations.append(f"Only {matched} of {len(items)} stock items were found in the demand data. "
                                         "Check that both datasets use the same product codes.")
                a.assumptions.append(f"Demand is the average daily units sold over the {DEMAND_WINDOW_DAYS} days up to "
                                     f"{d_last.isoformat()} (the end of the demand data).")
        else:
            a.limitations.append("The linked demand dataset needs product, quantity and date roles.")
    if demand_info is None:
        a.limitations.append("No sales/demand data is linked, so days of cover, stock-out risk and reorder quantities "
                             "can't be calculated. Link a sales dataset to enable them.")

    # ------------------------------------------------------------ as-of date
    candidates = [d for i in items for d in (i.last_move, i.received) if d]
    if demand_info:
        candidates.append(dt.date.fromisoformat(demand_info["to"]))
    as_of = as_of or (max(candidates) if candidates else dt.date.today())
    a.assumptions.append(f"Ages are measured to {as_of.isoformat()}, the latest date in the data.")

    def val(i: Item) -> float:
        return i.value if i.value is not None else i.on_hand

    in_stock = [i for i in items if i.on_hand > 0]
    total_val = sum(val(i) for i in in_stock)
    unit = "value" if has_value else "units"
    out: dict[str, Any] = {"module": "inventory", "status": "ready", "as_of": as_of.isoformat(), "measure": unit,
                           "currency": currency, "demand": demand_info}
    kpis = [{"key": "items", "label": "Items in stock", "format": "number", "value": len(in_stock), "evidence": [ev_items.id]},
            {"key": "units", "label": "Units on hand", "format": "number", "value": sum(i.on_hand for i in in_stock),
             "evidence": [ev_items.id]}]
    if has_value:
        kpis.append({"key": "value", "label": "Stock value", "format": "currency", "value": total_val, "evidence": [ev_items.id]})
    negative = [i for i in items if i.on_hand < 0]
    if negative:
        a.find("data_quality", "warning", f"{items_n(len(negative))} show negative stock",
               "Negative on-hand quantities usually mean unposted receipts or counting errors. They are excluded from "
               "value and ageing figures.", [ev_items], value=len(negative))

    # ------------------------------------------------------------ ageing, dead & slow stock
    dated = [i for i in in_stock if i.last_activity]
    if dated:
        buckets: list[dict[str, Any]] = []
        lo = 0
        for limit, label in AGE_BUCKETS:
            sel = [i for i in dated if (as_of - i.last_activity).days >= lo  # type: ignore[operator]
                   and (limit is None or (as_of - i.last_activity).days <= limit)]  # type: ignore[operator]
            buckets.append({"label": label, "min_days": lo, "max_days": limit if limit is not None else 10**6,
                            "items": len(sel), "units": sum(i.on_hand for i in sel), "value": sum(val(i) for i in sel)})
            lo = (limit or 0) + 1
        out["ageing"] = {"basis": "last movement or sale", "buckets": buckets, "undated_items": len(in_stock) - len(dated),
                         "evidence": [e.id for e in evs_stock]}
        dead = sorted([i for i in dated if (as_of - i.last_activity).days > DEAD_DAYS], key=val, reverse=True)  # type: ignore[operator]
        slow = sorted([i for i in dated if SLOW_DAYS < (as_of - i.last_activity).days <= DEAD_DAYS], key=val, reverse=True)  # type: ignore[operator]
        out["dead_stock"] = [i.to_json(as_of) for i in dead[:50]]
        out["slow_stock"] = [i.to_json(as_of) for i in slow[:50]]
        dead_val = sum(val(i) for i in dead)
        if dead:
            share = dead_val / total_val if total_val else None
            a.find("dead_stock", "negative",
                   f"{items_n(len(dead))} {'has' if len(dead) == 1 else 'have'} not moved in over {DEAD_DAYS} days"
                   + (f" ({fmt_money(dead_val)} of stock, {fmt_pct(share, signed=False)})" if has_value and share is not None else ""),
                   f"Largest: {', '.join(str(i.product) for i in dead[:3])}. Consider clearance, returns to supplier or "
                   "write-down review.", evs_stock, value=dead_val)
        if slow:
            a.find("slow_stock", "warning", f"{items_n(len(slow))} {'is' if len(slow) == 1 else 'are'} slow-moving ({SLOW_DAYS + 1}–{DEAD_DAYS} days without movement)",
                   f"{fmt_money(sum(val(i) for i in slow))} {'of stock' if has_value else 'units'} is at risk of becoming dead stock.",
                   evs_stock, value=len(slow))
        a.assumptions.append(f"Dead stock: no movement for more than {DEAD_DAYS} days; slow-moving: {SLOW_DAYS + 1}–{DEAD_DAYS} days.")
    else:
        a.limitations.append("No last-movement date is mapped and no demand data is linked, so stock ageing and dead "
                             "stock can't be determined.")

    # ------------------------------------------------------------ cover, stock-out risk, reorder
    if demand_info:
        defaulted = False
        risk, over, reorder = [], [], []
        for i in items:
            cover = i.cover_days
            lead = i.lead_days if i.lead_days is not None else DEFAULT_LEAD_DAYS
            defaulted |= i.lead_days is None
            d = i.daily or 0
            below_rop = i.reorder_point is not None and i.on_hand <= i.reorder_point
            if d > 0 and (cover is not None and cover < lead or below_rop):
                risk.append(i)
            if d > 0 and cover is not None and cover > OVERSTOCK_DAYS and i.on_hand > 0:
                over.append(i)
            if d > 0 or below_rop:
                target = d * (lead + REVIEW_DAYS)
                if i.reorder_point is not None:
                    target = max(target, i.reorder_point)
                need = math.ceil(target - max(i.on_hand, 0))
                if need > 0 and (below_rop or (cover is not None and cover < lead + REVIEW_DAYS)):
                    reorder.append({**i.to_json(as_of), "lead_days": lead, "suggested_qty": need,
                                    "suggested_cost": need * i.unit_cost if i.unit_cost is not None else None})
        risk.sort(key=lambda i: i.cover_days if i.cover_days is not None else 0)
        out["stockout_risk"] = [{**i.to_json(as_of), "lead_days": i.lead_days or DEFAULT_LEAD_DAYS} for i in risk[:50]]
        out["overstock"] = [i.to_json(as_of) for i in sorted(over, key=val, reverse=True)[:50]]
        reorder.sort(key=lambda r: (r["cover_days"] if r["cover_days"] is not None else 0))
        out["reorder"] = reorder[:100]
        if defaulted:
            a.assumptions.append(f"Where no supplier lead time is mapped, {DEFAULT_LEAD_DAYS} days is assumed.")
        a.assumptions.append(f"Suggested reorder quantity = average daily demand × (lead time + {REVIEW_DAYS}-day review "
                             "period) − stock on hand, and at least the reorder point. It excludes safety stock, open "
                             "purchase orders and seasonality. Review before ordering.")
        if risk:
            a.find("stockout_risk", "negative",
                   f"{items_n(len(risk))} may run out before a new order arrives",
                   f"Days of cover is below the supplier lead time (or stock is at the reorder point): "
                   f"{', '.join(f'{i.product} ({i.cover_days:.0f} days)' for i in risk[:3] if i.cover_days is not None)}.",
                   evs_stock, value=len(risk))
        if over:
            over_val = sum(val(i) for i in over)
            a.find("overstock", "warning", f"{items_n(len(over))} {'holds' if len(over) == 1 else 'hold'} more than {OVERSTOCK_DAYS} days of demand",
                   f"{fmt_money(over_val)} {'of stock' if has_value else 'units'} beyond six months of current demand.",
                   evs_stock, value=over_val)
        sold = sum((i.demand_qty or 0) for i in items)
        units = sum(i.on_hand for i in in_stock)
        if units > 0 and sold > 0:
            turns = sold * (365 / DEMAND_WINDOW_DAYS) / units
            kpis.append({"key": "turnover", "label": "Stock turnover (annualised)", "format": "number", "value": turns,
                         "evidence": [e.id for e in evs_stock]})
            kpis.append({"key": "cover", "label": "Days of cover (overall)", "format": "number", "value": 365 / turns,
                         "evidence": [e.id for e in evs_stock]})
            a.assumptions.append("Turnover = units sold in the demand window, annualised, ÷ units on hand now "
                                 "(current stock stands in for average stock).")

    # ------------------------------------------------------------ ABC
    basis = "demand value" if demand_info and has_value else "demand units" if demand_info else ("stock value" if has_value else None)
    if basis:
        def weight(i: Item) -> float:
            if demand_info:
                return (i.demand_qty or 0) * (i.unit_cost if has_value and i.unit_cost is not None else 1)
            return max(val(i), 0)
        ranked = sorted(items, key=weight, reverse=True)
        tot = sum(weight(i) for i in ranked)
        if tot > 0:
            run, classes = 0.0, {"A": [0, 0.0], "B": [0, 0.0], "C": [0, 0.0]}
            for i in ranked:
                share_before = run / tot
                cls = "A" if share_before < 0.8 else "B" if share_before < 0.95 else "C"
                run += weight(i)
                classes[cls][0] += 1
                classes[cls][1] += weight(i)
            out["abc"] = {"basis": basis, "classes": [{"class": k, "items": v[0], "share": v[1] / tot} for k, v in classes.items()],
                          "evidence": [e.id for e in evs_stock]}
            a.assumptions.append(f"ABC classes by {basis}: A = items making up the first 80%, B = the next 15%, C = the rest.")

    out["kpis"] = kpis
    out["findings"] = [f.to_json() for f in a.findings]
    out["evidence"] = [e.to_json() for e in a.evidence]
    out["assumptions"] = a.assumptions
    out["limitations"] = a.limitations
    out["roles_used"] = {k: v for k, v in roles.roles.items() if v.get("column")}
    return out

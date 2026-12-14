"""Catalogue of intelligence capabilities and their maturity. The UI and docs read this, so a capability is never
shown as available before it is built. ``status``: implemented | experimental | planned."""

from __future__ import annotations

from typing import Any

# bump when any module's calculation changes: it is part of every cached result's key
ENGINE_VERSION = "2026.12.3"

MODULES: list[dict[str, Any]] = [
    {"key": "sales", "label": "Sales intelligence", "status": "implemented",
     "summary": "Revenue, growth, product/customer/salesperson/region performance, concentration, target tracking.",
     "needs": ["revenue or quantity"], "recommended": ["date", "product", "customer", "order_id"]},
    {"key": "inventory", "label": "Inventory intelligence", "status": "implemented",
     "summary": "Stock value and ageing, dead and slow-moving stock, days of cover, stock-out risk, reorder suggestions "
                "(for review, never auto-ordered), turnover, ABC classes.",
     "needs": ["product", "stock on hand"], "recommended": ["unit cost", "last movement date", "linked sales dataset"]},
    {"key": "finance", "label": "Financial intelligence", "status": "implemented",
     "summary": "Income, expenses, gross and net profit and margins over time; expense breakdown; budget vs actual; "
                "receivables / payables ageing. Cash flow needs bank data and is not inferred.",
     "needs": ["revenue, expense, budget or amount outstanding"], "recommended": ["date", "expense category", "due date"]},
    {"key": "analyst", "label": "AI business analyst", "status": "experimental",
     "summary": "Ask questions in plain language. The AI can only run validated queries; every figure in an answer is "
                "checked against the executed results, and unverifiable answers are withheld. Needs an admin to enable "
                "it and an Anthropic API key."},
    {"key": "recommendations", "label": "Recommendations", "status": "implemented",
     "summary": "Rule-based suggestions from the sales, inventory and finance analysis, each with finding, evidence, "
                "impact, action, confidence, assumptions and records. People accept, dismiss or close them; nothing runs "
                "automatically."},
    {"key": "forecasting", "label": "Forecasting", "status": "implemented",
     "summary": "Revenue, units, orders or expenses by period: the best of five explainable statistical methods, chosen "
                "by backtest, with an 80% range, accuracy and a reliability rating; unusual periods flagged. Churn "
                "prediction and cash forecasting are not built yet (cash needs bank data)."},
    {"key": "integrations", "label": "Data connectors", "status": "implemented",
     "summary": "Generic REST/JSON API and PostgreSQL connectors (read-only, scheduled and incremental refresh), plus "
                "Excel/CSV, Google Drive / OneDrive / SharePoint, inbound email and API push. Named POS, accounting and "
                "CRM connectors (Shopify, QuickBooks, Xero, Salesforce, HubSpot) are planned."},
    {"key": "actions", "label": "Approved business actions", "status": "implemented",
     "summary": "Purchase requests, collection follow-ups and tasks drafted from recommendations or by hand. An admin "
                "approves (not the requester, unless they are the only admin); approved requests can be exported. "
                "Nothing is ordered, paid or sent automatically."},
]


def module(key: str) -> dict[str, Any] | None:
    return next((m for m in MODULES if m["key"] == key), None)

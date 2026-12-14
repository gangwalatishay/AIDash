"""Connector catalog. Only implemented connectors can be configured; planned ones are listed honestly as planned."""

from __future__ import annotations

from typing import Any

from app.connectors.base import Connector, ConnectorError
from app.connectors.postgres import Postgres
from app.connectors.rest import RestJson

CONNECTORS: dict[str, Connector] = {c.key: c for c in (RestJson(), Postgres())}

PLANNED: list[dict[str, Any]] = [
    {"key": "shopify", "label": "Shopify", "category": "pos",
     "description": "Orders, products and inventory levels. Until then, the REST API connector can read the Shopify Admin API."},
    {"key": "square", "label": "Square POS", "category": "pos", "description": "Point-of-sale transactions and catalog."},
    {"key": "quickbooks", "label": "QuickBooks Online", "category": "accounting", "description": "P&L, invoices, bills and receivables."},
    {"key": "xero", "label": "Xero", "category": "accounting", "description": "Invoices, bills, bank transactions."},
    {"key": "salesforce", "label": "Salesforce", "category": "crm", "description": "Accounts, opportunities, pipeline."},
    {"key": "hubspot", "label": "HubSpot", "category": "crm", "description": "Contacts, deals, pipeline."},
    {"key": "mysql", "label": "MySQL / SQL Server", "category": "database", "description": "Read-only table copies like the PostgreSQL connector."},
]


def catalog() -> list[dict[str, Any]]:
    return [c.describe() for c in CONNECTORS.values()] + [
        {**p, "status": "planned", "fields": [], "supports_incremental": False} for p in PLANNED]


def get_connector(key: str) -> Connector:
    if key not in CONNECTORS:
        raise ConnectorError("This connector is not available.")
    return CONNECTORS[key]


__all__ = ["CONNECTORS", "Connector", "ConnectorError", "catalog", "get_connector"]

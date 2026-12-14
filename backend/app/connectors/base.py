"""Reusable data-connector framework.

A connector knows how to (1) validate and test a configuration, (2) list the *streams* it can read (API endpoints,
tables, views) and (3) extract one stream into a CSV file. The CSV then goes through the normal ingestion pipeline
(type inference, profiling, cleaning recipe, versioning), so every source gets the same data quality checks and
the same analysis. Secrets are kept encrypted in ``data_connections.secrets_encrypted`` and never returned to clients.

Connectors are read-only by design. Network targets are checked against private, loopback, link-local and
metadata addresses (SSRF protection) unless the deployment explicitly allows private networks.
"""

from __future__ import annotations

import csv
import ipaddress
import json
import socket
from dataclasses import dataclass, field
from typing import Any

from app.config import get_settings


class ConnectorError(Exception):
    """A user-facing connector problem (bad config, unreachable source, auth failure)."""


@dataclass
class ConfigField:
    name: str
    label: str
    type: str = "text"  # text | password | number | select | url
    required: bool = True
    secret: bool = False
    help: str = ""
    options: list[str] = field(default_factory=list)
    default: Any = None

    def to_json(self) -> dict[str, Any]:
        return {k: v for k, v in self.__dict__.items() if v not in (None, [], "")} | {"required": self.required, "secret": self.secret}


class Connector:
    key = ""
    label = ""
    category = ""  # api | database | pos | erp | crm | accounting | inventory
    status = "implemented"  # implemented | experimental | planned
    description = ""
    fields: list[ConfigField] = []
    supports_incremental = False

    def describe(self) -> dict[str, Any]:
        return {"key": self.key, "label": self.label, "category": self.category, "status": self.status,
                "description": self.description, "fields": [f.to_json() for f in self.fields],
                "supports_incremental": self.supports_incremental}

    def validate(self, config: dict[str, Any], secrets: dict[str, Any]) -> None:
        for f in self.fields:
            v = (secrets if f.secret else config).get(f.name)
            if f.required and (v is None or v == "") and f.default is None:
                raise ConnectorError(f"{f.label} is required.")
            if f.type == "select" and v not in (None, "") and f.options and v not in f.options:
                raise ConnectorError(f"{f.label} must be one of: {', '.join(f.options)}.")

    def test(self, config: dict[str, Any], secrets: dict[str, Any]) -> dict[str, Any]:
        streams = self.streams(config, secrets)
        return {"ok": True, "message": f"Connected. {len(streams)} stream{'s' if len(streams) != 1 else ''} available.",
                "streams": streams}

    def streams(self, config: dict[str, Any], secrets: dict[str, Any]) -> list[dict[str, Any]]:
        raise NotImplementedError

    def extract(self, config: dict[str, Any], secrets: dict[str, Any], stream: str, dest: str,
                cursor: Any = None) -> dict[str, Any]:
        """Write the stream to ``dest`` as CSV; returns {"rows", "columns", "cursor"}."""
        raise NotImplementedError


# ---------------------------------------------------------------- safety helpers


def check_host(host: str) -> None:
    """Refuse private / loopback / link-local / reserved targets unless the deployment allows private networks."""
    if not host:
        raise ConnectorError("A host is required.")
    if get_settings().connectors_allow_private:
        return
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror as e:
        raise ConnectorError(f"Can't resolve host '{host}'.") from e
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_multicast or ip.is_unspecified:
            raise ConnectorError(f"'{host}' resolves to a private or internal address, which is not allowed.")


# ---------------------------------------------------------------- CSV writing


def _cell(v: Any) -> Any:
    if v is None:
        return ""
    if isinstance(v, (dict, list)):
        return json.dumps(v, default=str, ensure_ascii=False)
    if isinstance(v, bool):
        return "true" if v else "false"
    return v


def flatten(rec: dict[str, Any], prefix: str = "", depth: int = 0) -> dict[str, Any]:
    """One level of nesting becomes "parent.child" columns; deeper structures and lists are kept as JSON text."""
    out: dict[str, Any] = {}
    for k, v in rec.items():
        name = f"{prefix}{k}"
        if isinstance(v, dict) and depth < 1:
            out.update(flatten(v, f"{name}.", depth + 1))
        else:
            out[name] = v
    return out


class CsvSink:
    """Streams records to CSV. Columns are the union of keys, in first-seen order (written in a second pass)."""

    def __init__(self, path: str, max_rows: int | None = None):
        self.path = path
        self.max_rows = max_rows or get_settings().connector_max_rows
        self.columns: list[str] = []
        self._seen: set[str] = set()
        self._tmp = path + ".jsonl"
        self._fh = open(self._tmp, "w", encoding="utf-8")  # noqa: SIM115
        self.rows = 0

    def add(self, rec: dict[str, Any]) -> None:
        if self.rows >= self.max_rows:
            raise ConnectorError(f"The source returned more than {self.max_rows:,} rows; narrow it down first.")
        flat = flatten(rec) if isinstance(rec, dict) else {"value": rec}
        for k in flat:
            if k not in self._seen:
                self._seen.add(k)
                self.columns.append(k)
        self._fh.write(json.dumps(flat, default=str) + "\n")
        self.rows += 1

    def close(self) -> None:
        import os

        self._fh.close()
        with open(self._tmp, encoding="utf-8") as src, open(self.path, "w", newline="", encoding="utf-8") as dst:
            w = csv.writer(dst)
            w.writerow(self.columns or ["value"])
            for line in src:
                rec = json.loads(line)
                w.writerow([_cell(rec.get(c)) for c in self.columns])
        os.unlink(self._tmp)

"""Data connectors: REST/JSON against a local HTTP server, PostgreSQL against the test database, SSRF guard,
secret handling, import → dataset, incremental scheduled sync."""

from __future__ import annotations

import csv
import json
import os
import threading
import uuid
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import psycopg
import pytest

from app.config import get_settings
from app.connectors import ConnectorError, catalog
from app.connectors.base import check_host, flatten
from app.connectors.postgres import Postgres
from app.connectors.rest import RestJson, records_of
from tests.conftest import O, ingest

ORDERS = [{"id": i, "updated_at": f"2026-01-{i:02d}", "customer": {"name": f"C{i % 3}", "tier": "gold"},
           "total": 10.0 * i, "tags": ["a", "b"]} for i in range(1, 26)]


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):  # silence
        pass

    def do_GET(self):  # noqa: N802
        u = urlparse(self.path)
        qs = parse_qs(u.query)
        if self.headers.get("Authorization") != "Bearer s3cret":
            self.send_response(401)
            self.end_headers()
            return
        rows = ORDERS
        if "updated_since" in qs:
            rows = [r for r in rows if r["updated_at"] > qs["updated_since"][0]]
        page, size = int(qs.get("page", ["1"])[0]), int(qs.get("per_page", ["100"])[0])
        body = json.dumps({"data": {"items": rows[(page - 1) * size: page * size]}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture(scope="module")
def api_server():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()


def rest_cfg(base):
    return {"base_url": base, "path": "/v1/orders", "auth": "bearer", "records_path": "data.items",
            "pagination": "page", "page_size": 10, "incremental_param": "updated_since", "cursor_field": "updated_at"}


# ---------------------------------------------------------------- unit


@pytest.mark.nodb
def test_rest_connector_paginates_flattens_and_increments(api_server, tmp_path):
    c = RestJson()
    dest = str(tmp_path / "out.csv")
    r = c.extract(rest_cfg(api_server), {"token": "s3cret"}, "records", dest)
    assert r["rows"] == 25 and r["cursor"] == "2026-01-25"  # 3 pages of 10/10/5
    with open(dest) as fh:
        rows = list(csv.DictReader(fh))
    assert rows[0]["customer.name"] == "C1" and rows[0]["tags"] == '["a", "b"]' and rows[24]["total"] == "250.0"
    r2 = c.extract(rest_cfg(api_server), {"token": "s3cret"}, "records", dest, cursor="2026-01-22")
    assert r2["rows"] == 3 and r2["cursor"] == "2026-01-25"
    with pytest.raises(ConnectorError, match="refused the credentials"):
        c.extract(rest_cfg(api_server), {"token": "wrong"}, "records", dest)
    assert c.test(rest_cfg(api_server), {"token": "s3cret"})["streams"][0]["sample_fields"][:2] == ["id", "updated_at"]


@pytest.mark.nodb
def test_rest_validation_and_record_discovery():
    c = RestJson()
    with pytest.raises(ConnectorError, match="token is required"):
        c.validate({"base_url": "https://x.example", "auth": "bearer"}, {})
    with pytest.raises(ConnectorError, match="https"):
        c.validate({"base_url": "ftp://x.example"}, {})
    assert records_of({"results": [1, 2]}, "") == [1, 2]
    with pytest.raises(ConnectorError, match="Records path"):
        records_of({"a": [1], "b": [2]}, "")
    assert flatten({"a": {"b": {"c": 1}}, "d": 2}) == {"a.b": {"c": 1}, "d": 2}


@pytest.mark.nodb
def test_ssrf_guard_blocks_internal_targets_when_not_allowed(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "connector_allow_private_networks", False)
    for host in ("127.0.0.1", "localhost", "169.254.169.254", "10.0.0.5", "192.168.1.1", "::1"):
        with pytest.raises(ConnectorError, match="private or internal"):
            check_host(host)
    with pytest.raises(ConnectorError, match="https"):
        RestJson().validate({"base_url": "http://example.com"}, {})
    with pytest.raises(ConnectorError, match="Unencrypted"):
        Postgres().validate({"host": "db.example.com", "database": "d", "user": "u", "sslmode": "disable"}, {"password": "p"})


@pytest.mark.nodb
def test_catalog_marks_planned_connectors_without_settings():
    cat = {c["key"]: c for c in catalog()}
    assert cat["rest_json"]["status"] == "implemented" and cat["postgres"]["status"] == "implemented"
    assert cat["quickbooks"]["status"] == "planned" and cat["quickbooks"]["fields"] == []
    secret = [f for f in cat["postgres"]["fields"] if f["name"] == "password"][0]
    assert secret["secret"] is True


def _pg_cfg():
    u = urlparse(get_settings().database_url.replace("postgresql+psycopg", "postgresql"))
    return ({"host": u.hostname or "localhost", "port": u.port or 5432, "database": u.path.lstrip("/"),
             "user": u.username or os.environ.get("USER", "postgres"), "sslmode": "disable"},
            {"password": u.password or ""})


@pytest.fixture
def pg_table():
    cfg, sec = _pg_cfg()
    dsn = dict(host=cfg["host"], port=cfg["port"], dbname=cfg["database"], user=cfg["user"], password=sec["password"])
    with psycopg.connect(**dsn, autocommit=True) as c:
        c.execute("create schema if not exists erp")
        c.execute("drop table if exists erp.stock")
        c.execute("create table erp.stock (sku text, qty int, updated timestamptz)")
        c.execute("insert into erp.stock select 'SKU-' || g, g * 3, timestamptz '2026-01-01' + g * interval '1 day' "
                  "from generate_series(1, 40) g")
    yield cfg, sec, dsn
    with psycopg.connect(**dsn, autocommit=True) as c:
        c.execute("drop schema erp cascade")


def test_postgres_connector_lists_reads_incrementally_and_is_read_only(pg_table, tmp_path):
    cfg, sec, _ = pg_table
    p = Postgres()
    streams = {s["name"]: s for s in p.streams({**cfg, "schema": "erp"}, sec)}
    assert list(streams) == ["erp.stock"] and streams["erp.stock"]["columns"] == ["sku", "qty", "updated"]
    dest = str(tmp_path / "s.csv")
    r = p.extract({**cfg, "cursor_column": "updated"}, sec, "erp.stock", dest)
    assert r["rows"] == 40 and r["cursor"].startswith("2026-02-10")
    r2 = p.extract({**cfg, "cursor_column": "updated"}, sec, "erp.stock", dest, cursor="2026-02-07T00:00:00+00:00")
    assert r2["rows"] == 3
    with open(dest) as fh:
        assert [row["sku"] for row in csv.DictReader(fh)] == ["SKU-38", "SKU-39", "SKU-40"]
    with pytest.raises(ConnectorError, match="not found"):
        p.extract(cfg, sec, 'erp.stock"; drop table erp.stock; --', dest)
    with pytest.raises(ConnectorError, match="not found"):
        p.extract(cfg, sec, "pg_catalog.pg_authid", dest)
    with pytest.raises(ConnectorError, match="not in"):
        p.extract({**cfg, "cursor_column": "nope"}, sec, "erp.stock", dest)
    with p._connect(cfg, sec) as conn:
        assert conn.execute("show default_transaction_read_only").fetchone()[0] == "on"
        with pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
            conn.execute("delete from erp.stock")


# ---------------------------------------------------------------- API


def test_connection_api_secrets_import_and_scheduled_sync(make_user, api_server):
    from app.db import session_scope
    from app.models import Dataset
    from app.services.connections import sync_dataset

    api = make_user()
    o = O(api)
    assert any(c["key"] == "postgres" for c in api.get(f"{o}/connectors").json()["connectors"])
    bad = api.post(f"{o}/connections", json={"connector": "quickbooks", "name": "QB", "settings": {}})
    assert bad.status_code == 422  # planned connectors can't be configured
    assert api.post(f"{o}/connections", json={"connector": "rest_json", "name": "x",
                                               "settings": {**rest_cfg(api_server)}}).status_code == 422  # no token
    r = api.post(f"{o}/connections", json={"connector": "rest_json", "name": "Shop API",
                                           "settings": {**rest_cfg(api_server), "token": "s3cret"}})
    assert r.status_code == 201, r.text
    conn = r.json()["connection"]
    assert "s3cret" not in r.text and conn["secrets_set"] == ["token"] and conn["status"] == "untested"
    cid = conn["id"]
    t = api.post(f"{o}/connections/{cid}/test").json()
    assert t["ok"] and t["connection"]["status"] == "connected"
    # blank secret keeps the stored one; a wrong one turns the test red
    assert api.patch(f"{o}/connections/{cid}", json={"settings": {"token": ""}}).status_code == 200
    assert api.post(f"{o}/connections/{cid}/test").json()["ok"]
    api.patch(f"{o}/connections/{cid}", json={"settings": {"token": "bad"}})
    t = api.post(f"{o}/connections/{cid}/test").json()
    assert not t["ok"] and t["connection"]["status"] == "error"
    api.patch(f"{o}/connections/{cid}", json={"settings": {"token": "s3cret"}})
    # append on a schedule needs a cursor (here the connection's cursor_field) — this one has it
    r = api.post(f"{o}/connections/{cid}/import", json={"stream": "records", "workspace_id": api.ws_id, "sync": True,
                                                        "mode": "append", "interval_minutes": 15})
    assert r.status_code == 201, r.text
    assert r.json()["rows"] == 25
    versions = ingest(api, r.json()["upload"], dataset_name="Orders")
    ds_id = versions[0]["dataset_id"]
    d = api.get(f"{o}/datasets/{ds_id}").json()["dataset"]
    assert d["status"] == "ready" and d["current_version"]["row_count"] == 25
    with session_scope() as db:
        ds = db.get(Dataset, uuid.UUID(ds_id))
        assert ds.sync["connection_id"] == cid and ds.sync["cursor"] == "2026-01-25" and ds.sync["mode"] == "append"
        assert sync_dataset(db, ds) is False  # not due yet
        ORDERS.append({"id": 26, "updated_at": "2026-01-26", "customer": {"name": "C2", "tier": "gold"}, "total": 260.0,
                       "tags": []})
        try:
            later = datetime.now(UTC) + timedelta(minutes=16)
            assert sync_dataset(db, ds, now=later) is True
            assert ds.sync["last_rows"] == 1 and ds.sync["cursor"] == "2026-01-26"
            assert sync_dataset(db, ds, now=later + timedelta(minutes=16)) is False  # nothing new: no empty version
            assert ds.sync["last_rows"] == 0 and ds.sync["last_error"] is None
        finally:
            ORDERS.pop()
    d = api.get(f"{o}/datasets/{ds_id}").json()["dataset"]
    assert d["current_version"]["row_count"] == 26
    # deleting the connection stops the sync, with a reason
    assert api.delete(f"{o}/connections/{cid}").status_code == 200
    with session_scope() as db:
        ds = db.get(Dataset, uuid.UUID(ds_id))
        assert ds.sync["enabled"] is False and "deleted" in ds.sync["last_error"]


def test_connection_permissions_and_isolation(make_user, api_server):
    owner = make_user()
    o = O(owner)
    cid = owner.post(f"{o}/connections", json={"connector": "rest_json", "name": "A",
                                                "settings": {**rest_cfg(api_server), "token": "s3cret"}}).json()["connection"]["id"]
    other = make_user(email="other@example.com", org="Other")
    for method, path in (("get", "/streams"), ("post", "/test"), ("delete", ""), ("patch", "")):
        r = getattr(other, method)(f"/api/orgs/{other.org_id}/connections/{cid}{path}", **({"json": {}} if method == "patch" else {}))
        assert r.status_code == 404, (method, path, r.status_code)
    r = owner.post(f"{o}/connections/{cid}/import", json={"stream": "records", "workspace_id": owner.ws_id,
                                                          "sync": True, "mode": "append"})
    assert r.status_code == 201  # cursor_field configured on the connection
    api_cfg = {**rest_cfg(api_server), "cursor_field": "", "token": "s3cret"}
    cid2 = owner.post(f"{o}/connections", json={"connector": "rest_json", "name": "B", "settings": api_cfg}).json()["connection"]["id"]
    r = owner.post(f"{o}/connections/{cid2}/import", json={"stream": "records", "workspace_id": owner.ws_id,
                                                           "sync": True, "mode": "append"})
    assert r.status_code == 422 and "cursor" in r.json()["detail"]

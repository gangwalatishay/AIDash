import os
import shutil
import tempfile

_tmp = tempfile.mkdtemp(prefix="aidash-test-")
os.environ.update({
    "ENV": "test",
    "DATABASE_URL": os.environ.get("TEST_DATABASE_URL", "postgresql+psycopg://localhost:5432/aidash_test"),
    "REDIS_URL": os.environ.get("TEST_REDIS_URL", "redis://localhost:6379/15"),
    "RQ_ASYNC": "false",
    "STORAGE_LOCAL_PATH": os.path.join(_tmp, "storage"),
    "ANALYTICS_CACHE_DIR": os.path.join(_tmp, "cache"),
    "RATE_LIMIT_ENABLED": "false",
    "LOG_JSON": "false",
    "LOG_LEVEL": "WARNING",
    "APP_BASE_URL": "http://testserver",
    "API_BASE_URL": "http://testserver",
    "CORS_ORIGINS": "http://testserver",
    "INBOUND_EMAIL_DOMAIN": "in.example.com",
    "INBOUND_EMAIL_SECRET": "inbound-test-secret",
    "SMTP_HOST": "",
})

import pytest  # noqa: E402
from sqlalchemy import text  # noqa: E402

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures", "data")


def pytest_sessionstart(session):
    if not os.path.exists(os.path.join(FIXTURES, "Q3_Sales_Report.xlsx")):
        from scripts.make_sample_data import write_csv, write_sales_xlsx, write_xls

        os.makedirs(FIXTURES, exist_ok=True)
        write_sales_xlsx(os.path.join(FIXTURES, "Q3_Sales_Report.xlsx"), 2000)
        write_csv(os.path.join(FIXTURES, "sales_clean.csv"), 2000)
        write_csv(os.path.join(FIXTURES, "sales_messy.csv"), 2000, messy=True)
        write_xls(os.path.join(FIXTURES, "employees.xls"), 300)
    from app.cli import migrate

    migrate()


def pytest_sessionfinish(session, exitstatus):
    shutil.rmtree(_tmp, ignore_errors=True)


@pytest.fixture(autouse=True)
def clean_db(request):
    if "nodb" in request.keywords:
        yield
        return
    from app.db import get_engine
    from app.infra import get_redis

    eng = get_engine()
    with eng.begin() as c:
        tables = [r[0] for r in c.execute(text(
            "SELECT tablename FROM pg_tables WHERE schemaname='public' AND tablename <> 'alembic_version'"))]
        c.execute(text("TRUNCATE " + ", ".join(f'"{t}"' for t in tables) + " CASCADE"))
    try:
        get_redis().flushdb()
    except Exception:  # noqa: BLE001
        pass
    yield


class Api:
    """Thin TestClient wrapper that carries the CSRF header like the web client does."""

    def __init__(self, client):
        self.c = client

    def _h(self, extra=None):
        h = {}
        tok = self.c.cookies.get("aidash_csrf")
        if tok:
            h["X-CSRF-Token"] = tok
        h.update(extra or {})
        return h

    def get(self, url, **kw):
        return self.c.get(url, headers=self._h(kw.pop("headers", None)), **kw)

    def post(self, url, **kw):
        return self.c.post(url, headers=self._h(kw.pop("headers", None)), **kw)

    def put(self, url, **kw):
        return self.c.put(url, headers=self._h(kw.pop("headers", None)), **kw)

    def patch(self, url, **kw):
        return self.c.patch(url, headers=self._h(kw.pop("headers", None)), **kw)

    def delete(self, url, **kw):
        return self.c.delete(url, headers=self._h(kw.pop("headers", None)), **kw)


def new_client():
    from fastapi.testclient import TestClient

    from app.main import app

    return Api(TestClient(app, base_url="http://testserver"))


@pytest.fixture
def make_user():
    def _make(email="owner@example.com", password="Sup3r-secret-pw", name="Owner", org="Acme Inc"):
        api = new_client()
        r = api.post("/api/auth/register", json={"email": email, "password": password, "name": name})
        assert r.status_code == 201, r.text
        org_id = ws_id = None
        if org:
            r = api.post("/api/orgs", json={"name": org})
            assert r.status_code == 201, r.text
            org_id = r.json()["organization"]["id"]
            ws_id = r.json()["workspace"]["id"]
        api.org_id, api.ws_id, api.email = org_id, ws_id, email
        return api

    return _make


def O(api):  # noqa: E743
    return f"/api/orgs/{api.org_id}"


def upload(api, filename, mime="application/octet-stream", path=None):
    path = path or os.path.join(FIXTURES, filename)
    with open(path, "rb") as fh:
        r = api.post(f"/api/orgs/{api.org_id}/uploads", files={"files": (filename, fh, mime)}, data={"workspace_id": api.ws_id})
    assert r.status_code == 201, r.text
    return r.json()["results"][0]


def ingest(api, up, sheets=None, **kw):
    body = {"sheets": sheets or [], "mode": "new", **kw}
    r = api.post(f"/api/orgs/{api.org_id}/uploads/{up['id']}/ingest", json=body)
    assert r.status_code == 200, r.text
    return r.json()["versions"]


@pytest.fixture
def sales_dataset(make_user):
    api = make_user()
    res = upload(api, "Q3_Sales_Report.xlsx")
    assert res["ok"], res
    versions = ingest(api, res["upload"], sheets=["Q3 Sales"], dataset_name="Q3 Sales")
    ds_id = versions[0]["dataset_id"]
    r = api.get(f"/api/orgs/{api.org_id}/datasets/{ds_id}")
    assert r.json()["dataset"]["status"] == "ready", r.json()
    api.ds_id = ds_id
    return api

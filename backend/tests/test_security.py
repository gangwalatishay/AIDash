"""Tenant isolation / IDOR tests. The sweep enumerates every registered tenant route and asserts
that a user from another organization can neither read nor modify organization A's resources,
both via A's org id and by smuggling A's resource ids through their own org id."""

import re
import uuid

import pytest
from sqlalchemy import text

from tests.conftest import new_client


def _resources(api):
    o = f"/api/orgs/{api.org_id}"
    dash = api.get(f"{o}/dashboards").json()["dashboards"][0]
    ds = api.get(f"{o}/datasets/{api.ds_id}").json()["dataset"]
    calc = ds["calculated_fields"][0]
    share = api.post(f"{o}/dashboards/{dash['id']}/shares", json={"kind": "public"}).json()["share"]
    alert = api.post(f"{o}/alerts", json={"name": "a", "dataset_id": api.ds_id, "metric": {"field": "Revenue", "agg": "sum"},
                                          "condition": {"type": "threshold", "op": "lt", "threshold": 1}}).json()["alert"]
    sch = api.post(f"{o}/schedules", json={"name": "s", "dashboard_id": dash["id"], "cron": "0 8 * * 1",
                                           "channels": {"emails": ["x@example.com"]}}).json()["schedule"]
    exp = api.post(f"{o}/exports", json={"format": "csv", "dataset_id": api.ds_id}).json()["export"]
    inv = api.post(f"{o}/invitations", json={"email": "someone@example.com"}).json()["invitation"]
    members = api.get(f"{o}/members").json()["members"]
    up = api.get(f"{o}/uploads").json()["uploads"][0]
    from app.db import session_scope
    from app.models import DataConnection, Integration

    with session_scope() as db:
        integ = Integration(org_id=uuid.UUID(api.org_id), provider="google_drive", tokens_encrypted="x")
        conn = DataConnection(org_id=uuid.UUID(api.org_id), connector="rest_json", name="c",
                              config={"base_url": "https://api.example.com"})
        db.add_all([integ, conn])
        db.flush()
        integ_id, conn_id = str(integ.id), str(conn.id)
    action = api.post(f"{o}/actions", json={"kind": "task", "title": "t", "payload": {"description": "d"}}).json()["action"]
    return {
        "org_id": api.org_id, "dataset_id": api.ds_id, "dashboard_id": dash["id"], "upload_id": up["id"],
        "version_id": ds["current_version"]["id"], "calc_id": calc["id"], "share_id": share["id"],
        "alert_id": alert["id"], "schedule_id": sch["id"], "export_id": exp["id"], "invitation_id": inv["id"],
        "member_id": members[0]["id"], "workspace_id": api.ws_id, "integration_id": integ_id,
        "connection_id": conn_id, "action_id": action["id"], "event": "submit",
        "field": "Revenue", "provider": "google_drive", "widget_id": "w1", "token": share["url"].rsplit("/", 1)[1],
    }


def _routes():
    from app.main import app

    for path, ops in app.openapi()["paths"].items():
        if not path.startswith("/api/orgs/{org_id}"):
            continue
        for m in sorted(ops):
            yield m.upper(), path


@pytest.fixture
def two_tenants(sales_dataset, make_user):
    a = sales_dataset
    res = _resources(a)
    b = make_user(email="attacker@evil.example", org="Evil Corp")
    return a, b, res


def test_cross_tenant_sweep(two_tenants):
    a, b, res = two_tenants
    checked = 0
    for method, path in _routes():
        params = re.findall(r"{(\w+)}", path)
        url_a = path
        url_b = path
        for p in params:
            url_a = url_a.replace("{" + p + "}", res[p])
            url_b = url_b.replace("{" + p + "}", b.org_id if p == "org_id" else res[p])
        for url in (url_a, url_b):
            if url == url_b and set(params) <= {"org_id", "provider"}:
                continue  # attacker's own org-level collection routes are legitimately accessible
            kw = {}
            if method in ("POST", "PUT", "PATCH"):
                kw["json"] = {}
            r = getattr(b, method.lower())(url, **kw)
            assert r.status_code in (403, 404, 405, 422), f"{method} {url} -> {r.status_code}: {r.text[:200]}"
            if r.status_code == 422 and url == url_a:
                pytest.fail(f"{method} {url} validated the body before checking membership")
            checked += 1
    assert checked > 100
    # org A data untouched
    o = f"/api/orgs/{a.org_id}"
    assert a.get(f"{o}/datasets/{a.ds_id}").status_code == 200
    assert len(a.get(f"{o}/dashboards").json()["dashboards"]) == 1


def test_attacker_collections_do_not_leak(two_tenants):
    a, b, res = two_tenants
    o = f"/api/orgs/{b.org_id}"
    for coll in ("datasets", "dashboards", "alerts", "schedules", "uploads", "notifications", "audit-logs", "members"):
        body = b.get(f"{o}/{coll}").json()
        assert a.ds_id not in str(body) and res["dashboard_id"] not in str(body) and "owner@example.com" not in str(body)
    # body-smuggled foreign ids are rejected
    assert b.post(f"{o}/dashboards", json={"name": "x", "dataset_id": a.ds_id}).status_code == 404
    assert b.post(f"{o}/alerts", json={"name": "x", "dataset_id": a.ds_id, "metric": {"field": "Revenue"},
                                       "condition": {"type": "threshold", "op": "lt", "threshold": 1}}).status_code == 404
    assert b.post(f"{o}/exports", json={"format": "csv", "dataset_id": a.ds_id}).status_code == 404
    assert b.post(f"{o}/exports", json={"format": "pdf", "dashboard_id": res["dashboard_id"]}).status_code == 404
    assert b.post(f"{o}/schedules", json={"name": "x", "dashboard_id": res["dashboard_id"], "cron": "0 8 * * 1",
                                          "channels": {"emails": ["e@x.com"]}}).status_code == 404
    with open(__import__("os").path.join(__import__("tests.conftest", fromlist=["x"]).FIXTURES, "sales_clean.csv"), "rb") as fh:
        r = b.post(f"{o}/uploads", files={"files": ("a.csv", fh)}, data={"workspace_id": a.ws_id})
    assert r.json()["results"][0]["ok"] is False  # cannot upload into a foreign workspace
    r = b.post(f"/api/orgs/{b.org_id}/datasets/{a.ds_id}/compare", json={"version_a": res["version_id"], "version_b": res["version_id"]})
    assert r.status_code == 404
    # foreign export download links are not usable without a valid signature
    assert b.get(f"/api/exports/download?token={res['export_id']}").status_code == 403


def test_unauthenticated_access_denied(two_tenants):
    a, b, res = two_tenants
    anon = new_client()
    for method, path in _routes():
        url = path
        for p in re.findall(r"{(\w+)}", path):
            url = url.replace("{" + p + "}", res[p])
        r = getattr(anon, method.lower())(url, **({"json": {}} if method in ("POST", "PUT", "PATCH") else {}))
        assert r.status_code in (401, 405), f"{method} {url} -> {r.status_code}"


def test_parquet_encrypted_at_rest_per_tenant(two_tenants):
    a, b, res = two_tenants
    from sqlalchemy import select

    from app.db import session_scope
    from app.engine.analytics.duck import QueryError, execute, parquet_source
    from app.models import DatasetVersion, Upload
    from app.storage import get_storage

    with session_scope() as db:
        v = db.get(DatasetVersion, uuid.UUID(res["version_id"]))
        up = db.scalar(select(Upload).limit(1))
        path = get_storage().local_path(v.parquet_key)
        raw_path = get_storage().local_path(up.storage_key)
    blob = open(path, "rb").read()
    assert blob[:4] == b"PARE"  # encrypted parquet footer magic
    assert b"West" not in blob
    import duckdb

    with pytest.raises(duckdb.Error):
        duckdb.connect().execute(f"SELECT * FROM read_parquet('{path}')").fetchall()
    # another tenant's key cannot decrypt it
    with pytest.raises(QueryError):
        execute(f"SELECT count(*) FROM {parquet_source(path, b.org_id)}", org_id=b.org_id)
    raw = open(raw_path, "rb").read()
    assert raw.startswith(b"AIDENC1") and b"Revenue" not in raw  # application-encrypted upload


def test_audit_log_is_append_only(sales_dataset):
    from app.db import get_engine

    with get_engine().begin() as c:
        n = c.execute(text("SELECT count(*) FROM audit_logs")).scalar()
        assert n > 0
    with pytest.raises(Exception, match="append-only"):
        with get_engine().begin() as c:
            c.execute(text("UPDATE audit_logs SET action = 'x'"))
    with pytest.raises(Exception, match="append-only"):
        with get_engine().begin() as c:
            c.execute(text("DELETE FROM audit_logs"))


def test_secrets_not_logged_or_returned(sales_dataset, capsys):
    api = sales_dataset
    o = f"/api/orgs/{api.org_id}"
    hook = "https://hooks.slack.com/services/SECRET/SECRET/SECRET"
    r = api.post(f"{o}/alerts", json={"name": "a", "dataset_id": api.ds_id, "metric": {"field": "Revenue"},
                                      "condition": {"type": "threshold", "op": "lt", "threshold": 1},
                                      "channels": {"slack_webhook_url": hook}})
    assert hook not in r.text and hook not in api.get(f"{o}/alerts").text
    from app.observability import _redact

    ev = _redact(None, "", {"event": "x", "password": "p", "api_key": "k", "authorization": "Bearer t", "ok": 1})
    assert ev == {"event": "x", "password": "[REDACTED]", "api_key": "[REDACTED]", "authorization": "[REDACTED]", "ok": 1}
    out = capsys.readouterr().out
    assert "Sup3r-secret-pw" not in out and hook not in out


def test_session_cookie_flags(make_user):
    from fastapi.testclient import TestClient

    from app.main import app

    c = TestClient(app)
    r = c.post("/api/auth/register", json={"email": "c@example.com", "password": "Cookie-pass-123"})
    cookies = r.headers.get_list("set-cookie")
    sess = next(x for x in cookies if x.startswith("aidash_session="))
    assert "HttpOnly" in sess and "SameSite=lax" in sess
    csrf = next(x for x in cookies if x.startswith("aidash_csrf="))
    assert "HttpOnly" not in csrf


def test_user_enumeration_resistance(make_user):
    make_user(org=None)
    anon = new_client()
    r1 = anon.post("/api/auth/forgot-password", json={"email": "owner@example.com"})
    r2 = anon.post("/api/auth/forgot-password", json={"email": "ghost@example.com"})
    assert r1.status_code == r2.status_code == 200 and r1.json() == r2.json()
    a = anon.post("/api/auth/login", json={"email": "owner@example.com", "password": "bad-password-1"})
    b = anon.post("/api/auth/login", json={"email": "ghost@example.com", "password": "bad-password-1"})
    assert a.status_code == b.status_code == 401 and a.json() == b.json()


def test_rate_limiting(make_user, monkeypatch):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "rate_limit_enabled", True)
    anon = new_client()
    codes = [anon.post("/api/auth/login", json={"email": "z@example.com", "password": "whatever-123"}).status_code for _ in range(12)]
    assert 429 in codes


@pytest.mark.parametrize("nxt", ["//evil.example", "/\\evil.example", "https://evil.example", "/ok\\@evil.example", "/x\r\nSet-Cookie:a=b"])
def test_oidc_next_cannot_open_redirect(nxt, monkeypatch):
    from app.config import get_settings
    from app.security.crypto import verify_payload

    monkeypatch.setattr(get_settings(), "oidc_google_client_id", "cid")
    monkeypatch.setattr(get_settings(), "oidc_google_client_secret", "secret")
    r = new_client().c.get("/api/auth/oidc/google/start", params={"next": nxt}, follow_redirects=False)
    assert r.status_code == 302
    state = r.headers["location"].split("state=")[1].split("&")[0]
    from urllib.parse import unquote

    assert verify_payload(unquote(state))["next"] == "/app"


def test_every_db_dependency_commits_before_response():
    """A request-scoped yield dependency commits AFTER the response is sent (read-your-writes race across workers:
    37/40 register->/me sequences failed against 4 uvicorn workers). Every route's get_db must be function-scoped."""
    from fastapi.routing import APIRoute

    from app.db import get_db
    from app.main import app

    def walk(dep, path):
        for sub in dep.dependencies:
            if sub.call is get_db:
                assert sub.scope == "function", f"{path}: get_db must use scope='function'"
            walk(sub, path)

    checked = 0

    def routes(rs):
        for r in rs:
            yield r
            sub = getattr(r, "original_router", None)  # FastAPI >= 0.16x wraps include_router() results
            yield from routes(sub.routes if sub is not None else [])

    for r in routes(app.routes):
        if isinstance(r, APIRoute):
            walk(r.dependant, r.path)
            checked += 1
    assert checked > 50, checked


def test_spa_serving_assets_and_traversal(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from app.config import get_settings
    from app.main import create_app

    dist = tmp_path / "web"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><title>spa</title>")
    (dist / "assets" / "app-abc.js").write_text("console.log(1)")
    (tmp_path / "web2").mkdir()
    (tmp_path / "web2" / "secret.txt").write_text("nope")
    monkeypatch.setattr(get_settings(), "web_dist_dir", str(dist))
    c = TestClient(create_app())
    r = c.get("/assets/app-abc.js")
    assert r.status_code == 200 and "immutable" in r.headers["cache-control"]
    assert c.get("/assets/app-old.js").status_code == 404  # stale bundle after a deploy: real 404, not index.html
    deep = c.get("/dashboards/123")
    assert deep.status_code == 200 and "spa" in deep.text and deep.headers["cache-control"] == "no-cache"
    for p in ("/../web2/secret.txt", "/%2e%2e/web2/secret.txt", "/..%2fweb2/secret.txt"):
        assert "nope" not in c.get(p).text


def test_container_healthchecks(tmp_path, monkeypatch):
    import os
    import time

    from app import beat, cli

    hb = tmp_path / "hb"
    monkeypatch.setattr(beat, "HEARTBEAT_FILE", str(hb))
    assert cli.healthcheck("beat") == 1  # never beat
    beat.heartbeat()
    assert cli.healthcheck("beat") == 0
    os.utime(hb, (time.time() - 120, time.time() - 120))
    assert cli.healthcheck("beat") == 1  # stuck loop
    assert cli.healthcheck("worker") == 1  # no RQ worker registered for this host in tests


def test_totp_rfc6238_vector_and_replay():
    import base64

    from app.security import totp

    secret = base64.b32encode(b"12345678901234567890").decode().rstrip("=")
    assert totp.code_now(secret, at=59) == "287082"  # RFC 6238 appendix B (SHA-1), last 6 digits
    assert totp.code_now(secret, at=1111111109) == "081804"
    step = totp.verify(secret, "287082", at=59)
    assert step == 1
    assert totp.verify(secret, "287082", last_step=step, at=59) is None  # same code cannot be reused
    assert totp.verify(secret, "000000", at=59) is None and totp.verify(secret, "12ab", at=59) is None
    assert totp.verify(secret, totp.code_now(secret, at=59 + 30), at=59) == 2  # one step of drift accepted
    assert totp.verify(secret, totp.code_now(secret, at=59 + 90), at=59) is None


def test_mfa_enrolment_login_recovery_and_disable(make_user):
    import time

    from app.security import totp
    from tests.conftest import new_client

    api = make_user("mfa@example.com", password="Sup3r-secret-pw")
    r = api.post("/api/auth/mfa/setup")
    assert r.status_code == 200 and r.json()["otpauth_uri"].startswith("otpauth://totp/AIDash%3Amfa%40example.com?")
    secret = r.json()["secret"]
    assert api.post("/api/auth/mfa/enable", json={"code": "000000"}).status_code == 400
    r = api.post("/api/auth/mfa/enable", json={"code": totp.code_now(secret)})
    assert r.status_code == 200 and r.json()["user"]["mfa_enabled"] is True
    codes = r.json()["recovery_codes"]
    assert len(codes) == 10 and len(set(codes)) == 10

    # password alone no longer creates a session
    c = new_client()
    r = c.post("/api/auth/login", json={"email": "mfa@example.com", "password": "Sup3r-secret-pw"})
    assert r.status_code == 200 and r.json()["mfa_required"] is True and "aidash_session" not in c.c.cookies
    token = r.json()["mfa_token"]
    assert c.get("/api/auth/me").status_code == 401
    assert c.post("/api/auth/login/mfa", json={"mfa_token": token, "code": "123456"}).status_code == 401
    assert c.post("/api/auth/login/mfa", json={"mfa_token": "forged.token", "code": "1"}).status_code == 401
    nxt = totp.code_now(secret, at=time.time() + 30)  # the enrolment code's step is already used
    r = c.post("/api/auth/login/mfa", json={"mfa_token": token, "code": nxt})
    assert r.status_code == 200 and c.get("/api/auth/me").status_code == 200
    # replay of the same code in another browser is refused
    c2 = new_client()
    t2 = c2.post("/api/auth/login", json={"email": "mfa@example.com", "password": "Sup3r-secret-pw"}).json()["mfa_token"]
    assert c2.post("/api/auth/login/mfa", json={"mfa_token": t2, "code": nxt}).status_code == 401
    # recovery code: works once
    r = c2.post("/api/auth/login/mfa", json={"mfa_token": t2, "recovery_code": codes[0].upper()})
    assert r.status_code == 200 and r.json()["recovery_codes_left"] == 9
    c3 = new_client()
    t3 = c3.post("/api/auth/login", json={"email": "mfa@example.com", "password": "Sup3r-secret-pw"}).json()["mfa_token"]
    assert c3.post("/api/auth/login/mfa", json={"mfa_token": t3, "recovery_code": codes[0]}).status_code == 401
    # disabling needs password + a second factor
    assert api.post("/api/auth/mfa/disable", json={"password": "wrong", "recovery_code": codes[1]}).status_code == 400
    r = api.post("/api/auth/mfa/disable", json={"password": "Sup3r-secret-pw", "recovery_code": codes[1]})
    assert r.status_code == 200 and r.json()["user"]["mfa_enabled"] is False
    c4 = new_client()
    r = c4.post("/api/auth/login", json={"email": "mfa@example.com", "password": "Sup3r-secret-pw"})
    assert "user" in r.json() and c4.get("/api/auth/me").status_code == 200
    from sqlalchemy import select

    from app.db import session_scope
    from app.models import AuditLog

    with session_scope() as db:  # account-level events are not org-scoped
        actions = set(db.scalars(select(AuditLog.action).where(AuditLog.actor_email == "mfa@example.com")))
    assert {"user.mfa_enabled", "user.mfa_disabled", "user.mfa_failed"} <= actions


def test_failed_sign_in_is_audited_despite_rollback(make_user):
    from sqlalchemy import func, select

    from app.db import session_scope
    from app.models import AuditLog
    from tests.conftest import new_client

    make_user("victim@example.com")
    with session_scope() as db:
        before = db.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.action == "user.login_failed"))
    c = new_client()
    assert c.post("/api/auth/login", json={"email": "victim@example.com", "password": "wrong-password-1"}).status_code == 401
    with session_scope() as db:
        after = db.scalar(select(func.count()).select_from(AuditLog).where(AuditLog.action == "user.login_failed"))
    assert after == before + 1


def test_migrations_match_models():
    """The schema built by Alembic migrations has no drift from the SQLAlchemy models."""
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext

    from app.db import Base, get_engine

    with get_engine().connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn, opts={"compare_type": False}), Base.metadata)
    # server defaults/index naming aside, every table and column must exist on both sides
    structural = [d for d in diff if isinstance(d, tuple) and d[0] in ("add_table", "remove_table", "add_column", "remove_column")]
    assert structural == [], structural


def test_origin_check_allows_same_origin_and_dev_loopback_but_not_foreign(make_user, monkeypatch):
    from app.config import get_settings

    api = make_user()
    body = {"email": "owner@example.com", "password": "Sup3r-secret-pw"}
    hdr = lambda o: {"Origin": o}  # noqa: E731
    # same origin as the request host (testserver) and a dev loopback alias are fine
    assert api.post("/api/auth/login", json=body, headers=hdr("http://testserver")).status_code == 200
    s = get_settings()
    monkeypatch.setattr(s, "app_base_url", "http://localhost:8100")
    assert api.post("/api/auth/login", json=body, headers=hdr("http://127.0.0.1:8100")).status_code == 200
    # foreign origins and other ports are rejected, on login and on authenticated routes
    for o in ("https://evil.example", "http://localhost:9999", "http://127.0.0.1.evil.example:8100"):
        r = api.post("/api/auth/login", json=body, headers=hdr(o))
        assert r.status_code == 403 and r.json()["detail"] == "Cross-origin request rejected.", o
        assert api.post(f"/api/orgs/{api.org_id}/workspaces", json={"name": "w"}, headers=hdr(o)).status_code == 403
    # in production the loopback alias is not accepted
    monkeypatch.setattr(s, "env", "production")
    assert api.post("/api/auth/login", json=body, headers=hdr("http://127.0.0.1:8100")).status_code == 403

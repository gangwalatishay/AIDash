import io
import json
import os
import zipfile

import pytest

from tests.conftest import FIXTURES, O, ingest, new_client, upload

# ---------------------------------------------------------------- auth


def test_register_login_logout_and_password_reset(make_user):
    api = make_user(org=None)
    me = api.get("/api/auth/me").json()
    assert me["user"]["email"] == "owner@example.com" and me["user"]["email_verified"] is False
    # weak password rejected
    c2 = new_client()
    r = c2.post("/api/auth/register", json={"email": "x@example.com", "password": "short"})
    assert r.status_code == 422
    r = c2.post("/api/auth/register", json={"email": "owner@example.com", "password": "Another-pw-123"})
    assert r.status_code == 409
    r = c2.post("/api/auth/login", json={"email": "owner@example.com", "password": "wrong-password-1"})
    assert r.status_code == 401
    r = c2.post("/api/auth/login", json={"email": "OWNER@example.com", "password": "Sup3r-secret-pw"})
    assert r.status_code == 200
    assert api.post("/api/auth/logout").status_code == 200
    assert api.get("/api/auth/me").status_code == 401
    # verification + reset tokens via DB (emails go to the dev outbox; tokens stored hashed only)
    from sqlalchemy import select

    from app.db import session_scope
    from app.models import NotificationDelivery, UserToken

    with session_scope() as db:
        assert db.scalar(select(UserToken).where(UserToken.purpose == "verify_email")) is not None
        kinds = {d.kind for d in db.scalars(select(NotificationDelivery)).all()}
        assert "verify_email" in kinds
    assert c2.post("/api/auth/forgot-password", json={"email": "nobody@example.com"}).status_code == 200
    assert c2.post("/api/auth/reset-password", json={"token": "bogus", "password": "New-passw0rd-9"}).status_code == 400


def test_email_verification_and_reset_end_to_end(make_user, monkeypatch):
    captured = {}
    import app.api.auth as auth_mod

    real = auth_mod.new_token

    def spy(n=32):
        t = real(n)
        captured.setdefault("tokens", []).append(t)
        return t

    monkeypatch.setattr(auth_mod, "new_token", spy)
    api = make_user(org=None)
    token = captured["tokens"][0]
    assert api.post("/api/auth/verify-email", json={"token": token}).status_code == 200
    assert api.get("/api/auth/me").json()["user"]["email_verified"] is True
    assert api.post("/api/auth/verify-email", json={"token": token}).status_code == 400  # single use
    other = new_client()
    other.post("/api/auth/forgot-password", json={"email": "owner@example.com"})
    reset = captured["tokens"][-1]
    assert other.post("/api/auth/reset-password", json={"token": reset, "password": "Brand-new-pw-42"}).status_code == 200
    assert api.get("/api/auth/me").status_code == 401  # all sessions revoked
    assert other.post("/api/auth/login", json={"email": "owner@example.com", "password": "Brand-new-pw-42"}).status_code == 200


def test_csrf_required(make_user):
    api = make_user()
    r = api.c.post("/api/orgs", json={"name": "No CSRF"})  # raw client without header
    assert r.status_code == 403
    r = api.c.post("/api/orgs", json={"name": "Bad"}, headers={"X-CSRF-Token": "forged"})
    assert r.status_code == 403
    r = api.post("/api/orgs", json={"name": "Evil"}, headers={"Origin": "https://evil.example"})
    assert r.status_code == 403


# ---------------------------------------------------------------- full journey


def test_full_journey(sales_dataset):
    api = sales_dataset
    o = O(api)
    ds = api.get(f"{o}/datasets/{api.ds_id}").json()["dataset"]
    assert ds["current_version"]["row_count"] == 2000
    assert {c["name"] for c in ds["calculated_fields"]} == {"Profit Margin", "Avg Order Value"}
    prof = api.get(f"{o}/datasets/{api.ds_id}/versions/{ds['current_version']['id']}").json()["version"]["profile"]
    assert prof["extraction"]["empty_rows_removed"] == 3

    # auto dashboard, published
    dash = api.get(f"{o}/dashboards").json()["dashboards"][0]
    d = api.get(f"{o}/dashboards/{dash['id']}").json()["dashboard"]
    assert d["auto_generated"] and d["domain"] == "sales" and d["is_published"]
    cfg = d["config"]
    for w in cfg["widgets"]:
        if w["type"] == "insights":
            r = api.post(f"{o}/datasets/{api.ds_id}/insights", json={"filters": []})
        else:
            r = api.post(f"{o}/datasets/{api.ds_id}/query", json={"spec": w["query"], "type": "kpi" if w["type"] == "kpi" else "chart"})
        assert r.status_code == 200, (w["title"], r.text)
    # cached repeat
    w0 = next(w for w in cfg["widgets"] if w["type"] == "bar")
    r = api.post(f"{o}/datasets/{api.ds_id}/query", json={"spec": w0["query"]})
    assert r.json()["cached"] is True

    # edit chart: switch type, add breakdown, save draft, refresh, publish
    w0["type"] = "stacked_column"
    w0["query"]["breakdown"] = {"field": "Category"}
    cfg["filters"].append({"id": "f_new", "field": "Channel", "type": "multi_select", "label": "Channel", "scope": "all"})
    r = api.put(f"{o}/dashboards/{dash['id']}/draft", json={"config": cfg, "revision": d["revision"]})
    assert r.status_code == 200 and r.json()["has_unpublished_changes"] is True
    stale = api.put(f"{o}/dashboards/{dash['id']}/draft", json={"config": cfg, "revision": d["revision"]})
    assert stale.status_code == 409
    d2 = api.get(f"{o}/dashboards/{dash['id']}").json()["dashboard"]
    assert next(w for w in d2["config"]["widgets"] if w["id"] == w0["id"])["type"] == "stacked_column"
    assert d2["published_config"] != d2["draft_config"]
    assert api.post(f"{o}/dashboards/{dash['id']}/publish").status_code == 200

    # cross filter
    west = api.post(f"{o}/datasets/{api.ds_id}/query", json={"spec": {
        "dimensions": [{"field": "Category"}], "measures": [{"field": "Revenue"}],
        "filters": [{"field": "Region", "op": "in", "values": ["West"]}]}}).json()
    allr = api.post(f"{o}/datasets/{api.ds_id}/query", json={"spec": {"dimensions": [{"field": "Category"}], "measures": [{"field": "Revenue"}]}}).json()
    assert sum(r[1] for r in west["rows"]) < sum(r[1] for r in allr["rows"])

    # drill to records
    rec = api.post(f"{o}/datasets/{api.ds_id}/records", json={"filters": [{"field": "Order Date", "op": "period", "granularity": "month", "value": "2024-11-01"}], "limit": 50})
    assert rec.status_code == 200 and rec.json()["total"] > 0

    # calculated fields
    bad = api.post(f"{o}/datasets/{api.ds_id}/calculated-fields/validate", json={"name": "X", "expression": "SUM([Revenue]) - [Cost]"})
    assert bad.status_code == 422 and "aggregation" in bad.json()["detail"]["message"]
    ok = api.post(f"{o}/datasets/{api.ds_id}/calculated-fields", json={"name": "Net", "expression": "[Revenue] - [Cost]"})
    assert ok.status_code == 201 and ok.json()["calculated_field"]["kind"] == "row"
    r = api.post(f"{o}/datasets/{api.ds_id}/query", json={"spec": {"dimensions": [{"field": "Region"}], "measures": [{"field": "Net", "agg": "sum"}]}})
    assert r.status_code == 200 and len(r.json()["rows"]) == 5
    assert api.post(f"{o}/datasets/{api.ds_id}/calculated-fields", json={"name": "Region", "expression": "1"}).status_code == 422

    # data preparation creates a new version without touching the source
    recipe = ds["recipe"] + [{"op": "rename", "column": "Units", "to": "Quantity"}]
    prev = api.post(f"{o}/datasets/{api.ds_id}/recipe/preview", json={"recipe": recipe})
    assert prev.status_code == 200 and "Quantity" in prev.json()["columns"]
    r = api.put(f"{o}/datasets/{api.ds_id}/recipe", json={"recipe": recipe})
    assert r.status_code == 200
    vers = api.get(f"{o}/datasets/{api.ds_id}/versions").json()["versions"]
    assert vers[0]["mode"] == "recipe" and vers[0]["status"] == "ready" and vers[0]["is_current"]
    raw = api.get(f"{o}/datasets/{api.ds_id}/raw-preview?limit=5").json()
    assert "Units" in raw["columns"]  # staging (original) still has the source name


def test_versioning_append_replace_drift_restore(sales_dataset, tmp_path):
    api = sales_dataset
    o = O(api)
    # append the same sheet again -> rows double
    res = upload(api, "Q3_Sales_Report.xlsx")
    ingest(api, res["upload"], sheets=["Q3 Sales"], mode="append", target_dataset_id=api.ds_id)
    ds = api.get(f"{o}/datasets/{api.ds_id}").json()["dataset"]
    assert ds["current_version"]["row_count"] == 4000 and ds["current_version"]["mode"] == "append"
    # replace with a CSV whose columns were renamed -> drift requires mapping
    import csv

    src = os.path.join(FIXTURES, "sales_clean.csv")
    p = tmp_path / "renamed.csv"
    with open(src) as fi, open(p, "w", newline="") as fo:
        rows = list(csv.reader(fi))
        rows[0] = ["Sales Amount" if h == "Revenue" else h for h in rows[0]]
        csv.writer(fo).writerows(rows[:301])
    res = upload(api, "renamed.csv", path=str(p))
    v = ingest(api, res["upload"], mode="replace", target_dataset_id=api.ds_id)[0]
    vv = api.get(f"{o}/datasets/{api.ds_id}/versions/{v['id']}").json()["version"]
    assert vv["status"] == "needs_mapping"
    assert vv["drift"]["missing"] == ["Revenue"] and vv["drift"]["suggestions"]["Revenue"] == "Sales Amount"
    # the active snapshot is untouched while mapping is pending
    assert api.get(f"{o}/datasets/{api.ds_id}").json()["dataset"]["current_version"]["row_count"] == 4000
    r = api.post(f"{o}/datasets/{api.ds_id}/versions/{v['id']}/mapping", json={"mapping": {"Sales Amount": "Revenue"}})
    assert r.status_code == 200
    ds = api.get(f"{o}/datasets/{api.ds_id}").json()["dataset"]
    assert ds["current_version"]["row_count"] == 300
    q = api.post(f"{o}/datasets/{api.ds_id}/query", json={"spec": {"measures": [{"field": "Revenue"}]}})
    assert q.status_code == 200 and q.json()["rows"][0][0] > 0
    # compare versions
    vers = api.get(f"{o}/datasets/{api.ds_id}/versions").json()["versions"]
    first = vers[-1]["id"]
    cmp = api.post(f"{o}/datasets/{api.ds_id}/compare", json={"version_a": first, "version_b": ds["current_version"]["id"]}).json()
    assert cmp["a"]["rows"] == 2000 and cmp["b"]["rows"] == 300
    assert any(m["name"] == "Revenue" and m["change"] < 0 for m in cmp["metrics"])
    # restore v1
    r = api.post(f"{o}/datasets/{api.ds_id}/versions/{first}/restore")
    assert r.status_code == 200
    assert api.get(f"{o}/datasets/{api.ds_id}").json()["dataset"]["current_version"]["row_count"] == 2000


def test_failed_upload_does_not_break_dataset(sales_dataset, tmp_path):
    api = sales_dataset
    o = O(api)
    p = tmp_path / "empty_rows.csv"
    p.write_text("Order ID,Revenue\n")
    res = upload(api, "empty_rows.csv", path=str(p))
    v = ingest(api, res["upload"], mode="replace", target_dataset_id=api.ds_id)[0]
    vv = api.get(f"{o}/datasets/{api.ds_id}/versions/{v['id']}").json()["version"]
    assert vv["status"] == "failed" and "no data rows" in vv["error"]
    ds = api.get(f"{o}/datasets/{api.ds_id}").json()["dataset"]
    assert ds["status"] == "ready" and ds["current_version"]["row_count"] == 2000
    # retry is idempotent (still failed, no duplicate dataset)
    r = api.post(f"{o}/datasets/{api.ds_id}/versions/{v['id']}/retry")
    assert r.status_code == 200
    assert len(api.get(f"{o}/datasets").json()["datasets"]) == 1


def test_upload_rejections(make_user, tmp_path):
    api = make_user()
    o = O(api)
    bad = tmp_path / "evil.xlsx"
    bad.write_bytes(b"MZ" + os.urandom(200))
    with open(bad, "rb") as fh:
        r = api.post(f"{o}/uploads", files={"files": ("evil.xlsx", fh)}, data={"workspace_id": api.ws_id})
    assert r.json()["results"][0]["ok"] is False
    exe = tmp_path / "x.exe"
    exe.write_bytes(b"hello")
    with open(exe, "rb") as fh:
        r = api.post(f"{o}/uploads", files={"files": ("x.exe", fh)}, data={"workspace_id": api.ws_id})
    assert "Unsupported" in r.json()["results"][0]["error"]
    # macro-enabled workbook is accepted with macros stripped
    import openpyxl

    wbp = tmp_path / "m.xlsx"
    wb = openpyxl.Workbook()
    wb.active.append(["a", "b"])
    wb.active.append([1, 2])
    wb.save(wbp)
    buf = io.BytesIO()
    with zipfile.ZipFile(wbp) as zi, zipfile.ZipFile(buf, "w") as zo:
        for i in zi.infolist():
            zo.writestr(i, zi.read(i.filename))
        zo.writestr("xl/vbaProject.bin", b"\x00evil macro")
    buf.seek(0)
    r = api.post(f"{o}/uploads", files={"files": ("m.xlsx", buf)}, data={"workspace_id": api.ws_id})
    res = r.json()["results"][0]
    assert res["ok"] and res["upload"]["sanitization"]["removed_parts"] == ["xl/vbaProject.bin"]
    # multiple files in one request
    with open(os.path.join(FIXTURES, "sales_clean.csv"), "rb") as a, open(os.path.join(FIXTURES, "employees.xls"), "rb") as b:
        r = api.post(f"{o}/uploads", files=[("files", ("a.csv", a)), ("files", ("b.xls", b))], data={"workspace_id": api.ws_id})
    assert [x["ok"] for x in r.json()["results"]] == [True, True]
    logs = api.get(f"{o}/audit-logs").json()["items"]
    assert any(i["action"] == "upload.rejected" for i in logs)


def test_multi_sheet_separate_datasets(make_user):
    api = make_user()
    res = upload(api, "Q3_Sales_Report.xlsx")
    versions = ingest(api, res["upload"], sheets=["Q3 Sales", "Targets"])
    assert len({v["dataset_id"] for v in versions}) == 2
    names = sorted(d["name"] for d in api.get(f"{O(api)}/datasets").json()["datasets"])
    assert names == ["Q3_Sales_Report — Q3 Sales", "Q3_Sales_Report — Targets"]


# ---------------------------------------------------------------- collaboration & permissions


def invite_viewer(api, email="viewer@example.com", role="viewer"):
    r = api.post(f"{O(api)}/invitations", json={"email": email, "role": role})
    assert r.status_code == 201, r.text
    token = r.json()["accept_url"].split("token=")[1]
    v = new_client()
    assert v.post("/api/auth/register", json={"email": email, "password": "Viewer-pass-123"}).status_code == 201
    r = v.post(f"/api/invitations/{token}/accept")
    assert r.status_code == 200, r.text
    v.org_id, v.ws_id = api.org_id, api.ws_id
    return v


def test_viewer_permissions(sales_dataset):
    api = sales_dataset
    o = O(api)
    viewer = invite_viewer(api)
    dash = api.get(f"{o}/dashboards").json()["dashboards"][0]
    # viewer can read & query & export
    d = viewer.get(f"{o}/dashboards/{dash['id']}").json()["dashboard"]
    assert d["can_edit"] is False and "draft_config" not in d
    assert viewer.post(f"{o}/datasets/{api.ds_id}/query", json={"spec": {"measures": [{"field": "Revenue"}]}}).status_code == 200
    assert viewer.post(f"{o}/exports", json={"format": "pdf", "dashboard_id": dash["id"]}).status_code == 202
    # viewer cannot modify anything
    forbidden = [
        ("put", f"{o}/dashboards/{dash['id']}/draft", {"json": {"config": d["config"], "revision": d["revision"]}}),
        ("post", f"{o}/dashboards/{dash['id']}/publish", {}),
        ("delete", f"{o}/dashboards/{dash['id']}", {}),
        ("post", f"{o}/datasets/{api.ds_id}/calculated-fields", {"json": {"name": "x", "expression": "1"}}),
        ("put", f"{o}/datasets/{api.ds_id}/recipe", {"json": {"recipe": []}}),
        ("delete", f"{o}/datasets/{api.ds_id}", {}),
        ("post", f"{o}/invitations", {"json": {"email": "a@b.co"}}),
        ("post", f"{o}/alerts", {"json": {"name": "a", "dataset_id": api.ds_id, "metric": {}, "condition": {}}}),
        ("post", f"{o}/dashboards/{dash['id']}/shares", {"json": {"kind": "public"}}),
        ("get", f"{o}/uploads", {}),
        ("get", f"{o}/audit-logs", {}),
    ]
    for method, url, kw in forbidden:
        r = getattr(viewer, method)(url, **kw)
        assert r.status_code == 403, (method, url, r.status_code)
    with open(os.path.join(FIXTURES, "sales_clean.csv"), "rb") as fh:
        r = viewer.post(f"{o}/uploads", files={"files": ("a.csv", fh)}, data={"workspace_id": api.ws_id})
    assert r.status_code == 403
    # unpublished dashboards are hidden from viewers
    nd = api.post(f"{o}/dashboards", json={"name": "Draft only", "dataset_id": api.ds_id}).json()["dashboard"]
    assert nd["id"] not in [x["id"] for x in viewer.get(f"{o}/dashboards").json()["dashboards"]]
    assert viewer.get(f"{o}/dashboards/{nd['id']}").status_code == 404
    # role management
    members = api.get(f"{o}/members").json()["members"]
    me = next(m for m in members if m["is_you"])
    assert api.patch(f"{o}/members/{me['id']}", json={"role": "viewer"}).status_code == 409  # last admin
    vm = next(m for m in members if not m["is_you"])
    assert api.patch(f"{o}/members/{vm['id']}", json={"role": "editor"}).status_code == 200
    assert viewer.post(f"{o}/datasets/{api.ds_id}/calculated-fields", json={"name": "Two", "expression": "2"}).status_code == 201
    assert api.delete(f"{o}/members/{vm['id']}").status_code == 200
    assert viewer.get(f"{o}/dashboards").status_code == 404


def test_invitation_must_match_email(make_user):
    api = make_user()
    r = api.post(f"{O(api)}/invitations", json={"email": "right@example.com", "role": "editor"})
    token = r.json()["accept_url"].split("token=")[1]
    wrong = new_client()
    wrong.post("/api/auth/register", json={"email": "wrong@example.com", "password": "Wrong-pass-123"})
    assert wrong.post(f"/api/invitations/{token}/accept").status_code == 403
    inv_id = r.json()["invitation"]["id"]
    assert api.delete(f"{O(api)}/invitations/{inv_id}").status_code == 200
    assert new_client().get(f"/api/invitations/{token}").status_code == 404


# ---------------------------------------------------------------- sharing


def test_public_share_with_password_expiry_and_revocation(sales_dataset):
    api = sales_dataset
    o = O(api)
    dash = api.get(f"{o}/dashboards").json()["dashboards"][0]
    r = api.post(f"{o}/dashboards/{dash['id']}/shares", json={"kind": "public", "password": "open-sesame-1", "expires_in_days": 7})
    assert r.status_code == 201
    share = r.json()["share"]
    token = share["url"].rsplit("/", 1)[1]
    anon = new_client()
    assert anon.get(f"/api/public/shares/{token}").json() == {"requires_password": True, "kind": "public"}
    assert anon.post(f"/api/public/shares/{token}/unlock", json={"password": "nope-nope"}).status_code == 401
    access = anon.post(f"/api/public/shares/{token}/unlock", json={"password": "open-sesame-1"}).json()["access"]
    h = {"X-Share-Access": access}
    data = anon.get(f"/api/public/shares/{token}", headers=h).json()
    cfg = data["dashboard"]["config"]
    w = next(w for w in cfg["widgets"] if w["type"] == "bar")
    q = anon.post(f"/api/public/shares/{token}/widgets/{w['id']}/query", json={"filters": [{"field": "Region", "op": "in", "values": ["West"]}]}, headers=h)
    assert q.status_code == 200 and len(q.json()["rows"]) == 1
    # cannot filter on fields not exposed by the dashboard, nor see raw rows
    q = anon.post(f"/api/public/shares/{token}/widgets/{w['id']}/query", json={"filters": [{"field": "Cost", "op": "gt", "value": 0}]}, headers=h)
    assert q.status_code == 403
    assert anon.post(f"/api/public/shares/{token}/records", json={}, headers=h).status_code == 403
    assert anon.post(f"/api/public/shares/{token}/widgets/{w['id']}/query", json={}).status_code == 401
    # access tracked
    shares = api.get(f"{o}/dashboards/{dash['id']}/shares").json()["shares"]
    assert shares[0]["access_count"] >= 1
    log = api.get(f"{o}/dashboards/{dash['id']}/shares/{share['id']}/access").json()["items"]
    assert {i["outcome"] for i in log} >= {"granted", "bad_password"}
    # revoke
    assert api.delete(f"{o}/dashboards/{dash['id']}/shares/{share['id']}").status_code == 200
    assert anon.get(f"/api/public/shares/{token}", headers=h).status_code == 410
    assert anon.get("/api/public/shares/not-a-real-token").status_code == 404
    # embed requires origins
    assert api.post(f"{o}/dashboards/{dash['id']}/shares", json={"kind": "embed"}).status_code == 422
    e = api.post(f"{o}/dashboards/{dash['id']}/shares", json={"kind": "embed", "allowed_origins": ["https://intranet.example.com"]}).json()["share"]
    assert "<iframe" in e["embed_code"]


def test_expired_share(sales_dataset):
    api = sales_dataset
    o = O(api)
    dash = api.get(f"{o}/dashboards").json()["dashboards"][0]
    share = api.post(f"{o}/dashboards/{dash['id']}/shares", json={"kind": "public", "expires_in_days": 1}).json()["share"]
    from datetime import UTC, datetime, timedelta

    from app.db import session_scope
    from app.models import Share

    with session_scope() as db:
        s = db.get(Share, __import__("uuid").UUID(share["id"]))
        s.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    token = share["url"].rsplit("/", 1)[1]
    assert new_client().get(f"/api/public/shares/{token}").status_code == 410


# ---------------------------------------------------------------- exports


def _export(api, body):
    r = api.post(f"{O(api)}/exports", json=body)
    assert r.status_code == 202, r.text
    e = r.json()["export"]
    e = api.get(f"{O(api)}/exports/{e['id']}").json()["export"]
    assert e["status"] == "ready", e
    dl = api.get(e["download_url"])
    assert dl.status_code == 200
    return dl


def test_exports_respect_filters(sales_dataset):
    api = sales_dataset
    o = O(api)
    dash = api.get(f"{o}/dashboards").json()["dashboards"][0]
    cfg = api.get(f"{o}/dashboards/{dash['id']}").json()["dashboard"]["config"]
    flt = [{"field": "Region", "op": "in", "values": ["West"], "scope": "all"}]
    assert _export(api, {"format": "pdf", "dashboard_id": dash["id"], "filters": flt}).content[:5] == b"%PDF-"
    assert _export(api, {"format": "pptx", "dashboard_id": dash["id"], "filters": flt}).content[:2] == b"PK"
    bar = next(w for w in cfg["widgets"] if w["type"] == "bar")
    assert _export(api, {"format": "png", "dashboard_id": dash["id"], "widget_id": bar["id"]}).content[:4] == b"\x89PNG"
    csv_bytes = _export(api, {"format": "csv", "dashboard_id": dash["id"], "widget_id": bar["id"], "filters": flt}).content.decode("utf-8-sig")
    lines = [x for x in csv_bytes.splitlines() if x]
    assert len(lines) == 2 and "West" in lines[1]  # filter respected
    full = _export(api, {"format": "csv", "dataset_id": api.ds_id, "filters": flt}).content.decode("utf-8-sig").splitlines()
    west_rows = api.post(f"{o}/datasets/{api.ds_id}/records", json={"filters": flt[:1] and [{k: v for k, v in flt[0].items() if k != 'scope'}], "limit": 1}).json()["total"]
    assert len(full) - 1 == west_rows
    # tampered / expired download tokens are rejected
    assert api.get("/api/exports/download?token=abc.def").status_code == 403


# ---------------------------------------------------------------- alerts & schedules


def test_alerts_and_delivery(sales_dataset, monkeypatch):
    api = sales_dataset
    o = O(api)
    sent = []
    import app.services.notify as notify

    monkeypatch.setattr(notify, "send_slack_now", lambda url, text, blocks=None: sent.append(("slack", text)) or "sent")
    body = {"name": "Revenue below target", "dataset_id": api.ds_id,
            "metric": {"field": "Revenue", "agg": "sum", "time_field": "Order Date", "period": "month"},
            "condition": {"type": "threshold", "op": "lt", "threshold": 10_000_000},
            "channels": {"emails": ["boss@example.com"], "slack_webhook_url": "https://hooks.slack.com/services/T/B/X"}}
    r = api.post(f"{o}/alerts", json=body)
    assert r.status_code == 201, r.text
    a = r.json()["alert"]
    assert a["state"] == "triggered" and a["channels"]["slack"] is True
    assert "slack_webhook_url" not in str(r.json())  # secret never echoed
    # baseline evaluation does not notify; a test send does
    t = api.post(f"{o}/alerts/{a['id']}/test", json={"send": True})
    assert t.status_code == 200 and t.json()["notifications_queued"] == 2
    ev = api.get(f"{o}/alerts/{a['id']}/events").json()
    assert ev["events"][0]["state"] == "triggered"
    statuses = {d["channel"]: d["status"] for d in ev["deliveries"]}
    assert statuses["slack"] == "sent" and statuses["email"] == "not_configured"
    assert sent and "Revenue below target" in sent[0][1]
    # change alert (drop > 15%)
    body2 = {**body, "name": "Revenue drop", "condition": {"type": "change", "direction": "drop", "pct": 15}}
    r = api.post(f"{o}/alerts", json=body2)
    assert r.status_code == 201 and "change" in r.json()["evaluation"]
    # invalid alerts rejected
    bad = {**body, "metric": {"field": "Ghost", "agg": "sum"}}
    assert api.post(f"{o}/alerts", json=bad).status_code == 422
    assert api.post(f"{o}/alerts", json={**body, "condition": {"type": "change", "direction": "drop", "pct": 10}, "metric": {"field": "Revenue"}}).status_code == 422


def test_alert_fires_on_new_snapshot(sales_dataset, monkeypatch):
    api = sales_dataset
    o = O(api)
    calls = []
    import app.services.notify as notify

    monkeypatch.setattr(notify, "send_slack_now", lambda url, text, blocks=None: calls.append(text) or "sent")
    body = {"name": "Units above capacity", "dataset_id": api.ds_id, "metric": {"field": "Units", "agg": "sum"},
            "condition": {"type": "threshold", "op": "gt", "threshold": 20000},
            "channels": {"slack_webhook_url": "https://hooks.slack.com/services/T/B/Y"}}
    a = api.post(f"{o}/alerts", json=body).json()
    assert a["alert"]["state"] == "ok"  # ~12.8k units
    res = upload(api, "Q3_Sales_Report.xlsx")
    ingest(api, res["upload"], sheets=["Q3 Sales"], mode="append", target_dataset_id=api.ds_id)
    assert len(calls) == 1 and "Units above capacity" in calls[0]  # fired on transition into triggered
    res = upload(api, "Q3_Sales_Report.xlsx")
    ingest(api, res["upload"], sheets=["Q3 Sales"], mode="append", target_dataset_id=api.ds_id)
    assert len(calls) == 1  # still triggered: no duplicate notification
    events = api.get(f"{o}/alerts/{a['alert']['id']}/events").json()["events"]
    assert [e["state"] for e in events][:2] == ["triggered", "ok"]


def test_scheduled_reports(sales_dataset, monkeypatch):
    api = sales_dataset
    o = O(api)
    dash = api.get(f"{o}/dashboards").json()["dashboards"][0]
    assert api.post(f"{o}/schedules", json={"name": "x", "dashboard_id": dash["id"], "cron": "* * * * *",
                                            "channels": {"emails": ["a@example.com"]}}).status_code == 422
    assert api.post(f"{o}/schedules", json={"name": "x", "dashboard_id": dash["id"], "cron": "0 8 * * 1", "timezone": "Mars/Base",
                                            "channels": {"emails": ["a@example.com"]}}).status_code == 422
    r = api.post(f"{o}/schedules", json={"name": "Weekly", "dashboard_id": dash["id"], "cron": "0 8 * * 1",
                                         "timezone": "America/New_York", "channels": {"emails": ["a@example.com"]}})
    assert r.status_code == 201
    s = r.json()["schedule"]
    from datetime import datetime
    from zoneinfo import ZoneInfo

    nxt = datetime.fromisoformat(s["next_run_at"]).astimezone(ZoneInfo("America/New_York"))
    assert nxt.weekday() == 0 and nxt.hour == 8
    # force due and tick
    from app.db import session_scope
    from app.models import ReportSchedule
    from app.services.reports import tick_job

    with session_scope() as db:
        sch = db.get(ReportSchedule, __import__("uuid").UUID(s["id"]))
        sch.next_run_at = datetime(2020, 1, 1, tzinfo=ZoneInfo("UTC"))
    assert tick_job() == 1
    runs = api.get(f"{o}/schedules/{s['id']}/runs").json()["runs"]
    assert runs[0]["status"] == "success"
    deliveries = api.get(f"{o}/notifications?kind=report").json()["deliveries"]
    assert deliveries and deliveries[0]["target"] == "a@example.com"
    assert tick_job() == 0  # not due again


# ---------------------------------------------------------------- email ingest & misc


def test_email_to_ingest(sales_dataset):
    api = sales_dataset
    o = O(api)
    r = api.post(f"{o}/datasets/{api.ds_id}/inbound-email", json={"mode": "replace"})
    addr = r.json()["address"]
    anon = new_client()
    with open(os.path.join(FIXTURES, "Q3_Sales_Report.xlsx"), "rb") as fh:
        bad = anon.c.post("/api/inbound/email?secret=wrong", data={"recipient": addr}, files={"attachment-1": ("Q3.xlsx", fh)})
    assert bad.status_code == 403
    with open(os.path.join(FIXTURES, "Q3_Sales_Report.xlsx"), "rb") as fh:
        ok = anon.c.post("/api/inbound/email?secret=inbound-test-secret", data={"recipient": addr}, files={"attachment-1": ("Q3.xlsx", fh)})
    assert ok.json() == {"accepted": 1}
    vers = api.get(f"{o}/datasets/{api.ds_id}/versions").json()["versions"]
    assert vers[0]["version_number"] == 2 and vers[0]["status"] == "ready" and vers[0]["mode"] == "replace"


def test_integrations_disabled_state(make_user):
    api = make_user()
    r = api.get(f"{O(api)}/integrations").json()
    assert {a["provider"]: a["configured"] for a in r["available"]} == {"google_drive": False, "microsoft": False, "email": True}
    assert api.get(f"{O(api)}/integrations/google_drive/connect").status_code == 409


def test_health_and_metrics(make_user):
    api = make_user(org=None)
    assert api.get("/api/healthz").json() == {"status": "ok"}
    r = api.get("/api/readyz")
    assert r.status_code == 200 and r.json()["checks"] == {"database": "ok", "redis": "ok", "storage": "ok", "analytics": "ok"}
    assert b"aidash_http_request_seconds" in api.get("/metrics").content
    h = api.get("/api/healthz").headers
    assert h["x-content-type-options"] == "nosniff" and "frame-ancestors 'none'" in h["content-security-policy"]


def test_org_and_workspace_management(make_user):
    api = make_user()
    o = O(api)
    r = api.post(f"{o}/workspaces", json={"name": "Finance"})
    assert r.status_code == 201
    assert len(api.get(f"{o}/workspaces").json()["workspaces"]) == 2
    assert api.patch(o, json={"settings": {"currency": "EUR"}}).json()["organization"]["settings"]["currency"] == "EUR"
    assert api.patch(o, json={"settings": {"evil": 1}}).status_code == 422
    slug = api.get(o).json()["organization"]["slug"]
    assert api.delete(o).status_code == 400
    assert api.delete(f"{o}?confirm={slug}").status_code == 200
    assert api.get(o).status_code == 404


def test_alert_missing_threshold_is_validation_error(sales_dataset):
    api = sales_dataset
    r = api.post(f"{O(api)}/alerts", json={"name": "x", "dataset_id": api.ds_id, "metric": {"field": "Revenue"},
                                           "condition": {"type": "threshold", "op": "lt"}})
    assert r.status_code == 422


def test_share_of_deleted_dataset_is_not_found(sales_dataset):
    api = sales_dataset
    o = O(api)
    dash = api.get(f"{o}/dashboards").json()["dashboards"][0]
    token = api.post(f"{o}/dashboards/{dash['id']}/shares", json={"kind": "public"}).json()["share"]["url"].rsplit("/", 1)[1]
    assert api.delete(f"{o}/datasets/{api.ds_id}").status_code == 200
    assert new_client().get(f"/api/public/shares/{token}").status_code in (404, 410)


def test_public_share_exports(sales_dataset):
    api = sales_dataset
    o = O(api)
    dash = api.get(f"{o}/dashboards").json()["dashboards"][0]
    closed = api.post(f"{o}/dashboards/{dash['id']}/shares", json={"kind": "public"}).json()["share"]
    t_closed = closed["url"].rsplit("/", 1)[1]
    anon = new_client()
    assert anon.post(f"/api/public/shares/{t_closed}/exports", json={"format": "pdf"}).status_code == 403
    open_ = api.post(f"{o}/dashboards/{dash['id']}/shares", json={"kind": "public", "allow_export": True}).json()["share"]
    tok = open_["url"].rsplit("/", 1)[1]
    r = anon.post(f"/api/public/shares/{tok}/exports", json={"format": "pdf", "filters": [{"field": "Region", "op": "in", "values": ["West"]}]})
    assert r.status_code == 202, r.text
    e = anon.get(f"/api/public/shares/{tok}/exports/{r.json()['export']['id']}").json()["export"]
    assert e["status"] == "ready" and anon.get(e["download_url"]).content[:5] == b"%PDF-"
    # cannot poll the export through a different share, nor filter on hidden fields
    assert anon.get(f"/api/public/shares/{t_closed}/exports/{e['id']}").status_code == 404
    bad = anon.post(f"/api/public/shares/{tok}/exports", json={"format": "pdf", "filters": [{"field": "Cost", "op": "gt", "value": 0}]})
    assert bad.status_code == 403


def test_upload_preview_default_and_unknown_sheet(sales_dataset):
    api = sales_dataset
    up = api.get(f"{O(api)}/uploads").json()["uploads"][0]
    r = api.get(f"{O(api)}/uploads/{up['id']}/preview")
    assert r.status_code == 200 and r.json()["grid"][0][0].startswith("ACME")
    assert api.get(f"{O(api)}/uploads/{up['id']}/preview?sheet=Nope").status_code == 404


def test_regenerate_dashboard_reuses_calculated_fields(sales_dataset):
    api = sales_dataset
    o = O(api)
    r = api.post(f"{o}/datasets/{api.ds_id}/generate-dashboard")
    assert r.status_code == 201
    d = api.get(f"{o}/dashboards/{r.json()['dashboard']['id']}").json()["dashboard"]
    calcs_used = {m.get("calc") for w in d["config"]["widgets"] for m in (w["query"].get("measures") or [])}
    assert "Profit Margin" in calcs_used
    assert len(api.get(f"{o}/datasets/{api.ds_id}").json()["dataset"]["calculated_fields"]) == 2


def test_org_reports_capabilities_honestly(make_user):
    api = make_user("caps@example.com", org="Caps")
    caps = api.get(O(api)).json()["capabilities"]
    # test env has no SMTP host and no Anthropic key: both must be reported as unavailable
    assert caps["email"] is False
    assert caps["ai_narrative"] is False
    assert caps["inbound_email"] is True
    # no ClamAV in the test env: the UI must not claim files are scanned
    assert caps["malware_scan"] is False
    assert caps["max_upload_mb"] == 100


def test_reaper_fails_versions_whose_job_died(sales_dataset, monkeypatch):
    """A worker killed mid-job must not leave a version 'processing' forever."""
    from datetime import timedelta

    from app.config import get_settings
    from app.db import session_scope
    from app.models import DatasetVersion
    from app.services import ingestion

    api = sales_dataset
    o = O(api)
    with session_scope() as db:
        v = db.scalars(ingestion.select(DatasetVersion).where(DatasetVersion.dataset_id == api.ds_id)).first()
        stuck = DatasetVersion(org_id=v.org_id, dataset_id=v.dataset_id, version_number=99, mode="replace",
                               status="processing", progress=5, created_at=ingestion._now() - timedelta(minutes=10))
        db.add(stuck)
        db.flush()
        stuck_id = stuck.id
    monkeypatch.setattr(get_settings(), "rq_async", True)
    assert ingestion.reap_orphaned_jobs() == 1
    vs = {x["id"]: x for x in api.get(f"{o}/datasets/{api.ds_id}/versions").json()["versions"]}
    assert vs[str(stuck_id)]["status"] == "failed"
    assert "interrupted" in vs[str(stuck_id)]["error"]
    # the live snapshot is untouched
    assert api.get(f"{o}/datasets/{api.ds_id}").json()["dataset"]["status"] == "ready"


def test_upload_over_size_limit_is_rejected(make_user, monkeypatch, tmp_path):
    from app.config import get_settings

    api = make_user()
    monkeypatch.setattr(get_settings(), "max_upload_mb", 1)
    big = tmp_path / "big.csv"
    with open(big, "w") as fh:
        fh.write("a,b\n")
        while fh.tell() < 1_300_000:
            fh.write("1234567890,abcdefghij\n")
    with open(big, "rb") as fh:
        r = api.post(f"{O(api)}/uploads", files={"files": ("big.csv", fh)}, data={"workspace_id": api.ws_id})
    res = r.json()["results"][0]
    assert res["ok"] is False and res["status_code"] == 413 and "1 MB" in res["error"]
    # nothing half-written is left behind for the rejected file
    assert all(u["filename"] != "big.csv" for u in api.get(f"{O(api)}/uploads").json()["uploads"])


def test_concurrent_uploads_and_appends(make_user):
    """Parallel uploads from one tenant, and parallel appends into one dataset, must not collide
    (unique version numbers, correct row totals, no 500s)."""
    from concurrent.futures import ThreadPoolExecutor

    api = make_user()
    o = O(api)
    path = os.path.join(FIXTURES, "sales_clean.csv")

    def up_and_ingest(i):
        with open(path, "rb") as fh:
            r = api.post(f"{o}/uploads", files={"files": (f"s{i}.csv", fh)}, data={"workspace_id": api.ws_id})
        assert r.status_code == 201, r.text
        res = r.json()["results"][0]
        assert res["ok"], res
        return ingest(api, res["upload"], dataset_name=f"S{i}")[0]

    with ThreadPoolExecutor(max_workers=4) as ex:
        versions = list(ex.map(up_and_ingest, range(4)))
    assert len({v["dataset_id"] for v in versions}) == 4
    datasets = api.get(f"{o}/datasets").json()["datasets"]
    rows = {d["name"]: d["current_version"]["row_count"] for d in datasets}
    assert len(set(rows.values())) == 1 and all(n > 0 for n in rows.values())
    base_rows = next(iter(rows.values()))

    target = versions[0]["dataset_id"]

    def append(i):
        with open(path, "rb") as fh:
            r = api.post(f"{o}/uploads", files={"files": (f"a{i}.csv", fh)}, data={"workspace_id": api.ws_id})
        res = r.json()["results"][0]
        return api.post(f"{o}/uploads/{res['upload']['id']}/ingest", json={"mode": "append", "target_dataset_id": target})

    with ThreadPoolExecutor(max_workers=3) as ex:
        results = list(ex.map(append, range(3)))
    assert all(r.status_code == 200 for r in results), [r.text for r in results]
    vs = api.get(f"{o}/datasets/{target}/versions").json()["versions"]
    numbers = [v["version_number"] for v in vs]
    assert len(numbers) == len(set(numbers)) == 4
    assert all(v["status"] == "ready" for v in vs)
    cur = api.get(f"{o}/datasets/{target}").json()["dataset"]["current_version"]
    assert cur["row_count"] == base_rows * 4


def test_metrics_endpoint_is_protected(make_user, monkeypatch):
    from app.config import get_settings

    api = make_user(org=None)
    s = get_settings()
    monkeypatch.setattr(s, "metrics_token", "scrape-token-123")
    assert api.get("/metrics").status_code == 401
    assert api.get("/metrics", headers={"Authorization": "Bearer wrong"}).status_code == 401
    r = api.get("/metrics", headers={"Authorization": "Bearer scrape-token-123"})
    assert r.status_code == 200 and b"aidash_http_request_seconds" in r.content
    monkeypatch.setattr(s, "metrics_token", None)
    monkeypatch.setattr(s, "env", "production")
    assert api.get("/metrics").status_code == 404


def test_semantic_roles_and_sales_intelligence_api(sales_dataset, make_user):
    api = sales_dataset
    o = O(api)
    sem = api.get(f"{o}/datasets/{api.ds_id}/semantic").json()
    assert sem["roles"]["revenue"]["column"] == "Revenue" and sem["roles"]["revenue"]["source"] == "auto"
    assert any(c["key"] == "stock_on_hand" for c in sem["catalog"])
    r = api.get(f"{o}/datasets/{api.ds_id}/intelligence/sales")
    assert r.status_code == 200, r.text
    rep = r.json()
    assert rep["status"] == "ready" and rep["kpis"][0]["label"] == "Revenue"
    total = api.post(f"{o}/datasets/{api.ds_id}/query", json={"spec": {"measures": [{"field": "Revenue", "agg": "sum"}]}}).json()
    trend_sum = sum(p["value"] or 0 for p in rep["trend"]["points"])
    assert trend_sum == pytest.approx(total["rows"][0][0])  # the trend covers every row exactly once
    cur = rep["period"]["current"]
    in_window = api.post(f"{o}/datasets/{api.ds_id}/query", json={"spec": {
        "measures": [{"field": "Revenue", "agg": "sum"}],
        "filters": [{"field": rep["roles_used"]["date"]["column"], "op": "date_range",
                     "value": {"from": cur["start"], "to": cur["end"]}}]}}).json()
    assert rep["kpis"][0]["value"] == pytest.approx(in_window["rows"][0][0])
    assert all(set(f["evidence"]) <= {e["id"] for e in rep["evidence"]} for f in rep["findings"])
    mods = {m["key"]: m["status"] for m in api.get(f"{o}/intelligence/modules").json()["modules"]}
    assert mods["sales"] == "implemented" and mods["forecasting"] == "implemented" and mods["analyst"] == "experimental"

    # overrides: validated, persisted, audited, and they change the (cached) analysis
    bad = api.put(f"{o}/datasets/{api.ds_id}/semantic", json={"roles": {"revenue": "Region"}})
    assert bad.status_code == 422
    r = api.put(f"{o}/datasets/{api.ds_id}/semantic", json={"roles": {"revenue": None, "quantity": None}})
    assert r.status_code == 200 and r.json()["roles"]["revenue"]["column"] is None
    assert api.get(f"{o}/datasets/{api.ds_id}/intelligence/sales").json()["status"] == "insufficient"
    r = api.put(f"{o}/datasets/{api.ds_id}/semantic", json={"roles": {}, "reset": ["revenue", "quantity"]})
    assert r.json()["roles"]["revenue"]["source"] == "auto"
    assert api.get(f"{o}/datasets/{api.ds_id}/intelligence/sales").json()["status"] == "ready"
    logs = api.get(f"{o}/audit-logs").json()["items"]
    assert any(x["action"] == "dataset.semantic_updated" for x in logs)

    # viewers read but cannot remap; other tenants see nothing
    viewer = invite_viewer(api)
    assert viewer.get(f"{o}/datasets/{api.ds_id}/intelligence/sales").status_code == 200
    assert viewer.put(f"{o}/datasets/{api.ds_id}/semantic", json={"roles": {"revenue": None}}).status_code == 403
    other = make_user("intruder@example.com")
    assert other.get(f"{o}/datasets/{api.ds_id}/intelligence/sales").status_code in (403, 404)
    assert other.get(f"{O(other)}/datasets/{api.ds_id}/intelligence/sales").status_code == 404
    assert other.get(f"{O(other)}/datasets/{api.ds_id}/semantic").status_code == 404


def test_inventory_intelligence_api_with_linked_demand(make_user, tmp_path):
    import datetime as dt

    api = make_user()
    o = O(api)
    stock = tmp_path / "stock.csv"
    stock.write_text("SKU,Qty On Hand,Unit Cost,Lead Time (days),Last Movement Date\n"
                     "A-1,20,10,10,2025-06-28\nB-2,50,40,30,2024-06-01\nC-3,900,2,7,2025-06-25\n")
    lines = ["Order Date,SKU,Units Sold"]
    d = dt.date(2025, 4, 2)
    while d <= dt.date(2025, 6, 30):
        lines += [f"{d},A-1,3", f"{d},C-3,1"]
        d += dt.timedelta(days=1)
    sales = tmp_path / "sales.csv"
    sales.write_text("\n".join(lines) + "\n")
    ids = []
    for f in (stock, sales):
        up = upload(api, f.name, path=str(f))
        ids.append(ingest(api, up["upload"], dataset_name=f.stem)[0]["dataset_id"])
    stock_id, sales_id = ids
    r = api.get(f"{o}/datasets/{stock_id}/intelligence/inventory").json()
    assert r["status"] == "ready" and r["demand"] is None and "reorder" not in r
    assert {x["product"] for x in r["dead_stock"]} == {"B-2"}

    other = make_user("other-tenant@example.com")
    foreign = upload(other, sales.name, path=str(sales))
    foreign_id = ingest(other, foreign["upload"], dataset_name="theirs")[0]["dataset_id"]
    assert api.put(f"{o}/datasets/{stock_id}/semantic", json={"roles": {}, "demand_dataset_id": foreign_id}).status_code == 404

    assert api.put(f"{o}/datasets/{stock_id}/semantic", json={"roles": {}, "demand_dataset_id": sales_id}).status_code == 200
    assert api.get(f"{o}/datasets/{stock_id}/semantic").json()["links"]["demand_dataset_id"] == sales_id
    r = api.get(f"{o}/datasets/{stock_id}/intelligence/inventory").json()
    assert r["demand"]["matched_items"] == 2
    assert [x["product"] for x in r["reorder"]] == ["A-1"] and r["reorder"][0]["suggested_qty"] == 3 * 40 - 20
    assert [x["product"] for x in r["overstock"]] == ["C-3"]
    assert any(e["source"] == "demand" for e in r["evidence"])

    # recommendations built from the same analysis, with evidence attached; decisions are remembered
    recs = api.get(f"{o}/datasets/{stock_id}/recommendations").json()
    by = {r["key"]: r for r in recs["recommendations"]}
    assert by["inventory:reorder"]["records"]["rows"][0]["product"] == "A-1"
    assert by["inventory:reorder"]["evidence_items"] and recs["method"] == "rules"
    viewer = invite_viewer(api, email="inv-viewer@example.com")
    assert viewer.get(f"{o}/datasets/{stock_id}/recommendations").status_code == 200
    assert viewer.put(f"{o}/datasets/{stock_id}/recommendations/decision",
                      json={"key": "inventory:reorder", "status": "accepted"}).status_code == 403
    assert api.put(f"{o}/datasets/{stock_id}/recommendations/decision",
                   json={"key": "inventory:reorder", "status": "accepted", "note": "PO drafted"}).status_code == 200
    rec = next(r for r in api.get(f"{o}/datasets/{stock_id}/recommendations").json()["recommendations"] if r["key"] == "inventory:reorder")
    assert rec["status"] == "accepted" and rec["decision"]["note"] == "PO drafted"
    assert api.put(f"{o}/datasets/{stock_id}/recommendations/decision", json={"key": "inventory:reorder", "status": "open"}).status_code == 200
    rec = next(r for r in api.get(f"{o}/datasets/{stock_id}/recommendations").json()["recommendations"] if r["key"] == "inventory:reorder")
    assert rec["status"] == "open"
    assert api.put(f"{o}/datasets/{stock_id}/recommendations/decision", json={"key": "x", "status": "executed"}).status_code == 422
    assert other.get(f"{O(other)}/datasets/{stock_id}/recommendations").status_code == 404
    actions = [x["action"] for x in api.get(f"{o}/audit-logs").json()["items"]]
    assert "recommendation.accepted" in actions and "recommendation.open" in actions

    r = api.put(f"{o}/datasets/{stock_id}/semantic", json={"roles": {}, "clear_demand_dataset": True})
    assert r.json()["links"] == {}


def test_finance_intelligence_api(make_user, tmp_path):
    api = make_user()
    o = O(api)
    f = tmp_path / "receivables.csv"
    f.write_text("Invoice No,Customer,Invoice Date,Due Date,Amount Due\n"
                 "I1,Acme,2025-05-01,2025-05-31,1000\nI2,Acme,2025-02-01,2025-03-01,4000\nI3,Bolt,2025-06-20,2025-07-20,2500\n")
    up = upload(api, f.name, path=str(f))
    ds_id = ingest(api, up["upload"], dataset_name="AR")[0]["dataset_id"]
    r = api.get(f"{o}/datasets/{ds_id}/intelligence/finance", params={"as_of": "2025-06-30"})
    assert r.status_code == 200, r.text
    ag = r.json()["ageing"]
    assert ag["as_of"] == "2025-06-30" and ag["total"] == 7500 and ag["overdue"] == 5000
    assert api.get(f"{o}/datasets/{ds_id}/intelligence/finance", params={"as_of": "not-a-date"}).status_code == 422
    mods = {m["key"]: m["status"] for m in api.get(f"{o}/intelligence/modules").json()["modules"]}
    assert mods["finance"] == "implemented" and mods["inventory"] == "implemented" and mods["analyst"] == "experimental"


def test_ai_analyst_api_is_opt_in_permissioned_and_grounded(sales_dataset, make_user, monkeypatch):
    from app.config import get_settings
    from app.services import analyst
    from tests.test_analyst import FakeClient, text, tool_use

    api = sales_dataset
    o = O(api)
    url = f"{o}/datasets/{api.ds_id}/analyst"
    monkeypatch.setattr(get_settings(), "anthropic_api_key", None)
    r = api.post(url, json={"question": "What is revenue?"})
    assert r.status_code == 409 and r.json()["detail"]["reason"] == "not_configured"
    monkeypatch.setattr(get_settings(), "anthropic_api_key", "sk-test-not-real")
    r = api.post(url, json={"question": "What is revenue?"})
    assert r.status_code == 409 and r.json()["detail"]["reason"] == "disabled"
    assert api.get(o).json()["capabilities"]["ai_analyst"] is True
    viewer = invite_viewer(api)
    assert viewer.patch(o, json={"settings": {"ai_analyst": True}}).status_code == 403
    assert api.patch(o, json={"settings": {"ai_analyst": True}}).status_code == 200

    total = api.post(f"{o}/datasets/{api.ds_id}/query", json={"spec": {"measures": [{"field": "Revenue", "agg": "sum"}]}}).json()["rows"][0][0]
    fake = FakeClient([
        tool_use("run_query", {"title": "Total revenue", "spec": {"measures": [{"field": "Revenue", "agg": "sum"}]}}),
        text(f"Total revenue is {total:,.2f} [e1].\nFOLLOW-UP: How did it change by month?"),
    ])
    monkeypatch.setattr(analyst, "_client", lambda: fake)
    r = viewer.post(url, json={"question": "What is total revenue?", "history": [
        {"role": "user", "text": "hi"}, {"role": "assistant", "text": "Hello"}]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "answered" and body["evidence"][0]["rows"][0][0] == pytest.approx(total)
    assert body["dataset"]["id"] == api.ds_id
    sent = fake.calls[0]
    assert [m["role"] for m in sent] == ["user", "assistant", "user"]
    logs = api.get(f"{o}/audit-logs").json()["items"]
    entry = next(x for x in logs if x["action"] == "analyst.question")
    assert "What is" not in json.dumps(entry)  # the question text is not stored in the audit log

    other = make_user("snoop@example.com")
    assert other.post(f"{O(other)}/datasets/{api.ds_id}/analyst", json={"question": "revenue?"}).status_code == 404
    assert api.post(url, json={"question": "x" * 3000}).status_code == 422


def test_forecast_api(sales_dataset):
    api = sales_dataset
    o = O(api)
    r = api.get(f"{o}/datasets/{api.ds_id}/forecast", params={"metric": "revenue", "horizon": 3, "granularity": "week"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] in ("ready", "insufficient")
    if body["status"] == "ready":
        assert len(body["points"]) == 3 and body["reliability"] in ("good", "moderate", "low") and body["evidence"]
    for bad in ({"metric": "profit"}, {"horizon": 0}, {"granularity": "hour"}):
        assert api.get(f"{o}/datasets/{api.ds_id}/forecast", params=bad).status_code == 422

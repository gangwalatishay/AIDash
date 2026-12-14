"""Business actions: drafting from recommendations, validation, approval rules, export, isolation."""

from __future__ import annotations

import datetime as dt

import pytest

from app.engine.intel.actions import ActionError, draft_from_recommendation, next_status, validate_payload
from tests.conftest import O, ingest, upload
from tests.test_api_flows import invite_viewer

# ---------------------------------------------------------------- unit


@pytest.mark.nodb
def test_state_machine():
    assert next_status("draft", "submit") == "pending"
    assert next_status("pending", "approve") == "approved"
    assert next_status("approved", "complete") == "done"
    assert next_status("rejected", "revise") == "draft"
    for cur, ev in (("draft", "approve"), ("done", "cancel"), ("pending", "complete"), ("approved", "submit")):
        with pytest.raises(ActionError):
            next_status(cur, ev)


@pytest.mark.nodb
def test_payload_validation_and_totals():
    p = validate_payload("purchase_request", {"lines": [{"product": "A", "quantity": 4, "unit_cost": 2.5},
                                                        {"product": "B", "quantity": "3"}], "supplier": " Acme "})
    assert p["lines"][0]["line_total"] == 10.0 and p["lines"][1]["line_total"] is None and p["total"] == 10.0
    assert p["supplier"] == "Acme"
    for bad in ({"lines": []}, {"lines": [{"product": "A", "quantity": 0}]}, {"lines": [{"product": "", "quantity": 1}]},
                {"lines": [{"product": "A", "quantity": "nan"}]}, {"lines": [{"product": "A", "quantity": -1}]},
                {"lines": [{"product": "A", "quantity": 1, "unit_cost": 1e13}]}):
        with pytest.raises(ActionError):
            validate_payload("purchase_request", bad)
    with pytest.raises(ActionError, match="Description"):
        validate_payload("task", {})
    with pytest.raises(ActionError, match="Kind"):
        validate_payload("wire_transfer", {"lines": []})
    assert validate_payload("collection_followup", {"lines": [{"customer": "X", "amount": 5}, {"customer": "Y", "amount": 7}]})["total"] == 12


@pytest.mark.nodb
def test_draft_from_recommendation_keeps_frozen_source():
    rec = {"key": "inventory:reorder", "module": "inventory", "title": "Review reorder of 2 items",
           "finding": {"title": "2 items may run out", "detail": "..."}, "impact": {"amount": 300}, "action": "Check",
           "confidence": {"level": "high", "reasons": []}, "assumptions": ["a"], "evidence": ["e1"],
           "records": {"rows": [{"product": "A", "suggested_qty": 10, "suggested_cost": 100.0},
                                {"product": "B", "suggested_qty": 0, "suggested_cost": 0},
                                {"product": "C", "suggested_qty": 5, "suggested_cost": None}]}}
    kind, title, payload = draft_from_recommendation(rec, "v1")
    assert kind == "purchase_request" and title == "Purchase request: 2 items"
    assert [ln["product"] for ln in payload["lines"]] == ["A", "C"] and payload["lines"][0]["unit_cost"] == 10.0
    assert payload["source"]["evidence"] == ["e1"] and payload["source"]["dataset_version_id"] == "v1"
    kind, title, payload = draft_from_recommendation({**rec, "key": "sales:decline:Region:West", "records": None}, None)
    assert kind == "task" and payload["description"].startswith("2 items may run out")


# ---------------------------------------------------------------- API


@pytest.fixture
def stock_with_reorder(make_user, tmp_path):
    api = make_user()
    o = O(api)
    stock = tmp_path / "stock.csv"
    stock.write_text("SKU,Qty On Hand,Unit Cost,Lead Time (days)\nA-1,20,10,10\nC-3,900,2,7\n")
    lines = ["Order Date,SKU,Units Sold"]
    d = dt.date(2025, 4, 2)
    while d <= dt.date(2025, 6, 30):
        lines += [f"{d},A-1,3", f"{d},C-3,1"]
        d += dt.timedelta(days=1)
    sales = tmp_path / "sales.csv"
    sales.write_text("\n".join(lines) + "\n")
    ids = [ingest(api, upload(api, f.name, path=str(f))["upload"], dataset_name=f.stem)[0]["dataset_id"] for f in (stock, sales)]
    assert api.put(f"{o}/datasets/{ids[0]}/semantic", json={"roles": {}, "demand_dataset_id": ids[1]}).status_code == 200
    api.stock_id = ids[0]
    return api


def test_action_lifecycle_from_recommendation(stock_with_reorder):
    api = stock_with_reorder
    o = O(api)
    sid = api.stock_id
    r = api.post(f"{o}/datasets/{sid}/recommendations/action", json={"key": "inventory:reorder"})
    assert r.status_code == 201, r.text
    a = r.json()["action"]
    assert a["kind"] == "purchase_request" and a["status"] == "draft"
    assert a["payload"]["lines"] == [{"product": "A-1", "quantity": 100.0, "unit_cost": 10.0, "line_total": 1000.0, "note": ""}]
    assert a["payload"]["source"]["confidence"]["level"] and a["payload"]["source"]["evidence"]
    # the recommendation shows as accepted; a second draft for the same recommendation is refused
    recs = {x["key"]: x for x in api.get(f"{o}/datasets/{sid}/recommendations").json()["recommendations"]}
    assert recs["inventory:reorder"]["status"] == "accepted"
    dup = api.post(f"{o}/datasets/{sid}/recommendations/action", json={"key": "inventory:reorder"})
    assert dup.status_code == 409 and dup.json()["detail"]["action_id"] == a["id"]
    assert api.post(f"{o}/datasets/{sid}/recommendations/action", json={"key": "nope:x"}).status_code == 404

    aid = a["id"]
    # edits keep the frozen source even if the client sends another one
    r = api.patch(f"{o}/actions/{aid}", json={"payload": {"lines": [{"product": "A-1", "quantity": 80, "unit_cost": 10}],
                                                          "supplier": "Acme", "source": {"forged": True}}})
    assert r.status_code == 200 and r.json()["action"]["payload"]["total"] == 800
    assert "forged" not in r.json()["action"]["payload"]["source"]
    assert api.get(f"{o}/actions/{aid}/export.csv").status_code == 409  # not approved yet
    assert api.post(f"{o}/actions/{aid}/approve", json={}).status_code == 409  # must be submitted first
    assert api.post(f"{o}/actions/{aid}/submit", json={}).json()["action"]["status"] == "pending"
    assert api.patch(f"{o}/actions/{aid}", json={"title": "x"}).status_code == 409  # no edits after submit

    # a second admin exists → the requester can't approve their own request
    second = invite_viewer(api, email="admin2@example.com", role="admin")
    r = api.post(f"{o}/actions/{aid}/approve", json={})
    assert r.status_code == 403 and "Another admin" in r.json()["detail"]
    assert second.post(f"{o}/actions/{aid}/reject", json={}).status_code == 422  # a reason is required
    r = second.post(f"{o}/actions/{aid}/reject", json={"note": "Supplier minimum is 100"})
    assert r.json()["action"]["status"] == "rejected"
    api.post(f"{o}/actions/{aid}/revise", json={})
    api.patch(f"{o}/actions/{aid}", json={"payload": {"lines": [{"product": "A-1", "quantity": 100, "unit_cost": 10}]}})
    api.post(f"{o}/actions/{aid}/submit", json={})
    r = second.post(f"{o}/actions/{aid}/approve", json={"note": "OK"})
    a = r.json()["action"]
    assert a["status"] == "approved" and not a["self_approved"] and a["decided_by"]["id"]
    assert [h["event"] for h in a["history"]] == ["created", "edited", "submit", "reject", "revise", "edited", "submit", "approve"]

    csv_r = api.get(f"{o}/actions/{aid}/export.csv")
    assert csv_r.status_code == 200 and csv_r.text.splitlines()[:2] == ["product,quantity,unit_cost,line_total,note",
                                                                         "A-1,100.0,10.0,1000.0,"]
    assert "status: approved" in csv_r.text
    assert api.post(f"{o}/actions/{aid}/complete", json={}).json()["action"]["status"] == "done"
    assert api.post(f"{o}/actions/{aid}/cancel", json={}).status_code == 409
    listing = api.get(f"{o}/actions").json()
    assert listing["counts"] == {"done": 1} and "does not place orders" in listing["note"]

    from app.db import session_scope
    from app.models import AuditLog

    with session_scope() as db:
        events = {x.action for x in db.query(AuditLog).filter(AuditLog.target_id == aid)}
    assert {"action.created", "action.submit", "action.reject", "action.approve", "action.complete"} <= events


def test_sole_admin_self_approval_is_flagged_and_permissions(stock_with_reorder):
    api = stock_with_reorder
    o = O(api)
    r = api.post(f"{o}/actions", json={"kind": "task", "title": "Call supplier",
                                       "payload": {"description": "Ask about lead times", "source": {"forged": 1}}})
    assert r.status_code == 201 and "source" not in r.json()["action"]["payload"]
    aid = r.json()["action"]["id"]
    api.post(f"{o}/actions/{aid}/submit", json={})
    editor = invite_viewer(api, email="ed@example.com", role="editor")
    viewer = invite_viewer(api, email="vw@example.com", role="viewer")
    assert editor.post(f"{o}/actions/{aid}/approve", json={}).status_code == 403
    assert viewer.post(f"{o}/actions/{aid}/cancel", json={}).status_code == 403
    assert viewer.get(f"{o}/actions/{aid}").status_code == 200
    a = api.post(f"{o}/actions/{aid}/approve", json={}).json()["action"]
    assert a["status"] == "approved" and a["self_approved"] is True
    assert api.get(f"{o}/actions/{aid}/export.csv").status_code == 409  # a task has no lines
    # the assignee must belong to the org
    r = api.post(f"{o}/actions", json={"kind": "task", "title": "t", "payload": {"description": "d"},
                                       "assignee_id": "00000000-0000-0000-0000-000000000001"})
    assert r.status_code == 422
    r = api.post(f"{o}/actions", json={"kind": "task", "title": "t", "payload": {"description": "d"},
                                       "assignee_id": editor.get("/api/auth/me").json()["user"]["id"], "due_date": "2026-12-31"})
    assert r.status_code == 201 and r.json()["action"]["assignee"]["name"] and r.json()["action"]["due_date"] == "2026-12-31"


def test_actions_are_tenant_isolated(stock_with_reorder, make_user):
    api = stock_with_reorder
    aid = api.post(f"{O(api)}/actions", json={"kind": "task", "title": "t", "payload": {"description": "d"}}).json()["action"]["id"]
    other = make_user(email="iso@example.com", org="Iso")
    oo = O(other)
    for method, path in (("get", ""), ("patch", ""), ("post", "/submit"), ("get", "/export.csv")):
        r = getattr(other, method)(f"{oo}/actions/{aid}{path}", **({"json": {}} if method != "get" else {}))
        assert r.status_code == 404, (method, path)
    assert other.get(f"{oo}/actions").json()["actions"] == []
    assert other.post(f"{oo}/datasets/{api.stock_id}/recommendations/action", json={"key": "inventory:reorder"}).status_code == 404

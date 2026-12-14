"""Business actions: drafts → approval → done. Records for people; nothing is executed against outside systems.

Editors draft, edit, submit and complete; admins approve or reject. The requester can't approve their own request
unless they are the organization's only admin, and such approvals are flagged as self-approved.
"""

from __future__ import annotations

import csv
import io
import uuid
from datetime import UTC, date, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.deps import OrgCtx, editor, get_owned, viewer
from app.engine.intel.actions import (
    KINDS,
    TRANSITIONS,
    ActionError,
    draft_from_recommendation,
    next_status,
    validate_payload,
)
from app.infra import audit
from app.models import BusinessAction, Dataset, Membership, RecommendationDecision, Role, User

router = APIRouter(prefix="/api/orgs/{org_id}", tags=["actions"])
OPEN = ("draft", "pending", "approved")
EXPORT_COLUMNS = {"purchase_request": ["product", "quantity", "unit_cost", "line_total", "note"],
                  "collection_followup": ["customer", "amount", "note"]}


def _names(ctx: OrgCtx, ids: set[uuid.UUID | None]) -> dict[uuid.UUID, str]:
    ids = {i for i in ids if i}
    if not ids:
        return {}
    return {u.id: u.name or u.email for u in ctx.db.scalars(select(User).where(User.id.in_(ids))).all()}


def action_out(a: BusinessAction, names: dict[uuid.UUID, str]) -> dict[str, Any]:
    def who(i: uuid.UUID | None) -> dict[str, Any] | None:
        return {"id": str(i), "name": names.get(i, "Former member")} if i else None

    return {"id": str(a.id), "kind": a.kind, "kind_label": KINDS.get(a.kind, a.kind), "title": a.title, "status": a.status,
            "dataset_id": str(a.dataset_id) if a.dataset_id else None, "recommendation_key": a.recommendation_key,
            "payload": a.payload, "history": a.history, "assignee": who(a.assignee_id),
            "due_date": a.due_date.isoformat() if a.due_date else None, "created_by": who(a.created_by),
            "created_at": a.created_at.isoformat(), "updated_at": a.updated_at.isoformat(), "decided_by": who(a.decided_by),
            "decided_at": a.decided_at.isoformat() if a.decided_at else None, "self_approved": a.self_approved}


def _out(ctx: OrgCtx, a: BusinessAction) -> dict[str, Any]:
    return action_out(a, _names(ctx, {a.assignee_id, a.created_by, a.decided_by}))


def _event(a: BusinessAction, ctx: OrgCtx, event: str, note: str = "") -> None:
    a.history = [*(a.history or []), {"at": datetime.now(UTC).isoformat(), "by": str(ctx.user.id),
                                      "by_name": ctx.user.name or ctx.user.email, "event": event, "note": note}]
    a.updated_at = datetime.now(UTC)


def _check_assignee(ctx: OrgCtx, assignee_id: uuid.UUID | None) -> None:
    if assignee_id and not ctx.db.scalar(select(Membership).where(Membership.org_id == ctx.org_id,
                                                                  Membership.user_id == assignee_id)):
        raise HTTPException(status_code=422, detail="The assignee is not a member of this organization.")


@router.get("/actions")
def list_actions(status: str | None = None, dataset_id: uuid.UUID | None = None, ctx: OrgCtx = Depends(viewer)) -> dict[str, Any]:
    q = select(BusinessAction).where(BusinessAction.org_id == ctx.org_id)
    if status:
        q = q.where(BusinessAction.status.in_(status.split(",")))
    if dataset_id:
        q = q.where(BusinessAction.dataset_id == dataset_id)
    rows = ctx.db.scalars(q.order_by(BusinessAction.updated_at.desc()).limit(500)).all()
    names = _names(ctx, {i for a in rows for i in (a.assignee_id, a.created_by, a.decided_by)})
    counts = dict(ctx.db.execute(select(BusinessAction.status, func.count()).where(BusinessAction.org_id == ctx.org_id)
                                 .group_by(BusinessAction.status)).all())
    return {"actions": [action_out(a, names) for a in rows], "counts": counts,
            "note": "Actions are records for your team. Approving one does not place orders, send messages or change "
                    "other systems."}


@router.get("/actions/{action_id}")
def get_action(action_id: uuid.UUID, ctx: OrgCtx = Depends(viewer)) -> dict[str, Any]:
    return {"action": _out(ctx, get_owned(ctx.db, BusinessAction, action_id, ctx.org_id))}


class ActionIn(BaseModel):
    kind: str
    title: str = Field(min_length=1, max_length=300)
    dataset_id: uuid.UUID | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    assignee_id: uuid.UUID | None = None
    due_date: date | None = None


@router.post("/actions", status_code=201)
def create_action(body: ActionIn, request: Request, ctx: OrgCtx = Depends(editor)) -> dict[str, Any]:
    if body.dataset_id:
        get_owned(ctx.db, Dataset, body.dataset_id, ctx.org_id)
    _check_assignee(ctx, body.assignee_id)
    try:
        payload = validate_payload(body.kind, {k: v for k, v in body.payload.items() if k != "source"})
    except ActionError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    a = BusinessAction(org_id=ctx.org_id, dataset_id=body.dataset_id, kind=body.kind, title=body.title.strip(),
                       payload=payload, assignee_id=body.assignee_id, due_date=body.due_date, created_by=ctx.user.id,
                       history=[])
    _event(a, ctx, "created")
    ctx.db.add(a)
    ctx.db.flush()
    audit(ctx.db, "action.created", org_id=ctx.org_id, user=ctx.user, target_type="business_action", target_id=a.id,
          details={"kind": a.kind}, request=request)
    return {"action": _out(ctx, a)}


class FromRecIn(BaseModel):
    key: str = Field(min_length=3, max_length=300)


@router.post("/datasets/{dataset_id}/recommendations/action", status_code=201)
def draft_from_rec(dataset_id: uuid.UUID, body: FromRecIn, request: Request, ctx: OrgCtx = Depends(editor)) -> dict[str, Any]:
    from app.api.intelligence import recommendations

    ds = get_owned(ctx.db, Dataset, dataset_id, ctx.org_id)
    existing = ctx.db.scalar(select(BusinessAction).where(BusinessAction.org_id == ctx.org_id,
                                                          BusinessAction.dataset_id == ds.id,
                                                          BusinessAction.recommendation_key == body.key,
                                                          BusinessAction.status.in_(OPEN)))
    if existing is not None:
        raise HTTPException(status_code=409, detail={"message": "An open action already exists for this recommendation.",
                                                     "action_id": str(existing.id)})
    recs = {r["key"]: r for r in recommendations(dataset_id, ctx)["recommendations"]}
    rec = recs.get(body.key)
    if rec is None:
        raise HTTPException(status_code=404, detail="That recommendation no longer applies to the current data.")
    try:
        kind, title, payload = draft_from_recommendation(rec, str(ds.current_version_id) if ds.current_version_id else None)
    except ActionError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    a = BusinessAction(org_id=ctx.org_id, dataset_id=ds.id, recommendation_key=body.key, kind=kind, title=title,
                       payload=payload, created_by=ctx.user.id, history=[])
    _event(a, ctx, "created", f"Drafted from the recommendation “{rec['title']}”.")
    ctx.db.add(a)
    dec = ctx.db.scalar(select(RecommendationDecision).where(RecommendationDecision.dataset_id == ds.id,
                                                             RecommendationDecision.key == body.key))
    if dec is None:
        ctx.db.add(RecommendationDecision(org_id=ctx.org_id, dataset_id=ds.id, key=body.key, status="accepted",
                                          note="Action drafted.", decided_by=ctx.user.id))
    ctx.db.flush()
    audit(ctx.db, "action.created", org_id=ctx.org_id, user=ctx.user, target_type="business_action", target_id=a.id,
          details={"kind": kind, "recommendation": body.key}, request=request)
    return {"action": _out(ctx, a)}


class ActionPatch(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=300)
    payload: dict[str, Any] | None = None
    assignee_id: uuid.UUID | None = None
    clear_assignee: bool = False
    due_date: date | None = None
    clear_due_date: bool = False


@router.patch("/actions/{action_id}")
def update_action(action_id: uuid.UUID, body: ActionPatch, ctx: OrgCtx = Depends(editor)) -> dict[str, Any]:
    a = get_owned(ctx.db, BusinessAction, action_id, ctx.org_id)
    if a.status != "draft":
        raise HTTPException(status_code=409, detail="Only drafts can be edited. Reject or revise it first.")
    if body.payload is not None:
        try:  # the frozen source of a recommendation-based draft can't be edited
            src = {"source": a.payload["source"]} if "source" in (a.payload or {}) else {}
            a.payload = validate_payload(a.kind, {**{k: v for k, v in body.payload.items() if k != "source"}, **src})
        except ActionError as e:
            raise HTTPException(status_code=422, detail=str(e)) from e
    if body.title:
        a.title = body.title.strip()
    if body.assignee_id or body.clear_assignee:
        _check_assignee(ctx, body.assignee_id)
        a.assignee_id = None if body.clear_assignee else body.assignee_id
    if body.due_date or body.clear_due_date:
        a.due_date = None if body.clear_due_date else body.due_date
    _event(a, ctx, "edited")
    return {"action": _out(ctx, a)}


class TransitionIn(BaseModel):
    note: str = Field(default="", max_length=2000)


@router.post("/actions/{action_id}/{event}")
def transition(action_id: uuid.UUID, event: str, body: TransitionIn, request: Request,
               ctx: OrgCtx = Depends(editor)) -> dict[str, Any]:
    if event not in TRANSITIONS:
        raise HTTPException(status_code=404, detail="Not found")
    a = get_owned(ctx.db, BusinessAction, action_id, ctx.org_id)
    try:
        to = next_status(a.status, event)
    except ActionError as e:
        raise HTTPException(status_code=409, detail=str(e)) from e
    if event in ("approve", "reject"):
        if not ctx.can(Role.admin):
            raise HTTPException(status_code=403, detail="Only admins can approve or reject actions.")
        if event == "reject" and not body.note.strip():
            raise HTTPException(status_code=422, detail="Say why it is rejected.")
        self_approval = a.created_by == ctx.user.id
        if self_approval and event == "approve":
            admins = ctx.db.scalar(select(func.count()).select_from(Membership).where(
                Membership.org_id == ctx.org_id, Membership.role == Role.admin)) or 0
            if admins > 1:
                raise HTTPException(status_code=403, detail="Another admin must approve a request you created.")
        a.decided_by, a.decided_at = ctx.user.id, datetime.now(UTC)
        a.self_approved = bool(self_approval and event == "approve")
    if event == "revise":
        a.decided_by, a.decided_at, a.self_approved = None, None, False
    a.status = to
    _event(a, ctx, event, body.note.strip())
    audit(ctx.db, f"action.{event}", org_id=ctx.org_id, user=ctx.user, target_type="business_action", target_id=a.id,
          details={"kind": a.kind, "status": to, "self_approved": a.self_approved}, request=request)
    return {"action": _out(ctx, a)}


@router.get("/actions/{action_id}/export.csv")
def export_action(action_id: uuid.UUID, ctx: OrgCtx = Depends(viewer)) -> Response:
    a = get_owned(ctx.db, BusinessAction, action_id, ctx.org_id)
    if a.status not in ("approved", "done"):
        raise HTTPException(status_code=409, detail="Only approved actions can be exported.")
    lines = (a.payload or {}).get("lines") or []
    if not lines:
        raise HTTPException(status_code=409, detail="This action has no lines to export.")
    buf = io.StringIO()
    cols = EXPORT_COLUMNS.get(a.kind) or sorted(lines[0])
    w = csv.writer(buf)
    w.writerow(cols)
    for ln in lines:
        w.writerow([ln.get(c) if ln.get(c) is not None else "" for c in cols])
    names = _names(ctx, {a.decided_by})
    w.writerow([])
    w.writerow([f"{KINDS.get(a.kind, a.kind)} {a.id}", f"status: {a.status}",
                f"approved by: {names.get(a.decided_by, '') if a.decided_by else ''}",
                f"approved at: {a.decided_at.isoformat() if a.decided_at else ''}"])
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in a.title)[:60]
    return Response(buf.getvalue(), media_type="text/csv",
                    headers={"Content-Disposition": f'attachment; filename="{safe}.csv"'})

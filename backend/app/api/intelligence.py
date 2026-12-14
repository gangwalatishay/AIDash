"""Business semantic layer and intelligence module endpoints."""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.deps import OrgCtx, editor, get_owned, viewer
from app.engine.intel.finance import analyze_finance
from app.engine.intel.inventory import analyze_inventory
from app.engine.intel.registry import ENGINE_VERSION, MODULES
from app.engine.intel.sales import analyze_sales
from app.engine.semantic.roles import (
    ROLE_ORDER,
    ROLES,
    RoleMapping,
    infer_roles,
    merge_user_overrides,
    validate_override,
)
from app.infra import audit, rate_limit
from app.models import Dataset, RecommendationDecision
from app.services import analytics as svc

router = APIRouter(prefix="/api/orgs/{org_id}", tags=["intelligence"])


def role_mapping(snap: svc.Snapshot) -> tuple[RoleMapping, RoleMapping]:
    schema = snap.version.schema or []
    auto = infer_roles(schema, snap.version.profile)
    return auto, merge_user_overrides(auto, snap.ds.semantic, schema)


@router.get("/intelligence/modules")
def list_modules(ctx: OrgCtx = Depends(viewer)) -> dict[str, Any]:
    return {"modules": MODULES}


@router.get("/datasets/{dataset_id}/semantic")
def get_semantic(dataset_id: uuid.UUID, ctx: OrgCtx = Depends(viewer)) -> dict[str, Any]:
    ds = get_owned(ctx.db, Dataset, dataset_id, ctx.org_id)
    snap = svc.load_snapshot(ctx.db, ds)
    auto, merged = role_mapping(snap)
    catalog = [{"key": k, "label": ROLES[k].label, "group": ROLES[k].group, "types": sorted(ROLES[k].types),
                "description": ROLES[k].description} for k in ROLE_ORDER]
    return {"roles": merged.roles, "auto": auto.roles, "catalog": catalog, "links": (ds.semantic or {}).get("links", {}),
            "columns": [{"name": c["name"], "type": c["type"]} for c in snap.version.schema or []]}


class SemanticIn(BaseModel):
    roles: dict[str, str | None] = Field(max_length=64)  # role -> column (None = "not in my data")
    reset: list[str] = Field(default_factory=list, max_length=64)  # roles to hand back to automatic detection
    demand_dataset_id: uuid.UUID | None = None  # inventory: sales/issues dataset that supplies demand
    clear_demand_dataset: bool = False


@router.put("/datasets/{dataset_id}/semantic")
def put_semantic(dataset_id: uuid.UUID, body: SemanticIn, ctx: OrgCtx = Depends(editor)) -> dict[str, Any]:
    ds = get_owned(ctx.db, Dataset, dataset_id, ctx.org_id)
    snap = svc.load_snapshot(ctx.db, ds)
    schema = snap.version.schema or []
    saved = dict((ds.semantic or {}).get("roles") or {})
    for role, column in body.roles.items():
        err = validate_override(role, column, schema)
        if err:
            raise HTTPException(status_code=422, detail=err)
        saved[role] = {"column": column, "source": "user"}
    for role in body.reset:
        saved.pop(role, None)
    links = dict((ds.semantic or {}).get("links") or {})
    if body.demand_dataset_id:
        get_owned(ctx.db, Dataset, body.demand_dataset_id, ctx.org_id)  # same tenant only
        links["demand_dataset_id"] = str(body.demand_dataset_id)
    elif body.clear_demand_dataset:
        links.pop("demand_dataset_id", None)
    ds.semantic = {**(ds.semantic or {}), "roles": saved, "links": links}
    audit(ctx.db, "dataset.semantic_updated", org_id=ctx.org_id, user=ctx.user, target_type="dataset", target_id=ds.id,
          details={"roles": sorted(body.roles), "reset": body.reset, "links": links})
    _, merged = role_mapping(snap)
    return {"roles": merged.roles, "links": links}


@router.get("/datasets/{dataset_id}/intelligence/sales")
def sales_intelligence(dataset_id: uuid.UUID, version_id: uuid.UUID | None = None,
                       ctx: OrgCtx = Depends(viewer)) -> dict[str, Any]:
    ds = get_owned(ctx.db, Dataset, dataset_id, ctx.org_id)
    snap = svc.load_snapshot(ctx.db, ds, version_id)
    _, roles = role_mapping(snap)
    currency = (ctx.org.settings or {}).get("currency", "")
    return svc.run_cached("intel-sales", snap, {"roles": roles.roles, "currency": currency, "v": ENGINE_VERSION},
                    lambda qctx: analyze_sales(qctx, roles, currency))


@router.get("/datasets/{dataset_id}/intelligence/inventory")
def inventory_intelligence(dataset_id: uuid.UUID, ctx: OrgCtx = Depends(viewer)) -> dict[str, Any]:
    ds = get_owned(ctx.db, Dataset, dataset_id, ctx.org_id)
    snap = svc.load_snapshot(ctx.db, ds)
    _, roles = role_mapping(snap)
    currency = (ctx.org.settings or {}).get("currency", "")
    demand = None
    payload: dict[str, Any] = {"roles": roles.roles, "currency": currency, "v": ENGINE_VERSION}
    link = ((ds.semantic or {}).get("links") or {}).get("demand_dataset_id")
    demand_note = None
    if link:
        dds = ctx.db.get(Dataset, uuid.UUID(link))
        if dds is None or dds.org_id != ctx.org_id or dds.current_version_id is None:
            demand_note = "The linked demand dataset is no longer available."
        else:
            dsnap = svc.load_snapshot(ctx.db, dds)
            _, droles = role_mapping(dsnap)
            demand = (dsnap.ctx(), droles)
            payload["demand"] = {"version": str(dsnap.version.id), "calc": dsnap.calc_hash, "roles": droles.roles}
    elif roles.has("quantity", "date"):
        demand = None  # the stock dataset itself carries transactions
        payload["self_demand"] = True

    def run(qctx: Any) -> dict[str, Any]:
        d = demand if demand is not None else ((qctx, roles) if payload.get("self_demand") else None)
        out = analyze_inventory(qctx, roles, demand=d, currency=currency)
        if demand_note:
            out.setdefault("limitations", []).insert(0, demand_note)
        if link and demand is not None:
            out["demand_dataset"] = {"id": link}
        return out

    return svc.run_cached("intel-inventory", snap, payload, run)


@router.get("/datasets/{dataset_id}/intelligence/finance")
def finance_intelligence(dataset_id: uuid.UUID, as_of: dt.date | None = None, ctx: OrgCtx = Depends(viewer)) -> dict[str, Any]:
    ds = get_owned(ctx.db, Dataset, dataset_id, ctx.org_id)
    snap = svc.load_snapshot(ctx.db, ds)
    _, roles = role_mapping(snap)
    currency = (ctx.org.settings or {}).get("currency", "")
    payload = {"roles": roles.roles, "currency": currency, "v": ENGINE_VERSION, "as_of": as_of.isoformat() if as_of else None,
               "today": dt.date.today().isoformat()}  # the default ageing date can depend on today
    return svc.run_cached("intel-finance", snap, payload, lambda qctx: analyze_finance(qctx, roles, as_of, currency))


class HistoryTurn(BaseModel):
    role: str = Field(pattern="^(user|assistant)$")
    text: str = Field(max_length=8000)


class AskIn(BaseModel):
    question: str = Field(min_length=2, max_length=2000)
    history: list[HistoryTurn] = Field(default_factory=list, max_length=20)


@router.post("/datasets/{dataset_id}/analyst")
def ask_analyst(dataset_id: uuid.UUID, body: AskIn, ctx: OrgCtx = Depends(viewer)) -> dict[str, Any]:
    from app.engine.analyst.tools import AnalystSession
    from app.services import analyst

    ds = get_owned(ctx.db, Dataset, dataset_id, ctx.org_id)
    if not analyst.enabled(ctx.org.settings):
        from app.config import get_settings

        reason = "not_configured" if not get_settings().anthropic_api_key else "disabled"
        raise HTTPException(status_code=409, detail={"reason": reason, "message":
                            "The AI analyst needs an Anthropic API key on the server." if reason == "not_configured"
                            else "An admin can turn on the AI analyst in Settings → Sharing & AI."})
    rate_limit(f"analyst:{ctx.user.id}", 30, 3600)
    snap = svc.load_snapshot(ctx.db, ds)
    _, roles = role_mapping(snap)
    session = AnalystSession(snap.ctx(), roles, (ctx.org.settings or {}).get("currency", ""))
    try:
        res = analyst.ask(session, body.question.strip(), [h.model_dump() for h in body.history], ds.name, snap.version.profile)
    except analyst.AnalystUnavailable as e:
        raise HTTPException(status_code=503, detail={"reason": e.reason, "message":
                            "The AI service is busy or unreachable. Try again in a minute."}) from e
    audit(ctx.db, "analyst.question", org_id=ctx.org_id, user=ctx.user, target_type="dataset", target_id=ds.id,
          details={"status": res["status"], "queries": len(res["evidence"]), "question_chars": len(body.question)})
    res["dataset"] = {"id": str(ds.id), "name": ds.name, "version_id": str(snap.version.id)}
    return res


def _report(fn: Any, dataset_id: uuid.UUID, ctx: OrgCtx) -> dict[str, Any]:
    try:
        return fn(dataset_id, ctx=ctx)
    except HTTPException as e:
        if e.status_code in (404, 409):
            raise
        return {"status": "error", "message": str(e.detail)}


@router.get("/datasets/{dataset_id}/recommendations")
def recommendations(dataset_id: uuid.UUID, ctx: OrgCtx = Depends(viewer)) -> dict[str, Any]:
    from sqlalchemy import select

    from app.engine.intel.recommend import build

    ds = get_owned(ctx.db, Dataset, dataset_id, ctx.org_id)
    reports = {"sales": _report(sales_intelligence, dataset_id, ctx), "inventory": _report(inventory_intelligence, dataset_id, ctx),
               "finance": _report(finance_intelligence, dataset_id, ctx)}
    rows = ctx.db.scalars(select(RecommendationDecision).where(RecommendationDecision.dataset_id == ds.id,
                                                               RecommendationDecision.org_id == ctx.org_id)).all()
    fb = {r.key: {"status": r.status, "note": r.note, "by": str(r.decided_by) if r.decided_by else None,
                  "at": r.decided_at.isoformat()} for r in rows}
    recs = build(reports, fb)
    evidence = {m: {e["id"]: e for e in (rep.get("evidence") or [])} for m, rep in reports.items()}
    for r in recs:  # attach the evidence each recommendation cites, from its own module report
        r["evidence_items"] = [evidence[r["module"]][i] for i in r["evidence"] if i in evidence[r["module"]]]
    return {"recommendations": recs, "generated_from": {m: rep.get("status") for m, rep in reports.items()},
            "method": "rules", "note": "Recommendations are calculated from your data with fixed rules. They are "
                                       "suggestions for review; nothing is executed automatically."}


class DecisionIn(BaseModel):
    key: str = Field(min_length=3, max_length=300)
    status: str = Field(pattern="^(open|accepted|dismissed|done)$")
    note: str = Field(default="", max_length=2000)


@router.put("/datasets/{dataset_id}/recommendations/decision")
def decide(dataset_id: uuid.UUID, body: DecisionIn, ctx: OrgCtx = Depends(editor)) -> dict[str, Any]:
    from sqlalchemy import select

    ds = get_owned(ctx.db, Dataset, dataset_id, ctx.org_id)
    row = ctx.db.scalar(select(RecommendationDecision).where(RecommendationDecision.dataset_id == ds.id,
                                                             RecommendationDecision.key == body.key))
    if body.status == "open":
        if row is not None:
            ctx.db.delete(row)
    elif row is None:
        ctx.db.add(RecommendationDecision(org_id=ctx.org_id, dataset_id=ds.id, key=body.key, status=body.status,
                                          note=body.note, decided_by=ctx.user.id))
    else:
        row.status, row.note, row.decided_by, row.decided_at = body.status, body.note, ctx.user.id, dt.datetime.now(dt.UTC)
    audit(ctx.db, f"recommendation.{body.status}", org_id=ctx.org_id, user=ctx.user, target_type="dataset", target_id=ds.id,
          details={"key": body.key})
    return {"key": body.key, "status": body.status}


@router.get("/datasets/{dataset_id}/forecast")
def forecast(dataset_id: uuid.UUID, metric: str = "revenue", horizon: int = 6, granularity: str | None = None,
             ctx: OrgCtx = Depends(viewer)) -> dict[str, Any]:
    from app.engine.intel.forecast import METRIC_ROLES, SEASON, analyze_forecast

    if metric not in METRIC_ROLES:
        raise HTTPException(status_code=422, detail=f"metric must be one of {', '.join(METRIC_ROLES)}.")
    if granularity is not None and granularity not in SEASON:
        raise HTTPException(status_code=422, detail=f"granularity must be one of {', '.join(SEASON)}.")
    if not 1 <= horizon <= 30:
        raise HTTPException(status_code=422, detail="horizon must be between 1 and 30.")
    ds = get_owned(ctx.db, Dataset, dataset_id, ctx.org_id)
    snap = svc.load_snapshot(ctx.db, ds)
    _, roles = role_mapping(snap)
    payload = {"roles": roles.roles, "v": ENGINE_VERSION, "m": metric, "h": horizon, "g": granularity}
    return svc.run_cached("intel-forecast", snap, payload,
                          lambda qctx: analyze_forecast(qctx, roles, metric, horizon, granularity))

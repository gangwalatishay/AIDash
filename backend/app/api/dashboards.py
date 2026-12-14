from __future__ import annotations

import copy
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func, select

from app.config import get_settings
from app.deps import OrgCtx, editor, get_owned, viewer
from app.infra import audit
from app.models import Dashboard, Dataset, Role, Share, ShareAccessLog, Workspace
from app.security.crypto import decrypt_secret, encrypt_secret, hash_token, new_token
from app.security.passwords import hash_password

router = APIRouter(prefix="/api/orgs/{org_id}", tags=["dashboards"])

WIDGET_TYPES = {"kpi", "line", "area", "bar", "column", "stacked_bar", "stacked_column", "donut", "pie", "scatter",
                "combo", "table", "map", "insights", "text", "records"}
FILTER_TYPES = {"multi_select", "date_range", "numeric_range", "search"}
MAX_CONFIG_BYTES = 512 * 1024


class Layout(BaseModel):
    x: int = Field(ge=0, le=48)
    y: int = Field(ge=0, le=10000)
    w: int = Field(ge=1, le=12)
    h: int = Field(ge=1, le=60)


class WidgetModel(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    type: str
    title: str = Field(default="", max_length=300)
    subtitle: str | None = Field(default=None, max_length=500)
    layout: Layout
    query: dict[str, Any] = Field(default_factory=dict)
    options: dict[str, Any] = Field(default_factory=dict)

    @field_validator("type")
    @classmethod
    def _t(cls, v: str) -> str:
        if v not in WIDGET_TYPES:
            raise ValueError(f"unsupported widget type '{v}'")
        return v


class FilterModel(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    field: str = Field(min_length=1, max_length=300)
    type: str
    label: str = Field(default="", max_length=300)
    scope: Literal["all"] | list[str] = "all"
    default: Any = None

    @field_validator("type")
    @classmethod
    def _t(cls, v: str) -> str:
        if v not in FILTER_TYPES:
            raise ValueError(f"unsupported filter type '{v}'")
        return v


class ConfigModel(BaseModel):
    widgets: list[WidgetModel] = Field(default_factory=list, max_length=60)
    filters: list[FilterModel] = Field(default_factory=list, max_length=30)
    theme: dict[str, Any] = Field(default_factory=dict)
    rationale: list[str] = Field(default_factory=list)
    version: int = 1


def validate_config(cfg: dict[str, Any]) -> dict[str, Any]:
    if len(json.dumps(cfg)) > MAX_CONFIG_BYTES:
        raise HTTPException(status_code=413, detail="Dashboard configuration is too large.")
    try:
        model = ConfigModel.model_validate(cfg)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(status_code=422, detail=f"Invalid dashboard configuration: {e}") from e
    ids = [w.id for w in model.widgets]
    if len(ids) != len(set(ids)):
        raise HTTPException(status_code=422, detail="Widget ids must be unique.")
    return model.model_dump()


def dashboard_out(d: Dashboard, ctx_role: Role | None, ds: Dataset | None = None) -> dict[str, Any]:
    can_edit = ctx_role in (Role.admin, Role.editor)
    out = {
        "id": str(d.id), "name": d.name, "description": d.description, "dataset_id": str(d.dataset_id),
        "workspace_id": str(d.workspace_id), "auto_generated": d.auto_generated, "domain": d.domain,
        "revision": d.revision, "has_unpublished_changes": d.has_unpublished_changes if can_edit else False,
        "published_at": d.published_at.isoformat() if d.published_at else None,
        "created_at": d.created_at.isoformat(), "updated_at": d.updated_at.isoformat(),
        "is_published": d.published_config is not None,
    }
    if ds is not None:
        out["dataset_name"] = ds.name
    return out


def _dash(ctx: OrgCtx, dashboard_id: uuid.UUID) -> Dashboard:
    return get_owned(ctx.db, Dashboard, dashboard_id, ctx.org_id)


@router.get("/dashboards")
def list_dashboards(workspace_id: uuid.UUID | None = None, dataset_id: uuid.UUID | None = None,
                    ctx: OrgCtx = Depends(viewer)) -> dict[str, Any]:
    q = select(Dashboard, Dataset).join(Dataset, Dataset.id == Dashboard.dataset_id).where(Dashboard.org_id == ctx.org_id)
    if workspace_id:
        q = q.where(Dashboard.workspace_id == workspace_id)
    if dataset_id:
        q = q.where(Dashboard.dataset_id == dataset_id)
    if not ctx.can(Role.editor):
        q = q.where(Dashboard.published_config.is_not(None))
    rows = ctx.db.execute(q.order_by(Dashboard.updated_at.desc())).all()
    out = []
    for d, ds in rows:
        item = dashboard_out(d, ctx.role, ds)
        cfg = d.draft_config if ctx.can(Role.editor) else d.published_config
        item["widget_count"] = len((cfg or {}).get("widgets", []))
        out.append(item)
    return {"dashboards": out}


class DashboardIn(BaseModel):
    name: str = Field(min_length=1, max_length=300)
    dataset_id: uuid.UUID
    description: str = Field(default="", max_length=5000)
    config: dict[str, Any] | None = None


@router.post("/dashboards", status_code=201)
def create_dashboard(body: DashboardIn, request: Request, ctx: OrgCtx = Depends(editor)) -> dict[str, Any]:
    ds = get_owned(ctx.db, Dataset, body.dataset_id, ctx.org_id)
    cfg = validate_config(body.config or {"widgets": [], "filters": []})
    d = Dashboard(org_id=ctx.org_id, workspace_id=ds.workspace_id, dataset_id=ds.id, name=body.name.strip(),
                  description=body.description, draft_config=cfg, published_config=None, created_by=ctx.user.id)
    ctx.db.add(d)
    ctx.db.flush()
    audit(ctx.db, "dashboard.created", org_id=ctx.org_id, user=ctx.user, target_type="dashboard", target_id=d.id, request=request)
    return {"dashboard": dashboard_out(d, ctx.role, ds)}


@router.get("/dashboards/{dashboard_id}")
def get_dashboard(dashboard_id: uuid.UUID, ctx: OrgCtx = Depends(viewer)) -> dict[str, Any]:
    d = _dash(ctx, dashboard_id)
    ds = ctx.db.get(Dataset, d.dataset_id)
    out = dashboard_out(d, ctx.role, ds)
    if ctx.can(Role.editor):
        out["draft_config"] = d.draft_config
        out["published_config"] = d.published_config
        out["config"] = d.draft_config
    else:
        if d.published_config is None:
            raise HTTPException(status_code=404, detail="This dashboard has not been published yet.")
        out["config"] = d.published_config
    out["can_edit"] = ctx.can(Role.editor)
    return {"dashboard": out}


class DraftIn(BaseModel):
    config: dict[str, Any]
    revision: int


@router.put("/dashboards/{dashboard_id}/draft")
def save_draft(dashboard_id: uuid.UUID, body: DraftIn, ctx: OrgCtx = Depends(editor)) -> dict[str, Any]:
    d = ctx.db.scalar(select(Dashboard).where(Dashboard.id == dashboard_id, Dashboard.org_id == ctx.org_id).with_for_update())
    if d is None:
        raise HTTPException(status_code=404, detail="Not found")
    if body.revision != d.revision:
        raise HTTPException(status_code=409, detail={"message": "This dashboard was changed by someone else. Reload to see the latest version.",
                                                     "revision": d.revision})
    d.draft_config = validate_config(body.config)
    d.revision += 1
    d.has_unpublished_changes = d.draft_config != d.published_config
    d.updated_at = datetime.now(UTC)
    return {"revision": d.revision, "has_unpublished_changes": d.has_unpublished_changes, "saved_at": d.updated_at.isoformat()}


@router.post("/dashboards/{dashboard_id}/publish")
def publish(dashboard_id: uuid.UUID, request: Request, ctx: OrgCtx = Depends(editor)) -> dict[str, Any]:
    d = _dash(ctx, dashboard_id)
    d.published_config = copy.deepcopy(d.draft_config)
    d.published_at, d.published_by = datetime.now(UTC), ctx.user.id
    d.has_unpublished_changes = False
    d.revision += 1
    audit(ctx.db, "dashboard.published", org_id=ctx.org_id, user=ctx.user, target_type="dashboard", target_id=d.id,
          details={"widgets": len(d.published_config.get("widgets", []))}, request=request)
    return {"dashboard": dashboard_out(d, ctx.role), "revision": d.revision}


@router.post("/dashboards/{dashboard_id}/discard-draft")
def discard_draft(dashboard_id: uuid.UUID, ctx: OrgCtx = Depends(editor)) -> dict[str, Any]:
    d = _dash(ctx, dashboard_id)
    if d.published_config is None:
        raise HTTPException(status_code=409, detail="There is no published version to revert to.")
    d.draft_config = copy.deepcopy(d.published_config)
    d.has_unpublished_changes = False
    d.revision += 1
    return {"config": d.draft_config, "revision": d.revision}


class DashboardPatch(BaseModel):
    name: str | None = Field(default=None, max_length=300)
    description: str | None = Field(default=None, max_length=5000)
    workspace_id: uuid.UUID | None = None


@router.patch("/dashboards/{dashboard_id}")
def update_dashboard(dashboard_id: uuid.UUID, body: DashboardPatch, ctx: OrgCtx = Depends(editor)) -> dict[str, Any]:
    d = _dash(ctx, dashboard_id)
    if body.name:
        d.name = body.name.strip()
    if body.description is not None:
        d.description = body.description
    if body.workspace_id:
        get_owned(ctx.db, Workspace, body.workspace_id, ctx.org_id)
        d.workspace_id = body.workspace_id
    d.updated_at = datetime.now(UTC)
    return {"dashboard": dashboard_out(d, ctx.role)}


@router.delete("/dashboards/{dashboard_id}")
def delete_dashboard(dashboard_id: uuid.UUID, request: Request, ctx: OrgCtx = Depends(editor)) -> dict[str, bool]:
    d = _dash(ctx, dashboard_id)
    ctx.db.delete(d)
    audit(ctx.db, "dashboard.deleted", org_id=ctx.org_id, user=ctx.user, target_type="dashboard", target_id=d.id,
          details={"name": d.name}, request=request)
    return {"ok": True}


@router.post("/dashboards/{dashboard_id}/duplicate", status_code=201)
def duplicate(dashboard_id: uuid.UUID, ctx: OrgCtx = Depends(editor)) -> dict[str, Any]:
    d = _dash(ctx, dashboard_id)
    nd = Dashboard(org_id=ctx.org_id, workspace_id=d.workspace_id, dataset_id=d.dataset_id, name=f"{d.name} (copy)"[:300],
                   description=d.description, draft_config=copy.deepcopy(d.draft_config), created_by=ctx.user.id)
    ctx.db.add(nd)
    ctx.db.flush()
    return {"dashboard": dashboard_out(nd, ctx.role)}


# ---------------------------------------------------------------- sharing


class ShareIn(BaseModel):
    kind: Literal["public", "embed"] = "public"
    password: str | None = Field(default=None, max_length=200)
    expires_in_days: int | None = Field(default=None, ge=1, le=365)
    allowed_origins: list[str] = Field(default_factory=list, max_length=20)
    allow_export: bool = False
    allow_underlying_data: bool = False

    @field_validator("allowed_origins")
    @classmethod
    def _origins(cls, v: list[str]) -> list[str]:
        import re

        out = []
        for o in v:
            o = o.strip().rstrip("/")
            if not re.fullmatch(r"https?://[A-Za-z0-9.\-]+(:\d+)?", o):
                raise ValueError(f"Invalid origin '{o}' (use e.g. https://intranet.example.com)")
            out.append(o)
        return out


def share_url(kind: str, token: str) -> str:
    base = get_settings().app_base_url.rstrip("/")
    return f"{base}/embed/{token}" if kind == "embed" else f"{base}/s/{token}"


def share_out(s: Share) -> dict[str, Any]:
    now = datetime.now(UTC)
    token = decrypt_secret(s.token_encrypted)
    status = "revoked" if s.revoked_at else "expired" if (s.expires_at and s.expires_at < now) else "active"
    url = share_url(s.kind, token)
    out = {"id": str(s.id), "kind": s.kind, "url": url, "status": status, "password_protected": s.password_hash is not None,
           "expires_at": s.expires_at.isoformat() if s.expires_at else None, "allowed_origins": s.allowed_origins,
           "allow_export": s.allow_export, "allow_underlying_data": s.allow_underlying_data,
           "access_count": s.access_count, "last_accessed_at": s.last_accessed_at.isoformat() if s.last_accessed_at else None,
           "created_at": s.created_at.isoformat()}
    if s.kind == "embed":
        out["embed_code"] = (f'<iframe src="{url}" width="100%" height="720" style="border:0" '
                             f'loading="lazy" referrerpolicy="strict-origin" title="AIDash dashboard"></iframe>')
    return out


@router.get("/dashboards/{dashboard_id}/shares")
def list_shares(dashboard_id: uuid.UUID, ctx: OrgCtx = Depends(editor)) -> dict[str, Any]:
    d = _dash(ctx, dashboard_id)
    rows = ctx.db.scalars(select(Share).where(Share.dashboard_id == d.id, Share.org_id == ctx.org_id).order_by(Share.created_at.desc())).all()
    return {"shares": [share_out(s) for s in rows], "workspace_link": f"{get_settings().app_base_url}/app/{ctx.org_id}/dashboards/{d.id}"}


@router.post("/dashboards/{dashboard_id}/shares", status_code=201)
def create_share(dashboard_id: uuid.UUID, body: ShareIn, request: Request, ctx: OrgCtx = Depends(editor)) -> dict[str, Any]:
    d = _dash(ctx, dashboard_id)
    settings = ctx.org.settings or {}
    if not settings.get("allow_public_sharing", True):
        raise HTTPException(status_code=403, detail="Public sharing is disabled for this organization.")
    if settings.get("require_share_passwords") and not body.password:
        raise HTTPException(status_code=422, detail="Your organization requires a password for shared links.")
    if d.published_config is None:
        raise HTTPException(status_code=409, detail="Publish the dashboard before sharing it outside the workspace.")
    if body.kind == "embed" and not body.allowed_origins:
        raise HTTPException(status_code=422, detail="Embeds require at least one allowed website origin.")
    if body.password and len(body.password) < 8:
        raise HTTPException(status_code=422, detail="Share passwords must be at least 8 characters.")
    count = ctx.db.scalar(select(func.count()).select_from(Share).where(Share.dashboard_id == d.id, Share.revoked_at.is_(None))) or 0
    if count >= 50:
        raise HTTPException(status_code=409, detail="Too many active links for this dashboard.")
    token = new_token(32)
    s = Share(org_id=ctx.org_id, dashboard_id=d.id, kind=body.kind, token_hash=hash_token(token),
              token_encrypted=encrypt_secret(token), password_hash=hash_password(body.password) if body.password else None,
              expires_at=datetime.now(UTC) + timedelta(days=body.expires_in_days) if body.expires_in_days else None,
              allowed_origins=body.allowed_origins, allow_export=body.allow_export,
              allow_underlying_data=body.allow_underlying_data, created_by=ctx.user.id)
    ctx.db.add(s)
    ctx.db.flush()
    audit(ctx.db, "share.created", org_id=ctx.org_id, user=ctx.user, target_type="share", target_id=s.id,
          details={"dashboard_id": str(d.id), "kind": body.kind, "password": bool(body.password),
                   "expires_in_days": body.expires_in_days, "allow_export": body.allow_export}, request=request)
    return {"share": share_out(s)}


@router.delete("/dashboards/{dashboard_id}/shares/{share_id}")
def revoke_share(dashboard_id: uuid.UUID, share_id: uuid.UUID, request: Request, ctx: OrgCtx = Depends(editor)) -> dict[str, bool]:
    d = _dash(ctx, dashboard_id)
    s = get_owned(ctx.db, Share, share_id, ctx.org_id, dashboard_id=d.id)
    s.revoked_at = datetime.now(UTC)
    audit(ctx.db, "share.revoked", org_id=ctx.org_id, user=ctx.user, target_type="share", target_id=s.id, request=request)
    return {"ok": True}


@router.get("/dashboards/{dashboard_id}/shares/{share_id}/access")
def share_access(dashboard_id: uuid.UUID, share_id: uuid.UUID, ctx: OrgCtx = Depends(editor)) -> dict[str, Any]:
    d = _dash(ctx, dashboard_id)
    s = get_owned(ctx.db, Share, share_id, ctx.org_id, dashboard_id=d.id)
    rows = ctx.db.scalars(select(ShareAccessLog).where(ShareAccessLog.share_id == s.id).order_by(ShareAccessLog.id.desc()).limit(200)).all()
    return {"items": [{"at": r.accessed_at.isoformat(), "outcome": r.outcome, "user_agent": r.user_agent,
                       "visitor": (r.ip_hash or "")[:10]} for r in rows]}


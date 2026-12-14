"""Public (unauthenticated) access to shared dashboards via unguessable share tokens.

Only the *published* configuration is exposed. Clients cannot submit arbitrary queries: the
server takes each widget's saved query and only lets the viewer add filters on fields that the
dashboard itself exposes (filter controls and widget dimensions)."""

from __future__ import annotations

import copy
import hashlib
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.infra import client_ip, rate_limit
from app.models import Dashboard, Dataset, Organization, Share, ShareAccessLog
from app.security.crypto import hash_token, sign_payload, verify_payload
from app.security.passwords import verify_password
from app.services import analytics as svc

router = APIRouter(prefix="/api/public/shares", tags=["public"])


def _log(db: Session, s: Share, request: Request, outcome: str) -> None:
    ip = client_ip(request)
    if outcome != "granted":
        # failures are recorded in their own transaction (the request transaction is rolled back)
        from app.db import session_scope

        with session_scope() as db2:
            db2.add(ShareAccessLog(share_id=s.id, org_id=s.org_id, outcome=outcome,
                                   ip_hash=hashlib.sha256((ip + str(s.id)).encode()).hexdigest(),
                                   user_agent=(request.headers.get("user-agent") or "")[:400]))
        return
    db.add(ShareAccessLog(share_id=s.id, org_id=s.org_id, outcome=outcome,
                          ip_hash=hashlib.sha256((ip + str(s.id)).encode()).hexdigest(),
                          user_agent=(request.headers.get("user-agent") or "")[:400]))


def resolve_share(db: Session, token: str, request: Request, access: str | None, count: bool = False,
                  check_password: bool = True) -> tuple[Share, Dashboard]:
    rate_limit(f"share:{client_ip(request)}", 300)
    if len(token) > 100:
        raise HTTPException(status_code=404, detail="This link is invalid.")
    s = db.scalar(select(Share).where(Share.token_hash == hash_token(token)))
    if s is None:
        raise HTTPException(status_code=404, detail="This link is invalid.")
    now = datetime.now(UTC)
    if s.revoked_at is not None:
        _log(db, s, request, "revoked")
        raise HTTPException(status_code=410, detail="This link has been revoked.")
    if s.expires_at is not None and s.expires_at < now:
        _log(db, s, request, "expired")
        raise HTTPException(status_code=410, detail="This link has expired.")
    if check_password and s.password_hash:
        payload = verify_payload(access or "")
        if not payload or payload.get("sid") != str(s.id) or payload.get("pv") != s.password_hash[-12:]:
            raise HTTPException(status_code=401, detail="password_required")
    d = db.get(Dashboard, s.dashboard_id)
    if d is None or d.published_config is None or d.org_id != s.org_id:
        raise HTTPException(status_code=404, detail="This dashboard is no longer available.")
    if count:
        s.access_count += 1
        s.last_accessed_at = now
        _log(db, s, request, "granted")
    return s, d


def _allowed_fields(cfg: dict[str, Any]) -> set[str]:
    fields = {f["field"] for f in cfg.get("filters", [])}
    for w in cfg.get("widgets", []):
        q = w.get("query") or {}
        fields |= {d.get("field") for d in q.get("dimensions") or [] if d.get("field")}
        if q.get("breakdown"):
            fields.add(q["breakdown"].get("field"))
        fields |= {f.get("field") for f in q.get("filters") or [] if f.get("field")}
    return {f for f in fields if f}


def _check_filters(cfg: dict[str, Any], filters: list[dict[str, Any]]) -> list[dict[str, Any]]:
    allowed = _allowed_fields(cfg)
    for f in filters:
        if f.get("field") not in allowed:
            raise HTTPException(status_code=403, detail=f"Filtering on '{f.get('field')}' is not permitted for this link.")
    return filters


@router.get("/{token}")
def open_share(token: str, request: Request, x_share_access: str | None = Header(default=None),
               db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    try:
        s, d = resolve_share(db, token, request, x_share_access, count=True)
    except HTTPException as e:
        if e.detail == "password_required":
            pending = db.scalar(select(Share).where(Share.token_hash == hash_token(token)))
            return {"requires_password": True, "kind": pending.kind if pending else "public"}
        raise
    ds = db.get(Dataset, d.dataset_id)
    org = db.get(Organization, d.org_id)
    snap = svc.load_snapshot(db, ds)
    fields = _allowed_fields(d.published_config or {})
    schema = [{"name": c["name"], "type": c["type"], "role": c.get("role")} for c in snap.version.schema or [] if c["name"] in fields]
    return {
        "requires_password": False, "kind": s.kind,
        "dashboard": {"id": str(d.id), "name": d.name, "description": d.description, "config": d.published_config,
                      "published_at": d.published_at.isoformat() if d.published_at else None,
                      "dataset_name": ds.name if ds else "", "organization": org.name if org else "",
                      "data_as_of": snap.version.completed_at.isoformat() if snap.version.completed_at else None},
        "schema": schema,
        "calculated_fields": [{"name": c["name"], "kind": c["kind"], "format": c.get("format")} for c in snap.calc_defs],
        "permissions": {"export": s.allow_export, "underlying_data": s.allow_underlying_data},
    }


class UnlockIn(BaseModel):
    password: str = Field(max_length=200)


@router.post("/{token}/unlock")
def unlock(token: str, body: UnlockIn, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    rate_limit(f"share-unlock:{client_ip(request)}", 10, 300)
    s, _ = resolve_share(db, token, request, None, check_password=False)
    if not s.password_hash or not verify_password(s.password_hash, body.password):
        _log(db, s, request, "bad_password")
        raise HTTPException(status_code=401, detail="Incorrect password.")
    return {"access": sign_payload({"sid": str(s.id), "pv": s.password_hash[-12:]}, 12 * 3600)}


class PublicQueryIn(BaseModel):
    filters: list[dict[str, Any]] = Field(default_factory=list, max_length=50)
    granularity: str | None = None


@router.post("/{token}/widgets/{widget_id}/query")
def widget_query(token: str, widget_id: str, body: PublicQueryIn, request: Request,
                 x_share_access: str | None = Header(default=None), db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    s, d = resolve_share(db, token, request, x_share_access)
    cfg = d.published_config or {}
    w = next((w for w in cfg.get("widgets", []) if w.get("id") == widget_id), None)
    if w is None:
        raise HTTPException(status_code=404, detail="Widget not found")
    if w["type"] in ("insights", "text", "records"):
        raise HTTPException(status_code=422, detail="This widget has no query.")
    spec = copy.deepcopy(w.get("query") or {})
    spec["filters"] = svc.merge_filters(spec.get("filters"), _check_filters(cfg, body.filters))
    if body.granularity and spec.get("dimensions") and spec["dimensions"][0].get("granularity"):
        spec["dimensions"][0]["granularity"] = body.granularity
    ds = db.get(Dataset, d.dataset_id)
    return svc.run_widget_query(svc.load_snapshot(db, ds), w["type"], spec)


@router.post("/{token}/insights")
def insights(token: str, body: PublicQueryIn, request: Request, x_share_access: str | None = Header(default=None),
             db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    s, d = resolve_share(db, token, request, x_share_access)
    ds = db.get(Dataset, d.dataset_id)
    return svc.run_insights(svc.load_snapshot(db, ds), _check_filters(d.published_config or {}, body.filters))


@router.get("/{token}/fields/{field}/values")
def values(token: str, field: str, request: Request, search: str | None = None,
           x_share_access: str | None = Header(default=None), db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    s, d = resolve_share(db, token, request, x_share_access)
    if field not in {f["field"] for f in (d.published_config or {}).get("filters", [])}:
        raise HTTPException(status_code=403, detail="Not permitted.")
    ds = db.get(Dataset, d.dataset_id)
    return svc.run_values(svc.load_snapshot(db, ds), field, search, None, 200)


@router.get("/{token}/fields/{field}/range")
def frange(token: str, field: str, request: Request, x_share_access: str | None = Header(default=None),
           db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    s, d = resolve_share(db, token, request, x_share_access)
    if field not in {f["field"] for f in (d.published_config or {}).get("filters", [])}:
        raise HTTPException(status_code=403, detail="Not permitted.")
    ds = db.get(Dataset, d.dataset_id)
    return svc.run_range(svc.load_snapshot(db, ds), field)


class PublicRecordsIn(BaseModel):
    filters: list[dict[str, Any]] = Field(default_factory=list, max_length=50)
    limit: int = 100
    offset: int = 0


@router.post("/{token}/records")
def records(token: str, body: PublicRecordsIn, request: Request, x_share_access: str | None = Header(default=None),
            db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    s, d = resolve_share(db, token, request, x_share_access)
    if not s.allow_underlying_data:
        raise HTTPException(status_code=403, detail="Underlying data is not available for this link.")
    ds = db.get(Dataset, d.dataset_id)
    return svc.run_records(svc.load_snapshot(db, ds), _check_filters(d.published_config or {}, body.filters), None,
                           min(body.limit, 500), body.offset)


class PublicExportIn(BaseModel):
    format: str
    widget_id: str | None = Field(default=None, max_length=64)
    filters: list[dict[str, Any]] = Field(default_factory=list, max_length=50)


@router.post("/{token}/exports", status_code=202)
def create_export(token: str, body: PublicExportIn, request: Request, x_share_access: str | None = Header(default=None),
                  db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    """Exports for link viewers. Only when the owner enabled exports on the link; always renders the
    published dashboard; filters are limited to the fields the dashboard exposes."""
    from app.api.automation import export_out
    from app.services import exports as export_svc

    s, d = resolve_share(db, token, request, x_share_access)
    if not s.allow_export:
        raise HTTPException(status_code=403, detail="Exports are not enabled for this link.")
    rate_limit(f"share-export:{client_ip(request)}", 10, 600)
    if body.format not in ("pdf", "pptx", "png", "csv"):
        raise HTTPException(status_code=422, detail="Unsupported export format.")
    cfg = d.published_config or {}
    if body.format in ("png", "csv") and not body.widget_id:
        raise HTTPException(status_code=422, detail="Choose a chart to export.")
    if body.widget_id and not any(w.get("id") == body.widget_id for w in cfg.get("widgets", [])):
        raise HTTPException(status_code=404, detail="Widget not found")
    filters = _check_filters(cfg, body.filters)
    e = export_svc.create_export(db, org_id=d.org_id, fmt=body.format, dashboard_id=d.id, widget_id=body.widget_id,
                                 filters=filters, config_source="published", share_id=s.id)
    db.refresh(e)
    return {"export": export_out(e)}


@router.get("/{token}/exports/{export_id}")
def get_export(token: str, export_id: str, request: Request, x_share_access: str | None = Header(default=None),
               db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    import uuid

    from app.api.automation import export_out
    from app.models import Export

    s, _ = resolve_share(db, token, request, x_share_access)
    try:
        eid = uuid.UUID(export_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Not found") from None
    e = db.get(Export, eid)
    if e is None or e.share_id != s.id:
        raise HTTPException(status_code=404, detail="Not found")
    return {"export": export_out(e)}

"""Alerts, scheduled reports, exports and notification history."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import get_db
from app.deps import OrgCtx, editor, get_owned, viewer
from app.infra import audit, rate_limit
from app.models import (
    Alert,
    AlertEvent,
    Dashboard,
    Dataset,
    Export,
    NotificationDelivery,
    ReportRun,
    ReportSchedule,
    Role,
)
from app.security.crypto import verify_payload
from app.services import alerts as alert_svc
from app.services import analytics as svc
from app.services import exports as export_svc
from app.services import reports as report_svc
from app.services.notify import encrypt_webhook
from app.storage import read_decrypted_bytes

router = APIRouter(prefix="/api/orgs/{org_id}", tags=["automation"])
public_router = APIRouter(prefix="/api", tags=["exports"])


def _webhook(url: str | None) -> str | None:
    if not url:
        return None
    if not url.startswith("https://"):
        raise HTTPException(status_code=422, detail="Slack webhook URL must use https.")
    return encrypt_webhook(url)


# ---------------------------------------------------------------- alerts


class ChannelsIn(BaseModel):
    emails: list[EmailStr] = Field(default_factory=list, max_length=50)
    slack_webhook_url: str | None = Field(default=None, max_length=500)
    notify_admins: bool = False


class AlertIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    dataset_id: uuid.UUID
    dashboard_id: uuid.UUID | None = None
    metric: dict[str, Any]
    condition: dict[str, Any]
    channels: ChannelsIn = Field(default_factory=ChannelsIn)
    enabled: bool = True


def alert_out(a: Alert) -> dict[str, Any]:
    ch = a.channels or {}
    return {"id": str(a.id), "name": a.name, "dataset_id": str(a.dataset_id),
            "dashboard_id": str(a.dashboard_id) if a.dashboard_id else None, "metric": a.metric, "condition": a.condition,
            "channels": {"emails": ch.get("emails", []), "slack": bool(ch.get("slack_webhook_enc")),
                         "notify_admins": ch.get("notify_admins", False)},
            "enabled": a.enabled, "state": a.state, "last_value": a.last_value,
            "last_evaluated_at": a.last_evaluated_at.isoformat() if a.last_evaluated_at else None,
            "created_at": a.created_at.isoformat()}


def _validate_alert(ctx: OrgCtx, body: AlertIn) -> None:
    ds = get_owned(ctx.db, Dataset, body.dataset_id, ctx.org_id)
    if body.dashboard_id:
        get_owned(ctx.db, Dashboard, body.dashboard_id, ctx.org_id)
    snap = svc.load_snapshot(ctx.db, ds)
    try:
        alert_svc.validate_alert(body.metric, body.condition, snap.version.schema or [], snap.calc_defs)
    except (ValueError, TypeError) as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@router.get("/alerts")
def list_alerts(dataset_id: uuid.UUID | None = None, ctx: OrgCtx = Depends(viewer)) -> dict[str, Any]:
    q = select(Alert).where(Alert.org_id == ctx.org_id)
    if dataset_id:
        q = q.where(Alert.dataset_id == dataset_id)
    return {"alerts": [alert_out(a) for a in ctx.db.scalars(q.order_by(Alert.created_at.desc())).all()]}


@router.post("/alerts", status_code=201)
def create_alert(body: AlertIn, request: Request, ctx: OrgCtx = Depends(editor)) -> dict[str, Any]:
    _validate_alert(ctx, body)
    a = Alert(org_id=ctx.org_id, dataset_id=body.dataset_id, dashboard_id=body.dashboard_id, name=body.name.strip(),
              metric=body.metric, condition=body.condition, enabled=body.enabled, created_by=ctx.user.id,
              channels={"emails": [str(e).lower() for e in body.channels.emails],
                        "slack_webhook_enc": _webhook(body.channels.slack_webhook_url),
                        "notify_admins": body.channels.notify_admins})
    ctx.db.add(a)
    ctx.db.flush()
    res = alert_svc.run_alert(ctx.db, a, notify=False)  # establish the baseline state without notifying
    audit(ctx.db, "alert.created", org_id=ctx.org_id, user=ctx.user, target_type="alert", target_id=a.id, request=request)
    return {"alert": alert_out(a), "evaluation": res}


@router.patch("/alerts/{alert_id}")
def update_alert(alert_id: uuid.UUID, body: AlertIn, ctx: OrgCtx = Depends(editor)) -> dict[str, Any]:
    a = get_owned(ctx.db, Alert, alert_id, ctx.org_id)
    _validate_alert(ctx, body)
    old_hook = (a.channels or {}).get("slack_webhook_enc")
    a.name, a.metric, a.condition, a.enabled, a.dashboard_id = body.name.strip(), body.metric, body.condition, body.enabled, body.dashboard_id
    a.channels = {"emails": [str(e).lower() for e in body.channels.emails],
                  "slack_webhook_enc": _webhook(body.channels.slack_webhook_url) or (old_hook if body.channels.slack_webhook_url is None else None),
                  "notify_admins": body.channels.notify_admins}
    a.state = "unknown"
    res = alert_svc.run_alert(ctx.db, a, notify=False)
    return {"alert": alert_out(a), "evaluation": res}


@router.delete("/alerts/{alert_id}")
def delete_alert(alert_id: uuid.UUID, request: Request, ctx: OrgCtx = Depends(editor)) -> dict[str, bool]:
    a = get_owned(ctx.db, Alert, alert_id, ctx.org_id)
    ctx.db.delete(a)
    audit(ctx.db, "alert.deleted", org_id=ctx.org_id, user=ctx.user, target_type="alert", target_id=a.id, request=request)
    return {"ok": True}


class TestIn(BaseModel):
    send: bool = False


@router.post("/alerts/{alert_id}/test")
def test_alert(alert_id: uuid.UUID, body: TestIn, ctx: OrgCtx = Depends(editor)) -> dict[str, Any]:
    rate_limit(f"alert-test:{ctx.user.id}", 20)
    a = get_owned(ctx.db, Alert, alert_id, ctx.org_id)
    if body.send:
        ds = ctx.db.get(Dataset, a.dataset_id)
        res = alert_svc.evaluate(a, svc.load_snapshot(ctx.db, ds))
        res["message"] = "[Test] " + res["message"]
        n = alert_svc.deliver(ctx.db, a, ds, res)
        return {"evaluation": res, "notifications_queued": n}
    return {"evaluation": alert_svc.run_alert(ctx.db, a, notify=True)}


@router.get("/alerts/{alert_id}/events")
def alert_events(alert_id: uuid.UUID, ctx: OrgCtx = Depends(viewer)) -> dict[str, Any]:
    a = get_owned(ctx.db, Alert, alert_id, ctx.org_id)
    rows = ctx.db.scalars(select(AlertEvent).where(AlertEvent.alert_id == a.id).order_by(AlertEvent.created_at.desc()).limit(100)).all()
    deliveries = ctx.db.scalars(select(NotificationDelivery).where(NotificationDelivery.ref_id == a.id)
                                .order_by(NotificationDelivery.created_at.desc()).limit(100)).all()
    return {"events": [{"id": str(e.id), "state": e.state, "value": e.value, "comparison_value": e.comparison_value,
                        "message": e.message, "created_at": e.created_at.isoformat()} for e in rows],
            "deliveries": [delivery_out(d) for d in deliveries]}


def delivery_out(d: NotificationDelivery) -> dict[str, Any]:
    return {"id": str(d.id), "kind": d.kind, "channel": d.channel, "target": d.target, "subject": d.subject,
            "status": d.status, "attempts": d.attempts, "error": d.error, "created_at": d.created_at.isoformat(),
            "sent_at": d.sent_at.isoformat() if d.sent_at else None}


@router.get("/notifications")
def notifications(kind: str | None = None, ctx: OrgCtx = Depends(editor)) -> dict[str, Any]:
    q = select(NotificationDelivery).where(NotificationDelivery.org_id == ctx.org_id)
    if kind:
        q = q.where(NotificationDelivery.kind == kind)
    rows = ctx.db.scalars(q.order_by(NotificationDelivery.created_at.desc()).limit(200)).all()
    return {"deliveries": [delivery_out(d) for d in rows]}


# ---------------------------------------------------------------- scheduled reports


class ScheduleIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    dashboard_id: uuid.UUID
    cron: str = Field(max_length=100)
    timezone: str = Field(default="UTC", max_length=64)
    format: str = "pdf"
    filters: list[dict[str, Any]] = Field(default_factory=list)
    channels: ChannelsIn = Field(default_factory=ChannelsIn)
    enabled: bool = True


def schedule_out(s: ReportSchedule) -> dict[str, Any]:
    ch = s.channels or {}
    return {"id": str(s.id), "name": s.name, "dashboard_id": str(s.dashboard_id), "cron": s.cron, "timezone": s.timezone,
            "format": s.format, "filters": s.filters, "enabled": s.enabled,
            "channels": {"emails": ch.get("emails", []), "slack": bool(ch.get("slack_webhook_enc"))},
            "next_run_at": s.next_run_at.isoformat() if s.next_run_at else None,
            "last_run_at": s.last_run_at.isoformat() if s.last_run_at else None, "created_at": s.created_at.isoformat()}


def _check_schedule(ctx: OrgCtx, body: ScheduleIn) -> None:
    d = get_owned(ctx.db, Dashboard, body.dashboard_id, ctx.org_id)
    if d.published_config is None:
        raise HTTPException(status_code=409, detail="Publish the dashboard before scheduling reports.")
    if body.format not in ("pdf", "pptx"):
        raise HTTPException(status_code=422, detail="Format must be pdf or pptx.")
    if not body.channels.emails and not body.channels.slack_webhook_url:
        raise HTTPException(status_code=422, detail="Add at least one email recipient or a Slack webhook.")
    try:
        report_svc.validate_cron(body.cron, body.timezone)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e


@router.get("/schedules")
def list_schedules(ctx: OrgCtx = Depends(viewer)) -> dict[str, Any]:
    rows = ctx.db.scalars(select(ReportSchedule).where(ReportSchedule.org_id == ctx.org_id).order_by(ReportSchedule.created_at.desc())).all()
    return {"schedules": [schedule_out(s) for s in rows]}


@router.post("/schedules", status_code=201)
def create_schedule(body: ScheduleIn, request: Request, ctx: OrgCtx = Depends(editor)) -> dict[str, Any]:
    _check_schedule(ctx, body)
    s = ReportSchedule(org_id=ctx.org_id, dashboard_id=body.dashboard_id, name=body.name.strip(), cron=body.cron.strip(),
                       timezone=body.timezone, format=body.format, filters=body.filters, enabled=body.enabled,
                       channels={"emails": [str(e).lower() for e in body.channels.emails],
                                 "slack_webhook_enc": _webhook(body.channels.slack_webhook_url)},
                       next_run_at=report_svc.next_run(body.cron.strip(), body.timezone), created_by=ctx.user.id)
    ctx.db.add(s)
    ctx.db.flush()
    audit(ctx.db, "schedule.created", org_id=ctx.org_id, user=ctx.user, target_type="schedule", target_id=s.id, request=request)
    return {"schedule": schedule_out(s)}


@router.patch("/schedules/{schedule_id}")
def update_schedule(schedule_id: uuid.UUID, body: ScheduleIn, ctx: OrgCtx = Depends(editor)) -> dict[str, Any]:
    s = get_owned(ctx.db, ReportSchedule, schedule_id, ctx.org_id)
    _check_schedule(ctx, body)
    old_hook = (s.channels or {}).get("slack_webhook_enc")
    s.name, s.dashboard_id, s.cron, s.timezone, s.format = body.name.strip(), body.dashboard_id, body.cron.strip(), body.timezone, body.format
    s.filters, s.enabled = body.filters, body.enabled
    s.channels = {"emails": [str(e).lower() for e in body.channels.emails],
                  "slack_webhook_enc": _webhook(body.channels.slack_webhook_url) or old_hook}
    s.next_run_at = report_svc.next_run(s.cron, s.timezone)
    return {"schedule": schedule_out(s)}


@router.delete("/schedules/{schedule_id}")
def delete_schedule(schedule_id: uuid.UUID, ctx: OrgCtx = Depends(editor)) -> dict[str, bool]:
    s = get_owned(ctx.db, ReportSchedule, schedule_id, ctx.org_id)
    ctx.db.delete(s)
    return {"ok": True}


@router.post("/schedules/{schedule_id}/run")
def run_schedule_now(schedule_id: uuid.UUID, ctx: OrgCtx = Depends(editor)) -> dict[str, Any]:
    rate_limit(f"run-schedule:{ctx.user.id}", 10, 600)
    s = get_owned(ctx.db, ReportSchedule, schedule_id, ctx.org_id)
    from datetime import UTC, datetime

    from app.infra import enqueue

    run = ReportRun(org_id=ctx.org_id, schedule_id=s.id, scheduled_for=datetime.now(UTC))
    ctx.db.add(run)
    ctx.db.flush()
    ctx.db.commit()
    enqueue("app.services.reports.run_report_job", str(run.id), queue="reports", job_id=f"report-{run.id}", retries=3)
    ctx.db.refresh(run)
    return {"run": run_out(run)}


def run_out(r: ReportRun) -> dict[str, Any]:
    return {"id": str(r.id), "status": r.status, "attempts": r.attempts, "error": r.error,
            "scheduled_for": r.scheduled_for.isoformat(),
            "started_at": r.started_at.isoformat() if r.started_at else None,
            "finished_at": r.finished_at.isoformat() if r.finished_at else None}


@router.get("/schedules/{schedule_id}/runs")
def schedule_runs(schedule_id: uuid.UUID, ctx: OrgCtx = Depends(viewer)) -> dict[str, Any]:
    s = get_owned(ctx.db, ReportSchedule, schedule_id, ctx.org_id)
    rows = ctx.db.scalars(select(ReportRun).where(ReportRun.schedule_id == s.id).order_by(ReportRun.scheduled_for.desc()).limit(100)).all()
    return {"runs": [run_out(r) for r in rows]}


# ---------------------------------------------------------------- exports


class ExportIn(BaseModel):
    format: str
    dashboard_id: uuid.UUID | None = None
    dataset_id: uuid.UUID | None = None
    widget_id: str | None = Field(default=None, max_length=64)
    filters: list[dict[str, Any]] = Field(default_factory=list, max_length=50)
    use_draft: bool = False


def export_out(e: Export) -> dict[str, Any]:
    out = {"id": str(e.id), "format": e.format, "status": e.status, "filename": e.filename, "error": e.error,
           "created_at": e.created_at.isoformat()}
    if e.status == "ready":
        out["download_url"] = f"/api/exports/download?token={export_svc.download_token(e)}"
    return out


@router.post("/exports", status_code=202)
def create_export(body: ExportIn, request: Request, ctx: OrgCtx = Depends(viewer)) -> dict[str, Any]:
    rate_limit(f"export:{ctx.user.id}", 30, 600)
    if body.dashboard_id:
        d = get_owned(ctx.db, Dashboard, body.dashboard_id, ctx.org_id)
        if body.use_draft and not ctx.can(Role.editor):
            raise HTTPException(status_code=403, detail="Only editors can export drafts.")
        if not body.use_draft and d.published_config is None and not ctx.can(Role.editor):
            raise HTTPException(status_code=404, detail="Not found")
        if body.format in ("png", "csv") and not body.widget_id:
            raise HTTPException(status_code=422, detail="Choose a widget for PNG/CSV export.")
        source = "draft" if (body.use_draft or d.published_config is None) else "published"
    elif body.dataset_id:
        get_owned(ctx.db, Dataset, body.dataset_id, ctx.org_id)
        if body.format != "csv":
            raise HTTPException(status_code=422, detail="Datasets export to CSV.")
        source = "published"
    else:
        raise HTTPException(status_code=422, detail="Specify a dashboard or dataset.")
    try:
        e = export_svc.create_export(ctx.db, org_id=ctx.org_id, fmt=body.format, dashboard_id=body.dashboard_id,
                                     dataset_id=body.dataset_id if not body.dashboard_id else None,
                                     widget_id=body.widget_id, filters=body.filters, config_source=source,
                                     requested_by=ctx.user.id)
    except ValueError as ex:
        raise HTTPException(status_code=422, detail=str(ex)) from ex
    audit(ctx.db, "export.requested", org_id=ctx.org_id, user=ctx.user, target_type="export", target_id=e.id,
          details={"format": body.format, "dashboard_id": str(body.dashboard_id) if body.dashboard_id else None,
                   "dataset_id": str(body.dataset_id) if body.dataset_id else None, "filters": len(body.filters)},
          request=request)
    ctx.db.commit()
    ctx.db.refresh(e)
    return {"export": export_out(e)}


@router.get("/exports/{export_id}")
def get_export(export_id: uuid.UUID, ctx: OrgCtx = Depends(viewer)) -> dict[str, Any]:
    e = get_owned(ctx.db, Export, export_id, ctx.org_id)
    if e.requested_by != ctx.user.id and not ctx.can(Role.admin):
        raise HTTPException(status_code=404, detail="Not found")
    return {"export": export_out(e)}


@public_router.get("/exports/download")
def download(token: str, db: Session = Depends(get_db, scope="function")) -> Response:
    """Download via short-lived HMAC-signed URL (no cookie needed, works for email/Slack links)."""
    p = verify_payload(token)
    if not p:
        raise HTTPException(status_code=403, detail="This download link is invalid or has expired.")
    e = db.get(Export, uuid.UUID(p["eid"]))
    if e is None or str(e.org_id) != p.get("org") or e.status != "ready" or not e.storage_key:
        raise HTTPException(status_code=404, detail="Not found")
    data = read_decrypted_bytes(e.storage_key, str(e.org_id))
    return Response(content=data, media_type=export_svc.CONTENT_TYPES[e.format],
                    headers={"Content-Disposition": f'attachment; filename="{e.filename}"', "Cache-Control": "no-store"})

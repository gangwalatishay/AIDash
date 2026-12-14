"""Scheduled report delivery: cron schedules evaluated in the schedule's timezone; due runs are
claimed with SELECT ... FOR UPDATE SKIP LOCKED (safe with several scheduler replicas)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from croniter import croniter
from sqlalchemy import select

from app.config import get_settings
from app.db import session_scope
from app.infra import enqueue
from app.models import Dashboard, Export, ReportRun, ReportSchedule
from app.observability import JOBS, log
from app.services import exports
from app.services.notify import decrypt_webhook, email_layout, queue_email, queue_slack


def validate_cron(expr: str, tz: str) -> None:
    try:
        ZoneInfo(tz)
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"Unknown timezone '{tz}'") from e
    if not croniter.is_valid(expr):
        raise ValueError("Invalid schedule expression")
    it = croniter(expr, datetime.now(UTC))
    a = it.get_next(datetime)
    b = it.get_next(datetime)
    if (b - a) < timedelta(minutes=59):
        raise ValueError("Reports can be scheduled at most once per hour.")


def next_run(expr: str, tz: str, after: datetime | None = None) -> datetime:
    zone = ZoneInfo(tz)
    base = (after or datetime.now(UTC)).astimezone(zone)
    nxt = croniter(expr, base).get_next(datetime)
    return nxt.astimezone(UTC)


def tick_job() -> int:
    """Claim due schedules and enqueue a run for each."""
    now = datetime.now(UTC)
    claimed = []
    with session_scope() as db:
        rows = db.scalars(select(ReportSchedule).where(ReportSchedule.enabled.is_(True), ReportSchedule.next_run_at <= now)
                          .with_for_update(skip_locked=True).limit(100)).all()
        for sch in rows:
            run = ReportRun(org_id=sch.org_id, schedule_id=sch.id, scheduled_for=sch.next_run_at or now)
            db.add(run)
            db.flush()
            sch.last_run_at = now
            sch.next_run_at = next_run(sch.cron, sch.timezone, now)
            claimed.append(str(run.id))
    for rid in claimed:
        enqueue("app.services.reports.run_report_job", rid, queue="reports", job_id=f"report-{rid}", retries=3)
    return len(claimed)


def run_report_job(run_id: str) -> str:
    with session_scope() as db:
        run = db.get(ReportRun, uuid.UUID(run_id))
        if run is None or run.status == "success":
            return "skipped"
        sch = db.get(ReportSchedule, run.schedule_id)
        dash = db.get(Dashboard, sch.dashboard_id) if sch else None
        if sch is None or dash is None:
            run.status, run.error = "failed", "Schedule or dashboard no longer exists"
            return "failed"
        run.status, run.attempts, run.started_at = "running", run.attempts + 1, datetime.now(UTC)
        db.commit()
        try:
            e = Export(org_id=sch.org_id, dashboard_id=dash.id, format=sch.format,
                       params={"filters": sch.filters or [], "config_source": "published"}, requested_by=sch.created_by)
            db.add(e)
            db.flush()
            data, filename = exports.produce(db, e)
            import os
            import tempfile

            from app.storage import put_encrypted

            fd, tmp = tempfile.mkstemp()
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            key = f"orgs/{sch.org_id}/exports/{e.id}/{filename}"
            try:
                put_encrypted(key, tmp, str(sch.org_id))
            finally:
                os.unlink(tmp)
            e.storage_key, e.filename, e.status, e.finished_at = key, filename, "ready", datetime.now(UTC)
            run.artifact_key = key
            s = get_settings()
            link = f"{s.api_base_url}/api/exports/download?token={exports.download_token(e, 7 * 24 * 3600)}"
            dash_url = f"{s.app_base_url}/app/{sch.org_id}/dashboards/{dash.id}"
            ch = sch.channels or {}
            for to in (ch.get("emails") or [])[:50]:
                queue_email(db, to=to, subject=f"{sch.name}: {dash.name}", kind="report", org_id=sch.org_id, ref_id=run.id,
                            text=f"Your scheduled report '{sch.name}' is attached.\nOpen the live dashboard: {dash_url}",
                            html=email_layout(sch.name, f"<p>Your scheduled report for <b>{dash.name}</b> is attached.</p>", dash_url, "Open dashboard"),
                            attachment={"key": key, "filename": filename, "content_type": exports.CONTENT_TYPES[sch.format].split(";")[0]})
            hook = decrypt_webhook(ch.get("slack_webhook_enc"))
            if hook:
                queue_slack(db, webhook_url=hook, kind="report", org_id=sch.org_id, ref_id=run.id,
                            text=f":bar_chart: *{sch.name}* — {dash.name}\n<{link}|Download {sch.format.upper()}> (link valid 7 days) · <{dash_url}|Open dashboard>")
            run.status, run.finished_at, run.error = "success", datetime.now(UTC), None
            JOBS.labels("report", "ok").inc()
            return "success"
        except Exception as ex:
            log.exception("report_failed", run_id=run_id)
            run.status, run.error, run.finished_at = "failed", str(getattr(ex, "detail", ex))[:500], datetime.now(UTC)
            db.commit()
            JOBS.labels("report", "failed").inc()
            raise

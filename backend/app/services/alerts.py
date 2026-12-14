"""KPI alert evaluation and delivery. Alerts are evaluated whenever a new snapshot becomes active
and periodically by the scheduler; notifications fire on transitions into the triggered state."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import session_scope
from app.engine.analytics import query as q
from app.engine.autodash.insights import fmt_num
from app.models import Alert, AlertEvent, Dataset, DatasetVersion, Membership, Role
from app.observability import JOBS, log
from app.services import analytics as svc
from app.services.notify import decrypt_webhook, email_layout, queue_email, queue_slack

OPS = {"lt": lambda a, b: a < b, "lte": lambda a, b: a <= b, "gt": lambda a, b: a > b, "gte": lambda a, b: a >= b}
OP_TEXT = {"lt": "below", "lte": "at or below", "gt": "above", "gte": "at or above"}


def validate_alert(metric: dict[str, Any], condition: dict[str, Any], schema: list[dict[str, Any]], calc_defs: list) -> None:
    names = {c["name"] for c in schema} | {c["name"] for c in calc_defs}
    if metric.get("field") and metric["field"] not in names:
        raise ValueError(f"Unknown field '{metric['field']}'.")
    if metric.get("calc") and metric["calc"] not in {c["name"] for c in calc_defs}:
        raise ValueError(f"Unknown calculated field '{metric['calc']}'.")
    if (metric.get("agg") or "sum") not in q.AGGS:
        raise ValueError("Invalid aggregation.")
    t = condition.get("type")
    if t in ("threshold", "target"):
        if condition.get("op") not in OPS:
            raise ValueError("Invalid comparison operator.")
        try:
            float(condition["threshold"])
        except (KeyError, TypeError, ValueError):
            raise ValueError("Threshold must be a number.") from None
    elif t == "change":
        if condition.get("direction") not in ("drop", "rise"):
            raise ValueError("Direction must be 'drop' or 'rise'.")
        if not (0 < float(condition.get("pct", 0)) <= 1000):
            raise ValueError("Percentage must be between 0 and 1000.")
        if not metric.get("time_field") or not metric.get("period"):
            raise ValueError("Change alerts need a date field and a period (day, week or month).")
    else:
        raise ValueError("Unknown alert type.")
    if metric.get("time_field") and metric["time_field"] not in names:
        raise ValueError(f"Unknown date field '{metric['time_field']}'.")


def compute(snap: svc.Snapshot, metric: dict[str, Any]) -> dict[str, Any]:
    m = {k: v for k, v in metric.items() if k in ("field", "agg", "calc")}
    spec: dict[str, Any] = {"measures": [m], "filters": metric.get("filters") or []}
    if metric.get("time_field") and metric.get("period"):
        spec["comparison"] = {"time_field": metric["time_field"], "granularity": metric["period"]}
    return q.run_kpi(snap.ctx(), spec)


def evaluate(alert: Alert, snap: svc.Snapshot) -> dict[str, Any]:
    r = compute(snap, alert.metric)
    c = alert.condition
    period = alert.metric.get("period")
    value = r.get("current") if period else r.get("value")
    out: dict[str, Any] = {"value": value, "previous": r.get("previous"), "period": r.get("current_period")}
    if value is None:
        return {**out, "triggered": False, "message": "No data for the evaluated period."}
    if c["type"] in ("threshold", "target"):
        thr = float(c["threshold"])
        trig = OPS[c["op"]](float(value), thr)
        label = "target" if c["type"] == "target" else "threshold"
        msg = (f"{alert.name}: value {fmt_num(float(value))} is {OP_TEXT[c['op']]} the {label} of {fmt_num(thr)}"
               + (f" for {str(r.get('current_period'))[:10]}" if period else "") + ".")
        return {**out, "triggered": trig, "message": msg, "comparison_value": thr}
    prev = r.get("previous")
    if prev in (None, 0):
        return {**out, "triggered": False, "message": "No previous period to compare with."}
    change = (float(value) - float(prev)) / abs(float(prev))
    pct = float(c["pct"]) / 100
    trig = change <= -pct if c["direction"] == "drop" else change >= pct
    msg = (f"{alert.name}: {period}-over-{period} change is {change * 100:+.1f}% "
           f"({fmt_num(float(prev))} → {fmt_num(float(value))}); alert fires on a {c['direction']} of {c['pct']}%.")
    return {**out, "triggered": trig, "message": msg, "comparison_value": prev, "change": change}


def run_alert(db: Session, alert: Alert, notify: bool = True, force_notify: bool = False) -> dict[str, Any]:
    ds = db.get(Dataset, alert.dataset_id)
    try:
        snap = svc.load_snapshot(db, ds)
        res = evaluate(alert, snap)
        new_state = "triggered" if res["triggered"] else "ok"
    except Exception as e:  # noqa: BLE001
        log.warning("alert_eval_failed", alert_id=str(alert.id), error=str(e))
        res = {"triggered": False, "message": f"Evaluation failed: {getattr(e, 'detail', str(e))}", "value": None}
        new_state = "error"
        snap = None
    prev_state = alert.state
    alert.state = new_state
    alert.last_value = float(res["value"]) if isinstance(res.get("value"), (int, float)) else None
    alert.last_evaluated_at = datetime.now(UTC)
    if new_state != prev_state or force_notify:
        db.add(AlertEvent(org_id=alert.org_id, alert_id=alert.id, state=new_state, value=alert.last_value,
                          comparison_value=res.get("comparison_value") if isinstance(res.get("comparison_value"), (int, float)) else None,
                          message=res["message"], version_id=snap.version.id if snap else None))
    if notify and ((new_state == "triggered" and prev_state != "triggered") or force_notify):
        deliver(db, alert, ds, res)
    res["state"] = new_state
    return res


def deliver(db: Session, alert: Alert, ds: Dataset | None, res: dict[str, Any]) -> int:
    s = get_settings()
    url = f"{s.app_base_url}/app/{alert.org_id}/alerts"
    if alert.dashboard_id:
        url = f"{s.app_base_url}/app/{alert.org_id}/dashboards/{alert.dashboard_id}"
    subject = f"[AIDash alert] {alert.name}"
    text = f"{res['message']}\n\nDataset: {ds.name if ds else ''}\nOpen: {url}"
    html = email_layout(alert.name, f"<p>{res['message']}</p><p style='color:#64748b'>Dataset: {ds.name if ds else ''}</p>", url, "Open in AIDash")
    ch = alert.channels or {}
    emails = set(ch.get("emails") or [])
    if ch.get("notify_admins"):
        rows = db.execute(select(Membership).where(Membership.org_id == alert.org_id, Membership.role == Role.admin)).scalars().all()
        emails |= {m.user.email for m in rows}
    n = 0
    for e in sorted(emails)[:50]:
        queue_email(db, to=e, subject=subject, text=text, html=html, kind="alert", org_id=alert.org_id, ref_id=alert.id)
        n += 1
    hook = decrypt_webhook(ch.get("slack_webhook_enc")) or (s.slack_default_webhook_url if ch.get("slack_default") else None)
    if hook:
        queue_slack(db, webhook_url=hook, kind="alert", org_id=alert.org_id, ref_id=alert.id,
                    text=f":rotating_light: *{alert.name}*\n{res['message']}\n<{url}|Open in AIDash>")
        n += 1
    return n


def evaluate_dataset_job(version_id: str) -> int:
    with session_scope() as db:
        v = db.get(DatasetVersion, uuid.UUID(version_id))
        if v is None:
            return 0
        alerts = db.scalars(select(Alert).where(Alert.dataset_id == v.dataset_id, Alert.enabled.is_(True))).all()
        for a in alerts:
            run_alert(db, a)
        JOBS.labels("alerts", "ok").inc()
        return len(alerts)


def evaluate_all_job() -> int:
    with session_scope() as db:
        alerts = db.scalars(select(Alert).where(Alert.enabled.is_(True))).all()
        for a in alerts:
            try:
                run_alert(db, a)
                db.commit()
            except Exception:  # noqa: BLE001
                db.rollback()
                log.exception("alert_eval_error", alert_id=str(a.id))
        return len(alerts)

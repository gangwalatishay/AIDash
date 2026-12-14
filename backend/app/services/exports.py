"""Export jobs: dashboard -> PDF/PPTX, widget -> PNG/CSV, dataset -> CSV. Exports apply the
filters the requester had active and are generated from the configuration they may see."""

from __future__ import annotations

import os
import re
import tempfile
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.orm import Session

from app.db import session_scope
from app.engine.analytics.duck import QueryError
from app.engine.exports import render
from app.infra import enqueue
from app.models import Dashboard, Dataset, Export
from app.observability import JOBS, log
from app.security.crypto import sign_payload
from app.services import analytics as svc
from app.storage import put_encrypted

CONTENT_TYPES = {
    "pdf": "application/pdf",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "csv": "text/csv; charset=utf-8",
    "png": "image/png",
}


def slug(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "-", s).strip("-")[:60] or "export"


def filters_for_widget(widget: dict[str, Any], filters: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for f in filters or []:
        scope = f.get("scope", "all")
        if scope == "all" or (isinstance(scope, list) and widget.get("id") in scope):
            out.append({k: v for k, v in f.items() if k != "scope"})
    return svc.merge_filters((widget.get("query") or {}).get("filters"), out)


def describe_filters(filters: list[dict[str, Any]]) -> str:
    parts = []
    for f in filters or []:
        v = f.get("values") if f.get("values") is not None else f.get("value")
        if isinstance(v, dict):
            v = f"{v.get('from') or '…'} to {v.get('to') or '…'}"
        elif isinstance(v, list):
            v = ", ".join(str(x) for x in v[:5]) + ("…" if len(v) > 5 else "")
        parts.append(f"{f.get('field')} {f.get('op', 'in').replace('_', ' ')} {v}")
    return "; ".join(parts) if parts else "No filters applied"


def widget_results(snap: svc.Snapshot, config: dict[str, Any], filters: list[dict[str, Any]],
                   only: str | None = None, with_png: bool = True) -> list[dict[str, Any]]:
    items = []
    for w in config.get("widgets", []):
        if only and w.get("id") != only:
            continue
        item: dict[str, Any] = {"widget": w, "result": None, "png": None}
        try:
            f = filters_for_widget(w, filters)
            if w["type"] == "insights":
                ins = svc.run_insights(snap, f)["insights"]
                item["insights"] = ins
                item["result"] = {"lines": [i["text"] for i in ins]}
            elif w["type"] == "text":
                item["result"] = {"lines": [str((w.get("options") or {}).get("text", ""))]}
            elif w["type"] == "records":
                item["result"] = svc.run_records(snap, f, None, 50, 0)
            else:
                spec = {**(w.get("query") or {}), "filters": f}
                item["result"] = svc.run_widget_query(snap, w["type"], spec)
        except Exception as e:  # noqa: BLE001 - one broken widget must not break the export
            item["error"] = str(getattr(e, "detail", e))
        if with_png and w["type"] not in ("kpi",) and item.get("result") is not None and w["type"] != "insights":
            item["png"] = render.render_widget_png(w, item["result"])
        items.append(item)
    return items


def create_export(db: Session, *, org_id: uuid.UUID, fmt: str, dashboard_id: uuid.UUID | None = None,
                  dataset_id: uuid.UUID | None = None, widget_id: str | None = None, filters: list | None = None,
                  config_source: str = "published", requested_by: uuid.UUID | None = None,
                  share_id: uuid.UUID | None = None) -> Export:
    if fmt not in CONTENT_TYPES:
        raise ValueError("Unsupported export format")
    e = Export(org_id=org_id, dashboard_id=dashboard_id, dataset_id=dataset_id, widget_id=widget_id, format=fmt,
               params={"filters": filters or [], "config_source": config_source}, requested_by=requested_by,
               share_id=share_id)
    db.add(e)
    db.flush()
    db.commit()
    enqueue("app.services.exports.export_job", str(e.id), queue="reports", job_id=f"export-{e.id}")
    return e


def export_job(export_id: str) -> str:
    with session_scope() as db:
        e = db.get(Export, uuid.UUID(export_id))
        if e is None or e.status == "ready":
            return "skipped"
        e.status = "running"
        db.commit()
        try:
            data, filename = produce(db, e)
            fd, tmp = tempfile.mkstemp()
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            try:
                key = f"orgs/{e.org_id}/exports/{e.id}/{filename}"
                put_encrypted(key, tmp, str(e.org_id))
            finally:
                os.unlink(tmp)
            e.storage_key, e.filename, e.status, e.finished_at = key, filename, "ready", datetime.now(UTC)
            JOBS.labels("export", "ok").inc()
            return "ready"
        except (ValueError, QueryError) as ex:
            e.status, e.error, e.finished_at = "failed", str(ex)[:500], datetime.now(UTC)
            JOBS.labels("export", "failed").inc()
            return "failed"
        except Exception as ex:
            log.exception("export_failed", export_id=export_id)
            e.status, e.error = "failed", "Export failed unexpectedly."
            db.commit()
            raise ex


def produce(db: Session, e: Export) -> tuple[bytes, str]:
    filters = (e.params or {}).get("filters") or []
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M")
    if e.dataset_id and not e.dashboard_id:
        ds = db.get(Dataset, e.dataset_id)
        if ds is None or ds.org_id != e.org_id:
            raise ValueError("Dataset not found")
        snap = svc.load_snapshot(db, ds)
        return dataset_csv(snap, filters), f"{slug(ds.name)}-{stamp}.csv"
    d = db.get(Dashboard, e.dashboard_id)
    if d is None or d.org_id != e.org_id:
        raise ValueError("Dashboard not found")
    config = d.draft_config if (e.params or {}).get("config_source") == "draft" else (d.published_config or {})
    ds = db.get(Dataset, d.dataset_id)
    if ds is None:
        raise ValueError("The dashboard's dataset no longer exists.")
    snap = svc.load_snapshot(db, ds)
    if e.format in ("png", "csv") and e.widget_id:
        items = widget_results(snap, config, filters, only=e.widget_id, with_png=e.format == "png")
        if not items:
            raise ValueError("Widget not found")
        it = items[0]
        if it.get("error"):
            raise ValueError(it["error"])
        w = it["widget"]
        name = slug(w.get("title") or "widget")
        if e.format == "png":
            return it["png"] or render.render_widget_png(w, it["result"]), f"{name}-{stamp}.png"
        r = it["result"] or {"columns": [], "rows": []}
        if w["type"] == "kpi":
            cols, rows = ["Metric", "Value", "Current period", "Previous period", "Change"], [[
                w.get("title"), r.get("value"), r.get("current"), r.get("previous"), r.get("change")]]
        elif w["type"] == "insights":
            cols, rows = ["Insight"], [[x] for x in r.get("lines", [])]
        else:
            dims, meas = render.labels_for(w, r)
            cols = dims + (["Series"] if (w.get("query") or {}).get("breakdown") else []) + meas
            cols += [f.get("label") or "Target" for f in r.get("fields") or [] if f.get("kind") == "target"]
            cols = cols[: len(r["columns"])] if r.get("columns") else cols
            rows = r["rows"]
        return render.to_csv(cols, rows), f"{name}-{stamp}.csv"
    items = widget_results(snap, config, filters)
    subtitle = (f"{ds.name} · data version {snap.version.version_number} "
                f"({snap.version.completed_at.strftime('%Y-%m-%d') if snap.version.completed_at else ''}) · "
                f"Filters: {describe_filters(filters)}")
    if e.format == "pdf":
        return render.build_pdf(d.name, subtitle, items), f"{slug(d.name)}-{stamp}.pdf"
    if e.format == "pptx":
        return render.build_pptx(d.name, subtitle, items), f"{slug(d.name)}-{stamp}.pptx"
    raise ValueError("Unsupported format for a dashboard export")


def dataset_csv(snap: svc.Snapshot, filters: list[dict[str, Any]]) -> bytes:
    from app.engine.analytics import query as q
    from app.engine.analytics.duck import execute_arrow, quote_ident

    ctx = snap.ctx()
    where, params = q.build_where(ctx, filters)
    names = [c["name"] for c in ctx.schema]
    sel = ", ".join(f"{ctx.field_sql(n)} AS {quote_ident(n)}" for n in names)
    tbl = execute_arrow(f"SELECT {sel} FROM (SELECT * FROM {ctx.source_sql}) WHERE {where} ORDER BY __row", params, ctx.org_id)
    rows = []
    for batch in tbl.to_batches(50_000):
        cols = [c.to_pylist() for c in batch.columns]
        for i in range(batch.num_rows):
            rows.append([q.jsonable(c[i]) for c in cols])
    return render.to_csv(names, rows)


def download_token(e: Export, ttl_s: int = 900) -> str:
    return sign_payload({"eid": str(e.id), "org": str(e.org_id)}, ttl_s)

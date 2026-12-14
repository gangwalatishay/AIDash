from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.deps import OrgCtx, editor, get_owned, viewer
from app.engine.formula.engine import FormulaError, validate
from app.engine.ingest.cleaning import RecipeError, resolve
from app.infra import audit, rate_limit
from app.models import CalculatedField, Dashboard, Dataset, DatasetVersion, Upload, Workspace
from app.security.crypto import hash_token, new_token
from app.services import analytics as svc
from app.services import ingestion
from app.services.lifecycle import delete_dataset

router = APIRouter(prefix="/api/orgs/{org_id}", tags=["datasets"])


# ---------------------------------------------------------------- serializers


def upload_out(u: Upload, full: bool = False) -> dict[str, Any]:
    out = {"id": str(u.id), "filename": u.filename, "file_kind": u.file_kind, "size_bytes": u.size_bytes,
           "status": u.status, "scan_status": u.scan_status, "source": u.source, "error": u.error,
           "workspace_id": str(u.workspace_id), "sanitization": u.sanitization or {},
           "target_dataset_id": str(u.target_dataset_id) if u.target_dataset_id else None, "target_mode": u.target_mode,
           "created_at": u.created_at.isoformat()}
    if full:
        out["inspection"] = u.inspection
    elif u.inspection:
        out["sheets"] = [{"name": s["name"], "rows": s.get("rows"), "cols": s.get("cols"), "empty": s.get("empty")}
                         for s in u.inspection.get("sheets", [])]
    return out


def version_out(v: DatasetVersion, full: bool = False) -> dict[str, Any]:
    out = {"id": str(v.id), "version_number": v.version_number, "mode": v.mode, "status": v.status,
           "row_count": v.row_count, "column_count": v.column_count, "error": v.error, "progress": v.progress,
           "drift": v.drift, "note": v.note, "created_at": v.created_at.isoformat(), "attempts": v.attempts,
           "completed_at": v.completed_at.isoformat() if v.completed_at else None, "timings": v.timings or {},
           "upload_id": str(v.upload_id) if v.upload_id else None,
           "quality_score": (v.profile or {}).get("quality_score")}
    if full:
        out.update({"schema": v.schema, "profile": v.profile, "recipe": v.recipe, "base_schema": v.base_schema})
    return out


def dataset_out(db: Session, ds: Dataset, full: bool = False) -> dict[str, Any]:
    cur = db.get(DatasetVersion, ds.current_version_id) if ds.current_version_id else None
    latest = db.scalar(select(DatasetVersion).where(DatasetVersion.dataset_id == ds.id)
                       .order_by(DatasetVersion.version_number.desc()).limit(1))
    out: dict[str, Any] = {
        "id": str(ds.id), "name": ds.name, "description": ds.description, "status": ds.status,
        "workspace_id": str(ds.workspace_id), "created_at": ds.created_at.isoformat(), "updated_at": ds.updated_at.isoformat(),
        "source_kind": ds.source_kind, "current_version": version_out(cur, full) if cur else None,
        "latest_version": version_out(latest) if latest else None,
        "has_inbound_email": ds.inbound_token_hash is not None, "sync": _sync_out(ds.sync),
    }
    if full:
        out["recipe"] = ds.recipe
        dash = db.scalars(select(Dashboard).where(Dashboard.dataset_id == ds.id).order_by(Dashboard.created_at)).all()
        out["dashboards"] = [{"id": str(d.id), "name": d.name} for d in dash]
    return out


def _sync_out(sync: dict | None) -> dict[str, Any]:
    s = dict(sync or {})
    return {k: s.get(k) for k in ("enabled", "provider", "file_name", "mode", "last_synced_at", "last_error", "integration_id")}


def _dataset(ctx: OrgCtx, dataset_id: uuid.UUID) -> Dataset:
    return get_owned(ctx.db, Dataset, dataset_id, ctx.org_id)


# ---------------------------------------------------------------- uploads


@router.post("/uploads", status_code=201)
def upload_files(request: Request, files: list[UploadFile] = File(...), workspace_id: uuid.UUID = Form(...),
                 target_dataset_id: uuid.UUID | None = Form(None), mode: str | None = Form(None),
                 ctx: OrgCtx = Depends(editor)) -> dict[str, Any]:
    rate_limit(f"upload:{ctx.org_id}", 120, 3600)
    if len(files) > 20:
        raise HTTPException(status_code=422, detail="Upload at most 20 files at once.")
    if target_dataset_id:
        _dataset(ctx, target_dataset_id)
    results = []
    for f in files:
        try:
            up = ingestion.receive_file(ctx.db, org_id=ctx.org_id, workspace_id=workspace_id, user_id=ctx.user.id,
                                        filename=f.filename or "upload", stream=f.file, target_dataset_id=target_dataset_id,
                                        target_mode=mode)
            audit(ctx.db, "upload.created", org_id=ctx.org_id, user=ctx.user, target_type="upload", target_id=up.id,
                  details={"filename": up.filename, "size": up.size_bytes, "kind": up.file_kind, "scan": up.scan_status,
                           "removed_parts": (up.sanitization or {}).get("removed_parts", [])}, request=request)
            ctx.db.commit()
            results.append({"ok": True, "upload": upload_out(up, full=True)})
        except HTTPException as e:
            ctx.db.rollback()
            audit(ctx.db, "upload.rejected", org_id=ctx.org_id, user=ctx.user, details={"filename": f.filename, "reason": e.detail},
                  request=request)
            ctx.db.commit()
            results.append({"ok": False, "filename": f.filename, "error": e.detail, "status_code": e.status_code})
    return {"results": results}


@router.get("/uploads")
def list_uploads(workspace_id: uuid.UUID | None = None, ctx: OrgCtx = Depends(editor)) -> dict[str, Any]:
    q = select(Upload).where(Upload.org_id == ctx.org_id)
    if workspace_id:
        q = q.where(Upload.workspace_id == workspace_id)
    rows = ctx.db.scalars(q.order_by(Upload.created_at.desc()).limit(100)).all()
    return {"uploads": [upload_out(u) for u in rows]}


@router.get("/uploads/{upload_id}")
def get_upload(upload_id: uuid.UUID, ctx: OrgCtx = Depends(editor)) -> dict[str, Any]:
    up = get_owned(ctx.db, Upload, upload_id, ctx.org_id)
    versions = ctx.db.scalars(select(DatasetVersion).where(DatasetVersion.upload_id == up.id)).all()
    return {"upload": upload_out(up, full=True),
            "versions": [{**version_out(v), "dataset_id": str(v.dataset_id)} for v in versions]}


@router.get("/uploads/{upload_id}/preview")
def preview_upload(upload_id: uuid.UUID, sheet: str | None = None, rows: int = 60, ctx: OrgCtx = Depends(editor)) -> dict[str, Any]:
    up = get_owned(ctx.db, Upload, upload_id, ctx.org_id)
    if up.status == "failed" and not up.inspection:
        raise HTTPException(status_code=409, detail=up.error or "Upload failed")
    from app.engine.ingest.reader import ParseError

    try:
        return {"grid": ingestion.upload_preview(up, sheet, max(5, min(rows, 200)))}
    except ParseError as e:
        raise HTTPException(status_code=404, detail=str(e)) from e


class IngestIn(BaseModel):
    sheets: list[str] = Field(default_factory=list)
    combine: bool = False
    selection: dict[str, Any] = Field(default_factory=dict)
    dataset_name: str | None = Field(default=None, max_length=300)
    mode: str = "new"
    target_dataset_id: uuid.UUID | None = None


@router.post("/uploads/{upload_id}/ingest")
def ingest_upload(upload_id: uuid.UUID, body: IngestIn, request: Request, ctx: OrgCtx = Depends(editor)) -> dict[str, Any]:
    up = get_owned(ctx.db, Upload, upload_id, ctx.org_id)
    versions = ingestion.start_ingest(ctx.db, up, user_id=ctx.user.id, sheets=body.sheets, combine=body.combine,
                                      selection=body.selection, dataset_name=body.dataset_name, mode=body.mode,
                                      target_dataset_id=body.target_dataset_id)
    audit(ctx.db, "dataset.ingest_started", org_id=ctx.org_id, user=ctx.user, target_type="upload", target_id=up.id,
          details={"mode": body.mode, "sheets": body.sheets, "datasets": [str(v.dataset_id) for v in versions]}, request=request)
    ctx.db.refresh(up)
    out = []
    for v in versions:
        ctx.db.refresh(v)
        out.append({**version_out(v), "dataset_id": str(v.dataset_id)})
    return {"versions": out}


@router.post("/uploads/{upload_id}/retry")
def retry_upload(upload_id: uuid.UUID, ctx: OrgCtx = Depends(editor)) -> dict[str, Any]:
    up = get_owned(ctx.db, Upload, upload_id, ctx.org_id)
    up.attempts += 1
    failed = ctx.db.scalars(select(DatasetVersion).where(DatasetVersion.upload_id == up.id, DatasetVersion.status == "failed")).all()
    if failed:
        for v in failed:
            v.status, v.error = "pending", None
        up.status = "ingesting"
        ctx.db.commit()
        for v in failed:
            ingestion.enqueue_version(v)
    elif not up.inspection:
        up.status = "inspecting"
        ctx.db.commit()
        from app.infra import enqueue

        enqueue("app.services.ingestion.inspect_job", str(up.id), queue="ingest", job_id=f"inspect-{up.id}-{up.attempts}")
    else:
        raise HTTPException(status_code=409, detail="Nothing to retry.")
    ctx.db.refresh(up)
    return {"upload": upload_out(up, full=True)}


@router.delete("/uploads/{upload_id}")
def delete_upload(upload_id: uuid.UUID, request: Request, ctx: OrgCtx = Depends(editor)) -> dict[str, bool]:
    up = get_owned(ctx.db, Upload, upload_id, ctx.org_id)
    from app.storage import get_storage

    in_use = ctx.db.scalar(select(DatasetVersion.id).where(DatasetVersion.upload_id == up.id, DatasetVersion.status == "ready"))
    if not in_use:
        get_storage().delete(up.storage_key)
    ctx.db.delete(up)
    audit(ctx.db, "upload.deleted", org_id=ctx.org_id, user=ctx.user, target_type="upload", target_id=up.id, request=request)
    return {"ok": True}


# ---------------------------------------------------------------- datasets


@router.get("/datasets")
def list_datasets(workspace_id: uuid.UUID | None = None, ctx: OrgCtx = Depends(viewer)) -> dict[str, Any]:
    q = select(Dataset).where(Dataset.org_id == ctx.org_id)
    if workspace_id:
        q = q.where(Dataset.workspace_id == workspace_id)
    rows = ctx.db.scalars(q.order_by(Dataset.updated_at.desc())).all()
    return {"datasets": [dataset_out(ctx.db, d) for d in rows]}


@router.get("/datasets/{dataset_id}")
def get_dataset(dataset_id: uuid.UUID, ctx: OrgCtx = Depends(viewer)) -> dict[str, Any]:
    ds = _dataset(ctx, dataset_id)
    out = dataset_out(ctx.db, ds, full=True)
    calcs = ctx.db.scalars(select(CalculatedField).where(CalculatedField.dataset_id == ds.id).order_by(CalculatedField.created_at)).all()
    out["calculated_fields"] = [calc_out(c) for c in calcs]
    return {"dataset": out}


class DatasetPatch(BaseModel):
    name: str | None = Field(default=None, max_length=300)
    description: str | None = Field(default=None, max_length=5000)
    workspace_id: uuid.UUID | None = None


@router.patch("/datasets/{dataset_id}")
def update_dataset(dataset_id: uuid.UUID, body: DatasetPatch, ctx: OrgCtx = Depends(editor)) -> dict[str, Any]:
    ds = _dataset(ctx, dataset_id)
    if body.name is not None:
        ds.name = body.name.strip() or ds.name
    if body.description is not None:
        ds.description = body.description
    if body.workspace_id is not None:
        get_owned(ctx.db, Workspace, body.workspace_id, ctx.org_id)
        ds.workspace_id = body.workspace_id
    ds.updated_at = datetime.now(UTC)
    return {"dataset": dataset_out(ctx.db, ds)}


@router.delete("/datasets/{dataset_id}")
def remove_dataset(dataset_id: uuid.UUID, request: Request, ctx: OrgCtx = Depends(editor)) -> dict[str, bool]:
    ds = _dataset(ctx, dataset_id)
    audit(ctx.db, "dataset.deleted", org_id=ctx.org_id, user=ctx.user, target_type="dataset", target_id=ds.id,
          details={"name": ds.name}, request=request)
    delete_dataset(ctx.db, ds)
    return {"ok": True}


# ---------------------------------------------------------------- versions


@router.get("/datasets/{dataset_id}/versions")
def list_versions(dataset_id: uuid.UUID, ctx: OrgCtx = Depends(viewer)) -> dict[str, Any]:
    ds = _dataset(ctx, dataset_id)
    rows = ctx.db.scalars(select(DatasetVersion).where(DatasetVersion.dataset_id == ds.id)
                          .order_by(DatasetVersion.version_number.desc())).all()
    return {"versions": [{**version_out(v), "is_current": v.id == ds.current_version_id} for v in rows]}


@router.get("/datasets/{dataset_id}/versions/{version_id}")
def get_version(dataset_id: uuid.UUID, version_id: uuid.UUID, ctx: OrgCtx = Depends(viewer)) -> dict[str, Any]:
    ds = _dataset(ctx, dataset_id)
    v = get_owned(ctx.db, DatasetVersion, version_id, ctx.org_id, dataset_id=ds.id)
    return {"version": {**version_out(v, full=True), "is_current": v.id == ds.current_version_id}}


class MappingIn(BaseModel):
    mapping: dict[str, str] = Field(default_factory=dict)  # new column name -> existing column name
    ignore_missing: bool = False


@router.post("/datasets/{dataset_id}/versions/{version_id}/mapping")
def resolve_mapping(dataset_id: uuid.UUID, version_id: uuid.UUID, body: MappingIn, request: Request,
                    ctx: OrgCtx = Depends(editor)) -> dict[str, Any]:
    ds = _dataset(ctx, dataset_id)
    v = get_owned(ctx.db, DatasetVersion, version_id, ctx.org_id, dataset_id=ds.id)
    if v.status != "needs_mapping":
        raise HTTPException(status_code=409, detail="This version does not need a column mapping.")
    drift = v.drift or {}
    for new, old in body.mapping.items():
        if new not in drift.get("added", []) or old not in drift.get("missing", []):
            raise HTTPException(status_code=422, detail=f"Invalid mapping {new} → {old}.")
    if len(set(body.mapping.values())) != len(body.mapping):
        raise HTTPException(status_code=422, detail="Each existing column can be mapped only once.")
    unresolved = [m for m in drift.get("missing", []) if m not in body.mapping.values()]
    if unresolved and not body.ignore_missing:
        raise HTTPException(status_code=422, detail=f"Map or explicitly ignore missing columns: {', '.join(unresolved)}")
    v.column_mapping = {**body.mapping, **({"__ignore_missing__": "1"} if body.ignore_missing else {})}
    v.status, v.error = "pending", None
    audit(ctx.db, "dataset.mapping_resolved", org_id=ctx.org_id, user=ctx.user, target_type="dataset", target_id=ds.id,
          details={"version": v.version_number, "mapping": body.mapping, "ignored": unresolved}, request=request)
    ctx.db.commit()
    ingestion.enqueue_version(v)
    ctx.db.refresh(v)
    return {"version": version_out(v)}


@router.post("/datasets/{dataset_id}/versions/{version_id}/restore")
def restore_version(dataset_id: uuid.UUID, version_id: uuid.UUID, request: Request, ctx: OrgCtx = Depends(editor)) -> dict[str, Any]:
    ds = _dataset(ctx, dataset_id)
    v = get_owned(ctx.db, DatasetVersion, version_id, ctx.org_id, dataset_id=ds.id)
    if v.status != "ready" or not v.staging_key:
        raise HTTPException(status_code=409, detail="Only successfully processed versions can be restored.")
    warnings = _schema_compat_warnings(ctx.db, ds, v.schema or [])
    ds.recipe = list(v.recipe or [])
    nv = ingestion.new_derived_version(ctx.db, ds, mode="restore", user_id=ctx.user.id, source=v,
                                       note=f"Restored from version {v.version_number}")
    audit(ctx.db, "dataset.version_restored", org_id=ctx.org_id, user=ctx.user, target_type="dataset", target_id=ds.id,
          details={"from_version": v.version_number, "new_version": nv.version_number}, request=request)
    ctx.db.refresh(nv)
    return {"version": version_out(nv), "warnings": warnings}


def _schema_compat_warnings(db: Session, ds: Dataset, schema: list[dict[str, Any]]) -> list[str]:
    names = {c["name"] for c in schema}
    calcs = {c.name for c in db.scalars(select(CalculatedField).where(CalculatedField.dataset_id == ds.id)).all()}
    out = []
    for d in db.scalars(select(Dashboard).where(Dashboard.dataset_id == ds.id)).all():
        for w in (d.draft_config or {}).get("widgets", []):
            for f in _widget_fields(w):
                if f not in names and f not in calcs:
                    out.append(f"Widget '{w.get('title')}' on '{d.name}' uses '{f}', which does not exist in that version.")
    return sorted(set(out))[:50]


def _widget_fields(w: dict[str, Any]) -> set[str]:
    q = w.get("query") or {}
    fields = {d.get("field") for d in q.get("dimensions") or []}
    fields |= {m.get("field") for m in q.get("measures") or [] if m.get("field")}
    if q.get("breakdown"):
        fields.add(q["breakdown"].get("field"))
    return {f for f in fields if f}


@router.post("/datasets/{dataset_id}/versions/{version_id}/retry")
def retry_version(dataset_id: uuid.UUID, version_id: uuid.UUID, ctx: OrgCtx = Depends(editor)) -> dict[str, Any]:
    ds = _dataset(ctx, dataset_id)
    v = get_owned(ctx.db, DatasetVersion, version_id, ctx.org_id, dataset_id=ds.id)
    if v.status != "failed":
        raise HTTPException(status_code=409, detail="Only failed versions can be retried.")
    v.status, v.error = "pending", None
    ctx.db.commit()
    ingestion.enqueue_version(v)
    ctx.db.refresh(v)
    return {"version": version_out(v)}


class CompareIn(BaseModel):
    version_a: uuid.UUID
    version_b: uuid.UUID
    spec: dict[str, Any] | None = None


@router.post("/datasets/{dataset_id}/compare")
def compare_versions(dataset_id: uuid.UUID, body: CompareIn, ctx: OrgCtx = Depends(viewer)) -> dict[str, Any]:
    ds = _dataset(ctx, dataset_id)
    a = svc.load_snapshot(ctx.db, ds, body.version_a)
    b = svc.load_snapshot(ctx.db, ds, body.version_b)
    if body.spec:
        return {"a": svc.run_widget_query(a, "chart", body.spec), "b": svc.run_widget_query(b, "chart", body.spec)}
    # default: totals of every numeric column + row counts, plus schema differences
    def totals(snap: svc.Snapshot) -> dict[str, Any]:
        nums = [c["name"] for c in snap.version.schema or [] if c["type"] in ("integer", "float", "currency", "percentage")][:30]
        spec = {"measures": [{"agg": "count"}] + [{"field": n, "agg": "avg" if c_type(snap, n) == "percentage" else "sum"} for n in nums]}
        r = svc.run_widget_query(snap, "chart", spec)
        row = r["rows"][0] if r["rows"] else []
        return {"rows": row[0] if row else 0, "metrics": {n: row[i + 1] if row else None for i, n in enumerate(nums)}}

    def c_type(snap: svc.Snapshot, n: str) -> str:
        return next((c["type"] for c in snap.version.schema or [] if c["name"] == n), "")

    ta, tb = totals(a), totals(b)
    names_a = {c["name"] for c in a.version.schema or []}
    names_b = {c["name"] for c in b.version.schema or []}
    metrics = []
    for n in sorted(set(ta["metrics"]) | set(tb["metrics"])):
        va, vb = ta["metrics"].get(n), tb["metrics"].get(n)
        ch = (vb - va) / abs(va) if isinstance(va, (int, float)) and isinstance(vb, (int, float)) and va else None
        metrics.append({"name": n, "a": va, "b": vb, "change": ch})
    return {"a": {"version": a.version.version_number, "rows": ta["rows"]},
            "b": {"version": b.version.version_number, "rows": tb["rows"]},
            "metrics": metrics, "columns_added": sorted(names_b - names_a), "columns_removed": sorted(names_a - names_b)}


# ---------------------------------------------------------------- data preparation


@router.get("/datasets/{dataset_id}/raw-preview")
def raw_preview(dataset_id: uuid.UUID, limit: int = 100, ctx: OrgCtx = Depends(editor)) -> dict[str, Any]:
    ds = _dataset(ctx, dataset_id)
    snap = svc.load_snapshot(ctx.db, ds)
    from app.engine.analytics.duck import execute, parquet_source
    from app.engine.analytics.query import jsonable
    from app.storage import parquet_path

    if not snap.version.staging_key:
        raise HTTPException(status_code=409, detail="This version has no source snapshot.")
    src = parquet_source(parquet_path(snap.version.staging_key), str(ctx.org_id))
    res = execute(f"SELECT * FROM {src} ORDER BY __row LIMIT {max(1, min(limit, 500))}", org_id=str(ctx.org_id))
    return {"columns": res.columns, "rows": [[jsonable(x) for x in r] for r in res.rows]}


class RecipeIn(BaseModel):
    recipe: list[dict[str, Any]]


def _normalize_recipe(ctx: OrgCtx, ds: Dataset, recipe: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if len(recipe) > 200:
        raise HTTPException(status_code=422, detail="Too many transformation steps.")
    existing = {s.get("id"): s for s in ds.recipe or []}
    out = []
    for step in recipe:
        if not isinstance(step, dict):
            raise HTTPException(status_code=422, detail="Invalid step.")
        s = {k: v for k, v in step.items() if k not in ("created_at", "created_by", "auto")}
        sid = step.get("id")
        if sid and sid in existing:
            s["created_at"] = existing[sid].get("created_at")
            s["created_by"] = existing[sid].get("created_by")
            s["auto"] = existing[sid].get("auto", False)
        else:
            s["id"] = uuid.uuid4().hex[:10]
            s["created_at"] = datetime.now(UTC).isoformat()
            s["created_by"] = ctx.user.email
        out.append(s)
    return out


@router.post("/datasets/{dataset_id}/recipe/preview")
def preview_recipe(dataset_id: uuid.UUID, body: RecipeIn, ctx: OrgCtx = Depends(editor)) -> dict[str, Any]:
    ds = _dataset(ctx, dataset_id)
    snap = svc.load_snapshot(ctx.db, ds)
    from app.engine.analytics.duck import QueryError
    from app.engine.ingest.pipeline import recipe_preview
    from app.storage import parquet_path

    if not snap.version.staging_key:
        raise HTTPException(status_code=409, detail="This version has no source snapshot.")
    try:
        resolve(snap.version.base_schema or [], body.recipe)
        return recipe_preview(parquet_path(snap.version.staging_key), snap.version.base_schema or [], body.recipe, str(ctx.org_id))
    except RecipeError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    except QueryError as e:
        raise HTTPException(status_code=422, detail=f"Transformation failed: {e}") from e


@router.put("/datasets/{dataset_id}/recipe")
def save_recipe(dataset_id: uuid.UUID, body: RecipeIn, request: Request, ctx: OrgCtx = Depends(editor)) -> dict[str, Any]:
    ds = _dataset(ctx, dataset_id)
    snap = svc.load_snapshot(ctx.db, ds)
    recipe = _normalize_recipe(ctx, ds, body.recipe)
    try:
        final_schema, _ = resolve(snap.version.base_schema or [], recipe)
    except RecipeError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    before = [s.get("id") for s in ds.recipe or []]
    ds.recipe = recipe
    v = ingestion.new_derived_version(ctx.db, ds, mode="recipe", user_id=ctx.user.id, source=snap.version,
                                      note="Data preparation steps updated")
    audit(ctx.db, "dataset.recipe_updated", org_id=ctx.org_id, user=ctx.user, target_type="dataset", target_id=ds.id,
          details={"steps_before": len(before), "steps_after": len(recipe),
                   "ops": [s["op"] for s in recipe]}, request=request)
    ctx.db.refresh(v)
    return {"version": version_out(v), "warnings": _schema_compat_warnings(ctx.db, ds, final_schema)}


# ---------------------------------------------------------------- querying


class QueryIn(BaseModel):
    spec: dict[str, Any]
    type: str = "chart"
    version_id: uuid.UUID | None = None


@router.post("/datasets/{dataset_id}/query")
def query_dataset(dataset_id: uuid.UUID, body: QueryIn, ctx: OrgCtx = Depends(viewer)) -> dict[str, Any]:
    rate_limit(f"q:{ctx.user.id}", get_settings().rate_limit_api_per_min)
    ds = _dataset(ctx, dataset_id)
    snap = svc.load_snapshot(ctx.db, ds, body.version_id)
    return svc.run_widget_query(snap, body.type, body.spec)


class RecordsIn(BaseModel):
    filters: list[dict[str, Any]] = Field(default_factory=list)
    sort: list[dict[str, Any]] = Field(default_factory=list)
    limit: int = 100
    offset: int = 0
    version_id: uuid.UUID | None = None


@router.post("/datasets/{dataset_id}/records")
def dataset_records(dataset_id: uuid.UUID, body: RecordsIn, ctx: OrgCtx = Depends(viewer)) -> dict[str, Any]:
    ds = _dataset(ctx, dataset_id)
    snap = svc.load_snapshot(ctx.db, ds, body.version_id)
    return svc.run_records(snap, body.filters, body.sort, body.limit, body.offset)


@router.get("/datasets/{dataset_id}/fields/{field}/values")
def field_values(dataset_id: uuid.UUID, field: str, search: str | None = None, limit: int = 200,
                 filters: str | None = None, ctx: OrgCtx = Depends(viewer)) -> dict[str, Any]:
    ds = _dataset(ctx, dataset_id)
    snap = svc.load_snapshot(ctx.db, ds)
    try:
        flt = json.loads(filters) if filters else None
    except ValueError as e:
        raise HTTPException(status_code=422, detail="Invalid filters") from e
    return svc.run_values(snap, field, search, flt, limit)


@router.get("/datasets/{dataset_id}/fields/{field}/range")
def field_range(dataset_id: uuid.UUID, field: str, ctx: OrgCtx = Depends(viewer)) -> dict[str, Any]:
    ds = _dataset(ctx, dataset_id)
    return svc.run_range(svc.load_snapshot(ctx.db, ds), field)


class InsightsIn(BaseModel):
    filters: list[dict[str, Any]] = Field(default_factory=list)
    narrative: bool = False


@router.post("/datasets/{dataset_id}/insights")
def dataset_insights(dataset_id: uuid.UUID, body: InsightsIn, ctx: OrgCtx = Depends(viewer)) -> dict[str, Any]:
    ds = _dataset(ctx, dataset_id)
    out = svc.run_insights(svc.load_snapshot(ctx.db, ds), body.filters)
    if body.narrative:
        from app.services.exports import describe_filters
        from app.services.narrative import summarize

        out = {**out, "narrative": summarize(out["insights"], ds.name, describe_filters(body.filters), ctx.org.settings)}
    return out


# ---------------------------------------------------------------- calculated fields


class CalcIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    expression: str = Field(min_length=1, max_length=2000)
    format: dict[str, Any] = Field(default_factory=dict)


def calc_out(c: CalculatedField) -> dict[str, Any]:
    return {"id": str(c.id), "name": c.name, "expression": c.expression, "kind": c.kind, "result_type": c.result_type,
            "format": c.format or {}, "auto_generated": c.auto_generated, "created_at": c.created_at.isoformat()}


def _validate_calc(ctx: OrgCtx, ds: Dataset, body: CalcIn, exclude_id: uuid.UUID | None = None):
    snap = svc.load_snapshot(ctx.db, ds)
    schema = snap.version.schema or []
    if body.name.strip() in {c["name"] for c in schema}:
        raise HTTPException(status_code=422, detail=f"'{body.name}' is already a column name.")
    others = [c for c in snap.calc_defs if exclude_id is None or c["name"] != _calc_name(ctx, exclude_id)]
    try:
        res = validate(body.expression, schema, others, name=body.name.strip())
    except FormulaError as e:
        raise HTTPException(status_code=422, detail={"message": e.message, "position": e.position}) from e
    # dry-run against the data to catch runtime errors (e.g. type casts) before saving
    from app.engine.analytics import query as q
    from app.engine.analytics.duck import QueryError

    trial: list[dict[str, Any]] = [*others, {"name": body.name.strip(), "expression": body.expression, "kind": res.kind}]
    ctxq = q.DatasetContext(source_sql=snap.ctx().source_sql, schema=schema, calc_fields=trial, org_id=str(ctx.org_id))
    try:
        if res.kind == "aggregate":
            sample = q.run_aggregate(ctxq, {"measures": [{"calc": body.name.strip()}]})
        else:
            sample = q.run_records(ctxq, None, None, 5, 0, [body.name.strip()])
    except (QueryError, q.SpecError) as e:
        raise HTTPException(status_code=422, detail={"message": f"The formula failed on your data: {e}", "position": None}) from e
    return res, sample


def _calc_name(ctx: OrgCtx, calc_id: uuid.UUID) -> str | None:
    c = ctx.db.scalar(select(CalculatedField).where(CalculatedField.id == calc_id, CalculatedField.org_id == ctx.org_id))
    return c.name if c else None


@router.post("/datasets/{dataset_id}/calculated-fields/validate")
def validate_calc(dataset_id: uuid.UUID, body: CalcIn, ctx: OrgCtx = Depends(viewer)) -> dict[str, Any]:
    ds = _dataset(ctx, dataset_id)
    res, sample = _validate_calc(ctx, ds, body)
    return {"valid": True, "kind": res.kind, "result_type": res.result_type, "references": sorted(res.references),
            "sample": sample.get("rows", [])[:5]}


@router.post("/datasets/{dataset_id}/calculated-fields", status_code=201)
def create_calc(dataset_id: uuid.UUID, body: CalcIn, request: Request, ctx: OrgCtx = Depends(editor)) -> dict[str, Any]:
    ds = _dataset(ctx, dataset_id)
    if ctx.db.scalar(select(CalculatedField.id).where(CalculatedField.dataset_id == ds.id, CalculatedField.name == body.name.strip())):
        raise HTTPException(status_code=409, detail="A calculated field with this name already exists.")
    res, _ = _validate_calc(ctx, ds, body)
    c = CalculatedField(org_id=ctx.org_id, dataset_id=ds.id, name=body.name.strip(), expression=body.expression,
                        kind=res.kind, result_type=res.result_type, format=body.format, created_by=ctx.user.id)
    ctx.db.add(c)
    ctx.db.flush()
    audit(ctx.db, "calc_field.created", org_id=ctx.org_id, user=ctx.user, target_type="calculated_field", target_id=c.id,
          details={"name": c.name, "expression": c.expression}, request=request)
    return {"calculated_field": calc_out(c)}


@router.patch("/datasets/{dataset_id}/calculated-fields/{calc_id}")
def update_calc(dataset_id: uuid.UUID, calc_id: uuid.UUID, body: CalcIn, request: Request, ctx: OrgCtx = Depends(editor)) -> dict[str, Any]:
    ds = _dataset(ctx, dataset_id)
    c = get_owned(ctx.db, CalculatedField, calc_id, ctx.org_id, dataset_id=ds.id)
    res, _ = _validate_calc(ctx, ds, body, exclude_id=c.id)
    c.name, c.expression, c.kind, c.result_type, c.format = body.name.strip(), body.expression, res.kind, res.result_type, body.format
    c.updated_at = datetime.now(UTC)
    audit(ctx.db, "calc_field.updated", org_id=ctx.org_id, user=ctx.user, target_type="calculated_field", target_id=c.id,
          details={"name": c.name, "expression": c.expression}, request=request)
    return {"calculated_field": calc_out(c)}


@router.delete("/datasets/{dataset_id}/calculated-fields/{calc_id}")
def delete_calc(dataset_id: uuid.UUID, calc_id: uuid.UUID, request: Request, ctx: OrgCtx = Depends(editor)) -> dict[str, bool]:
    ds = _dataset(ctx, dataset_id)
    c = get_owned(ctx.db, CalculatedField, calc_id, ctx.org_id, dataset_id=ds.id)
    ctx.db.delete(c)
    audit(ctx.db, "calc_field.deleted", org_id=ctx.org_id, user=ctx.user, target_type="calculated_field", target_id=c.id,
          details={"name": c.name}, request=request)
    return {"ok": True}


# ---------------------------------------------------------------- dashboard generation


@router.post("/datasets/{dataset_id}/generate-dashboard", status_code=201)
def generate_dashboard(dataset_id: uuid.UUID, request: Request, ctx: OrgCtx = Depends(editor)) -> dict[str, Any]:
    ds = _dataset(ctx, dataset_id)
    snap = svc.load_snapshot(ctx.db, ds)
    dash = ingestion.create_auto_dashboard(ctx.db, ds, snap.version)
    dash.created_by = ctx.user.id
    audit(ctx.db, "dashboard.generated", org_id=ctx.org_id, user=ctx.user, target_type="dashboard", target_id=dash.id, request=request)
    return {"dashboard": {"id": str(dash.id), "name": dash.name}}


# ---------------------------------------------------------------- email-to-ingest


class InboundIn(BaseModel):
    mode: str = "replace"


@router.post("/datasets/{dataset_id}/inbound-email")
def enable_inbound(dataset_id: uuid.UUID, body: InboundIn, request: Request, ctx: OrgCtx = Depends(editor)) -> dict[str, Any]:
    ds = _dataset(ctx, dataset_id)
    s = get_settings()
    if not s.inbound_email_domain:
        raise HTTPException(status_code=409, detail="Email-to-ingest is not configured (INBOUND_EMAIL_DOMAIN).")
    if body.mode not in ("replace", "append"):
        raise HTTPException(status_code=422, detail="Invalid mode")
    token = new_token(18).replace("-", "").replace("_", "")[:24].lower()
    ds.inbound_token_hash = hash_token(token)
    ds.inbound_mode = body.mode
    audit(ctx.db, "dataset.inbound_email_enabled", org_id=ctx.org_id, user=ctx.user, target_type="dataset", target_id=ds.id, request=request)
    return {"address": f"ingest+{token}@{s.inbound_email_domain}", "mode": body.mode,
            "note": "Copy this address now; it is shown only once. Rotating creates a new address."}


@router.delete("/datasets/{dataset_id}/inbound-email")
def disable_inbound(dataset_id: uuid.UUID, request: Request, ctx: OrgCtx = Depends(editor)) -> dict[str, bool]:
    ds = _dataset(ctx, dataset_id)
    ds.inbound_token_hash = None
    audit(ctx.db, "dataset.inbound_email_disabled", org_id=ctx.org_id, user=ctx.user, target_type="dataset", target_id=ds.id, request=request)
    return {"ok": True}

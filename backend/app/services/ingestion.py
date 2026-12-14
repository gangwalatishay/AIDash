"""Ingestion orchestration: upload intake (validation, sanitization, malware scan, encryption),
workbook inspection, background processing of dataset versions (idempotent, retry-safe), schema
drift detection, snapshot activation and automatic dashboard generation."""

from __future__ import annotations

import difflib
import os
import shutil
import tempfile
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from typing import IO, Any

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import session_scope
from app.engine.ingest import pipeline
from app.engine.ingest.filesafety import (
    UnsafeFileError,
    check_and_sanitize_xlsx,
    check_xls,
    detect_kind,
    scan_for_malware,
)
from app.engine.ingest.reader import ParseError, inspect_file, sheet_grid_preview
from app.infra import enqueue
from app.models import CalculatedField, Dashboard, Dataset, DatasetVersion, Upload, Workspace
from app.observability import INGEST_LATENCY, JOBS, log
from app.security.crypto import sha256_file
from app.storage import get_storage, open_decrypted, put_encrypted

INLINE_INSPECT_BYTES = 15 * 1024 * 1024
EXT = {"csv": ".csv", "xlsx": ".xlsx", "xls": ".xls"}


def _now() -> datetime:
    return datetime.now(UTC)


def dataset_prefix(org_id: Any, dataset_id: Any) -> str:
    return f"orgs/{org_id}/datasets/{dataset_id}"


# ---------------------------------------------------------------- intake


def receive_file(db: Session, *, org_id: uuid.UUID, workspace_id: uuid.UUID, user_id: uuid.UUID | None,
                 filename: str, stream: IO[bytes], source: str = "upload",
                 target_dataset_id: uuid.UUID | None = None, target_mode: str | None = None,
                 auto_ingest: bool = False) -> Upload:
    s = get_settings()
    ws = db.scalar(select(Workspace).where(Workspace.id == workspace_id, Workspace.org_id == org_id))
    if ws is None:
        raise HTTPException(status_code=404, detail="Workspace not found")
    filename = os.path.basename(filename or "upload").replace("\x00", "")[:300] or "upload"
    fd, tmp = tempfile.mkstemp(prefix="aidash-up-")
    os.chmod(tmp, 0o600)
    size = 0
    try:
        with os.fdopen(fd, "wb") as out:
            while True:
                chunk = stream.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > s.max_upload_bytes:
                    raise HTTPException(status_code=413, detail=f"File exceeds the {s.max_upload_mb} MB limit.")
                out.write(chunk)
        if size == 0:
            raise HTTPException(status_code=422, detail="The file is empty.")
        try:
            kind = detect_kind(tmp, filename)
            report = check_and_sanitize_xlsx(tmp) if kind == "xlsx" else check_xls(tmp) if kind == "xls" else None
            scan = scan_for_malware(tmp)
        except UnsafeFileError as e:
            raise HTTPException(status_code=422, detail=str(e)) from e
        with open(tmp, "rb") as fh:
            digest = sha256_file(fh)
        up = Upload(org_id=org_id, workspace_id=workspace_id, uploaded_by=user_id, filename=filename, file_kind=kind,
                    size_bytes=size, sha256=digest, storage_key="", source=source, status="inspecting",
                    scan_status=scan, target_dataset_id=target_dataset_id, target_mode=target_mode,
                    auto_ingest=auto_ingest,
                    sanitization={"removed_parts": report.removed_parts, "notes": report.notes} if report else {})
        db.add(up)
        db.flush()
        up.storage_key = f"orgs/{org_id}/uploads/{up.id}/source{EXT[kind]}"
        put_encrypted(up.storage_key, tmp, str(org_id))
        if size <= INLINE_INSPECT_BYTES:
            _inspect(db, up, tmp)
        else:
            db.commit()
            enqueue("app.services.ingestion.inspect_job", str(up.id), queue="ingest", job_id=f"inspect-{up.id}")
        return up
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def _inspect(db: Session, up: Upload, path: str) -> None:
    try:
        up.inspection = inspect_file(path, up.file_kind)
        up.status = "awaiting_selection"
        up.error = None
    except (ParseError, UnsafeFileError) as e:
        up.status, up.error = "failed", str(e)
    except Exception as e:  # noqa: BLE001
        log.exception("inspect_failed", upload_id=str(up.id))
        up.status, up.error = "failed", "The file could not be read. It may be corrupted; re-export it and try again."
        _ = e
    up.updated_at = _now()
    if up.status == "awaiting_selection" and up.auto_ingest and up.target_dataset_id:
        ds = db.get(Dataset, up.target_dataset_id)
        if ds is not None and ds.org_id == up.org_id:
            sel = dict(ds.source_selection or {})
            insp = up.inspection or {}
            sheets = [s for s in sel.get("sheets", []) if any(x["name"] == s for x in insp.get("sheets", []))]
            if not sheets and insp.get("sheets"):
                sheets = [insp["sheets"][0]["name"]]
            start_ingest(db, up, user_id=None, sheets=sheets, combine=sel.get("combine", False),
                         selection=sel.get("selection") or {}, dataset_name=ds.name, mode=up.target_mode or "replace",
                         target_dataset_id=ds.id)


def inspect_job(upload_id: str) -> str:
    with session_scope() as db:
        up = db.get(Upload, uuid.UUID(upload_id))
        if up is None or up.status not in ("inspecting", "failed"):
            return "skipped"
        with open_decrypted(up.storage_key, str(up.org_id), EXT[up.file_kind]) as path:
            _inspect(db, up, path)
        JOBS.labels("inspect", up.status).inc()
        return up.status


def upload_preview(up: Upload, sheet: str | None, rows: int = 60) -> list[list[str | None]]:
    with open_decrypted(up.storage_key, str(up.org_id), EXT[up.file_kind]) as path:
        return sheet_grid_preview(path, up.file_kind, sheet, rows)


# ---------------------------------------------------------------- start ingestion


def start_ingest(db: Session, up: Upload, *, user_id: uuid.UUID | None, sheets: list[str], combine: bool,
                 selection: dict[str, Any], dataset_name: str | None, mode: str,
                 target_dataset_id: uuid.UUID | None) -> list[DatasetVersion]:
    if up.status not in ("awaiting_selection", "completed", "failed") or not up.inspection:
        raise HTTPException(status_code=409, detail="The upload is not ready for ingestion.")
    available = {s["name"] for s in up.inspection.get("sheets", []) if not s.get("error")}
    if up.file_kind == "csv":
        sheets = [None]  # type: ignore[list-item]
    else:
        if not sheets:
            raise HTTPException(status_code=422, detail="Select at least one sheet.")
        bad = [s for s in sheets if s not in available]
        if bad:
            raise HTTPException(status_code=422, detail=f"Unknown sheet(s): {', '.join(bad)}")
    if mode not in ("new", "append", "replace"):
        raise HTTPException(status_code=422, detail="Invalid mode.")
    if mode != "new" and not target_dataset_id:
        raise HTTPException(status_code=422, detail="Choose the dataset to update.")
    if mode != "new" and len(sheets) > 1 and not combine:
        raise HTTPException(status_code=422, detail="Updating an existing dataset requires one sheet or combined sheets.")

    groups: list[list[str | None]] = [list(sheets)] if (combine or len(sheets) <= 1) else [[s] for s in sheets]
    versions = []
    for group in groups:
        sel = {"sheets": group, "combine": len(group) > 1, "selection": _selection_for(up, group, selection),
               "csv": (up.inspection or {}).get("csv")}
        if mode == "new":
            base = dataset_name or os.path.splitext(up.filename)[0]
            name = base if len(groups) == 1 else f"{base} — {group[0]}"
            ds = Dataset(org_id=up.org_id, workspace_id=up.workspace_id, name=name[:300], created_by=user_id,
                         status="processing", source_kind=up.source,
                         source_selection={"sheets": group, "combine": len(group) > 1, "selection": sel["selection"]},
                         recipe=[_auto_step("trim", {"columns": "*"})])
            db.add(ds)
            db.flush()
            vnum, vmode = 1, "initial"
        else:
            found = db.scalar(select(Dataset).where(Dataset.id == target_dataset_id, Dataset.org_id == up.org_id))
            if found is None:
                raise HTTPException(status_code=404, detail="Dataset not found")
            ds = found
            vnum = next_version_number(db, ds.id)
            vmode = mode
            ds.source_selection = {"sheets": group, "combine": len(group) > 1, "selection": sel["selection"]}
        _apply_external_sync(ds, up, mode)
        v = DatasetVersion(org_id=up.org_id, dataset_id=ds.id, version_number=vnum, upload_id=up.id, mode=vmode,
                           status="pending", selection=sel, created_by=user_id, recipe=list(ds.recipe or []),
                           parent_version_id=ds.current_version_id,
                           note=f"{up.filename}" + (f" · {', '.join(g for g in group if g)}" if group != [None] else ""))
        db.add(v)
        db.flush()
        versions.append(v)
    up.status = "ingesting"
    up.updated_at = _now()
    db.commit()
    for v in versions:
        enqueue_version(v)
    return versions


def _apply_external_sync(ds: Dataset, up: Upload, mode: str) -> None:
    """An import from a cloud file or a data connection with "keep in sync" ticked puts the dataset on automatic
    refresh (the poll job in ``beat`` then picks it up)."""
    ext = (up.inspection or {}).get("external") or {}
    if not ext.get("sync"):
        return
    now = _now().isoformat()
    refresh_mode = "replace" if mode == "new" else mode
    if ext.get("integration_id"):
        ds.sync = {"enabled": True, "integration_id": ext["integration_id"], "provider": up.source,
                   "file_id": ext.get("file_id"), "file_name": ext.get("name") or up.filename, "mode": refresh_mode,
                   "etag": ext.get("etag"), "last_synced_at": now, "last_error": None}
    elif ext.get("connection_id"):
        ds.sync = {"enabled": True, "connection_id": ext["connection_id"], "provider": up.source, "stream": ext.get("stream"),
                   "file_name": ext.get("stream"), "mode": ext.get("mode") or refresh_mode,
                   "interval_minutes": ext.get("interval_minutes") or 60, "cursor": ext.get("cursor"),
                   "cursor_column": ext.get("cursor_column"),
                   "last_synced_at": now, "last_error": None}


def _selection_for(up: Upload, group: list[str | None], selection: dict[str, Any]) -> dict[str, Any]:
    per = dict(selection.get("per_sheet") or {})
    out: dict[str, Any] = {"per_sheet": {}}
    for s in (up.inspection or {}).get("sheets", []):
        key = s["name"] if up.file_kind != "csv" else ""
        name = s["name"] if up.file_kind != "csv" else None
        if name not in group:
            continue
        chosen = per.get(key) or per.get(s["name"]) or s.get("detected") or {}
        out["per_sheet"][key] = {k: chosen.get(k) for k in ("header_row", "header_rows", "first_col", "last_col", "last_row", "skip_subtotals") if k in chosen}
    return out


def _auto_step(op: str, extra: dict[str, Any]) -> dict[str, Any]:
    return {"id": uuid.uuid4().hex[:10], "op": op, **extra, "auto": True, "created_at": _now().isoformat(), "created_by": "system"}


def enqueue_version(v: DatasetVersion) -> None:
    enqueue("app.services.ingestion.process_version_job", str(v.id), queue="ingest", job_id=f"ingest-{v.id}-{v.attempts}")


# ---------------------------------------------------------------- processing


class DriftNeedsMapping(Exception):
    pass


def process_version_job(version_id: str) -> str:
    t0 = time.perf_counter()
    vid = uuid.UUID(version_id)
    with session_scope() as db:
        v = db.scalar(select(DatasetVersion).where(DatasetVersion.id == vid).with_for_update(skip_locked=True))
        if v is None:
            return "locked-or-missing"
        if v.status in ("ready", "needs_mapping"):
            return v.status  # idempotent: a retry never re-activates or duplicates a snapshot
        v.status = "processing"
        v.attempts += 1
        v.progress = 5
        v.error = None
        db.commit()
    try:
        status = _process(vid)
        JOBS.labels("ingest", status).inc()
        return status
    except (ParseError, UnsafeFileError, ValueError) as e:
        _fail(vid, str(e))
        JOBS.labels("ingest", "failed").inc()
        return "failed"
    except Exception as e:
        log.exception("ingest_failed", version_id=version_id)
        _fail(vid, "Processing failed unexpectedly. Retry the upload; if it keeps failing contact support.",
              retryable=True)
        JOBS.labels("ingest", "error").inc()
        raise e  # transient errors are retried by the queue
    finally:
        log.info("ingest_finished", version_id=version_id, seconds=round(time.perf_counter() - t0, 3))


def _fail(vid: uuid.UUID, message: str, retryable: bool = False) -> None:
    with session_scope() as db:
        v = db.get(DatasetVersion, vid)
        if v is None:
            return
        v.status = "failed"
        v.error = message[:1000]
        v.completed_at = _now()
        ds = db.get(Dataset, v.dataset_id)
        if ds is not None:
            # A failed upload never affects the active snapshot.
            ds.status = "ready" if ds.current_version_id else "failed"
        if v.upload_id:
            up = db.get(Upload, v.upload_id)
            if up is not None:
                up.status, up.error = "failed", message[:1000]


def _set_progress(vid: uuid.UUID, pct: int) -> None:
    with session_scope() as db:
        v = db.get(DatasetVersion, vid)
        if v is not None:
            v.progress = pct


def _process(vid: uuid.UUID) -> str:
    with session_scope() as db:
        dsid = db.scalar(select(DatasetVersion.dataset_id).where(DatasetVersion.id == vid))
    if dsid is None:
        return "missing"
    with dataset_lock(dsid):
        return _process_locked(vid)


def _process_locked(vid: uuid.UUID) -> str:
    s = get_settings()
    storage = get_storage()
    t_start = time.perf_counter()
    with session_scope() as db:
        v = db.get(DatasetVersion, vid)
        ds = db.get(Dataset, v.dataset_id) if v is not None else None
        if v is None or ds is None:
            return "missing"
        org_id = str(v.org_id)
        prefix = f"{dataset_prefix(v.org_id, v.dataset_id)}/versions/{v.id}"
        prev = db.get(DatasetVersion, ds.current_version_id) if ds.current_version_id else None
        prev_data: dict[str, Any] | None = None
        if prev is not None:
            prev_data = {"staging_key": prev.staging_key, "base_schema": prev.base_schema, "schema": prev.schema,
                         "parquet_key": prev.parquet_key}
        up = db.get(Upload, v.upload_id) if v.upload_id else None
        info: dict[str, Any] = {"mode": v.mode, "selection": dict(v.selection or {}), "recipe": list(ds.recipe or []),
                "mapping": dict(v.column_mapping or {}), "staging_key": v.staging_key,
                "upload": {"key": up.storage_key, "kind": up.file_kind} if up else None, "name": ds.name}
    workdir = tempfile.mkdtemp(prefix="aidash-ver-")
    timings: dict[str, float] = {}
    try:
        staging_local = os.path.join(workdir, "staging.parquet")
        extraction: dict[str, Any] = {}
        if info["mode"] in ("recipe", "restore"):
            # derived versions reuse the immutable staging snapshot
            staging_key = info["staging_key"]
            from app.storage import parquet_path

            shutil.copyfile(parquet_path(staging_key), staging_local)
        else:
            assert info["upload"] is not None
            sel = info["selection"]
            with open_decrypted(info["upload"]["key"], org_id, EXT[info["upload"]["kind"]]) as raw:
                res = pipeline.build_staging(raw, info["upload"]["kind"], sel.get("sheets") or [None],
                                             sel.get("selection") or {}, staging_local, org_id, s.max_rows,
                                             s.max_columns, sel.get("csv"))
            timings.update(res.timings)
            extraction = res.extraction
            _set_progress(vid, 40)
            columns = res.columns
            if info["mapping"]:
                mapped = os.path.join(workdir, "mapped.parquet")
                columns = pipeline.rename_staging(staging_local, mapped, info["mapping"], org_id)
                os.replace(mapped, staging_local)
            # schema drift vs the active snapshot
            if prev_data and prev_data["base_schema"] and info["mode"] in ("append", "replace"):
                drift = detect_drift([c["source_name"] for c in prev_data["base_schema"]], columns)
                ignore_missing = bool((info["mapping"] or {}).get("__ignore_missing__"))
                if drift["missing"] and not ignore_missing:
                    with session_scope() as db:
                        v = db.get_one(DatasetVersion, vid)
                        v.status, v.drift, v.progress = "needs_mapping", drift, 40
                        ds = db.get_one(Dataset, v.dataset_id)
                        ds.status = "ready" if ds.current_version_id else "processing"
                        if v.upload_id:
                            up = db.get_one(Upload, v.upload_id)
                            up.status = "needs_mapping"
                    return "needs_mapping"
                with session_scope() as db:
                    db.get_one(DatasetVersion, vid).drift = drift if (drift["added"] or drift["missing"]) else None
            if info["mode"] == "append" and prev_data and prev_data["staging_key"]:
                from app.storage import parquet_path

                combined = os.path.join(workdir, "combined.parquet")
                pipeline.append_staging(parquet_path(prev_data["staging_key"]), staging_local, combined, org_id)
                os.replace(combined, staging_local)
            staging_key = f"{prefix}/staging.parquet"
        t1 = time.perf_counter()
        from app.engine.analytics.duck import execute, parquet_source

        cols = [r[0] for r in execute(f"DESCRIBE SELECT * FROM {parquet_source(staging_local, org_id)}", org_id=org_id).rows
                if r[0] != "__row"]
        nrows = execute(f"SELECT count(*) FROM {parquet_source(staging_local, org_id)}", org_id=org_id).rows[0][0]
        base_schema = pipeline.infer(staging_local, cols, org_id, nrows)
        if prev_data and prev_data["base_schema"]:
            # keep established types for known columns (stable dashboards across refreshes)
            known = {c["source_name"]: c for c in prev_data["base_schema"]}
            base_schema = [({**known[c["source_name"]]} if c["source_name"] in known else c) for c in base_schema]
        timings["infer_s"] = round(time.perf_counter() - t1, 3)
        _set_progress(vid, 60)
        recipe = _applicable_recipe(info["recipe"], base_schema)
        typed_local = os.path.join(workdir, "data.parquet")
        t2 = time.perf_counter()
        final_schema, row_count = pipeline.build_typed(staging_local, base_schema, recipe, typed_local, org_id)
        timings["transform_s"] = round(time.perf_counter() - t2, 3)
        _set_progress(vid, 80)
        t3 = time.perf_counter()
        prof = pipeline.profile(typed_local, staging_local, final_schema, org_id, extraction or None)
        timings["profile_s"] = round(time.perf_counter() - t3, 3)
        # publish files (version-scoped keys: a retry overwrites only its own objects)
        parquet_key = f"{prefix}/data.parquet"
        if info["mode"] not in ("recipe", "restore"):
            storage.put_file(staging_key, staging_local)
        storage.put_file(parquet_key, typed_local)
        timings["total_s"] = round(time.perf_counter() - t_start, 3)
        with session_scope() as db:
            v = db.scalars(select(DatasetVersion).where(DatasetVersion.id == vid).with_for_update()).one()
            ds = db.scalars(select(Dataset).where(Dataset.id == v.dataset_id).with_for_update()).one()
            v.staging_key, v.parquet_key = staging_key, parquet_key
            v.base_schema, v.schema, v.profile, v.recipe = base_schema, final_schema, prof, recipe
            v.row_count, v.column_count = row_count, len(final_schema)
            v.status, v.progress, v.completed_at, v.timings = "ready", 100, _now(), timings
            first = ds.current_version_id is None
            ds.current_version_id = v.id  # atomic activation of the new snapshot
            ds.status = "ready"
            ds.updated_at = _now()
            if v.upload_id:
                up = db.get(Upload, v.upload_id)
                if up is not None:
                    up.status, up.error = "completed", None
            if first and not db.scalar(select(Dashboard.id).where(Dashboard.dataset_id == ds.id)):
                create_auto_dashboard(db, ds, v)
            size_class = "large" if row_count > 50_000 else "standard"
            INGEST_LATENCY.labels(info["upload"]["kind"] if info["upload"] else v.mode, size_class).observe(timings["total_s"])
        enqueue("app.services.alerts.evaluate_dataset_job", str(vid), queue="default", job_id=f"alerts-{vid}")
        return "ready"
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def _applicable_recipe(recipe: list[dict[str, Any]], base_schema: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop steps that reference columns which no longer exist (recorded as skipped)."""
    from app.engine.ingest.cleaning import RecipeError, resolve

    kept: list[dict[str, Any]] = []
    for step in recipe:
        try:
            resolve(base_schema, kept + [step])
            kept.append(step)
        except RecipeError:
            kept.append({**step, "disabled": True, "skipped_reason": "column not present in this upload"})
    return kept


def detect_drift(old: list[str], new: list[str]) -> dict[str, Any]:
    old_set, new_set = set(old), set(new)
    missing = [c for c in old if c not in new_set]
    added = [c for c in new if c not in old_set]
    suggestions = {}
    pool = list(added)
    for m in missing:
        match = difflib.get_close_matches(m, pool, n=1, cutoff=0.5)
        if not match:
            low = {a.lower().replace("_", " ").strip(): a for a in pool}
            key = m.lower().replace("_", " ").strip()
            if key in low:
                match = [low[key]]
        if not match:
            # same position in the header row is a strong signal for a renamed column
            idx = old.index(m)
            if idx < len(new) and new[idx] in pool:
                match = [new[idx]]
        if match:
            suggestions[m] = match[0]
            pool.remove(match[0])
    return {"missing": missing, "added": added, "suggestions": suggestions, "detected_at": _now().isoformat()}


# ---------------------------------------------------------------- per-dataset serialization


def next_version_number(db: Session, dataset_id: uuid.UUID) -> int:
    """Allocate the next version number. The dataset row lock (held until commit) serializes
    concurrent uploads/restores into the same dataset, so numbers never collide."""
    db.execute(select(Dataset.id).where(Dataset.id == dataset_id).with_for_update())
    return (db.scalar(select(func.max(DatasetVersion.version_number)).where(DatasetVersion.dataset_id == dataset_id)) or 0) + 1


@contextmanager
def dataset_lock(dataset_id: uuid.UUID) -> Iterator[None]:
    """Cluster-wide mutex (Postgres advisory lock) so versions of one dataset are processed one at a
    time: an append must build on the snapshot activated by the previous one, never on a stale one."""
    from sqlalchemy import text

    from app.db import get_engine

    key = int.from_bytes(dataset_id.bytes[:8], "big", signed=True)
    with get_engine().connect() as conn:
        conn.execute(text("SELECT pg_advisory_lock(:k)"), {"k": key})
        conn.commit()
        try:
            yield
        finally:
            conn.execute(text("SELECT pg_advisory_unlock(:k)"), {"k": key})
            conn.commit()


# ---------------------------------------------------------------- derived versions


def new_derived_version(db: Session, ds: Dataset, *, mode: str, user_id: uuid.UUID | None, source: DatasetVersion,
                        note: str) -> DatasetVersion:
    vnum = next_version_number(db, ds.id)
    v = DatasetVersion(org_id=ds.org_id, dataset_id=ds.id, version_number=vnum, upload_id=None, mode=mode,
                       status="pending", selection=source.selection, staging_key=source.staging_key,
                       base_schema=source.base_schema, recipe=list(ds.recipe or []), created_by=user_id,
                       parent_version_id=ds.current_version_id, note=note[:300])
    db.add(v)
    db.flush()
    db.commit()
    enqueue_version(v)
    return v


# ---------------------------------------------------------------- auto dashboard


def create_auto_dashboard(db: Session, ds: Dataset, v: DatasetVersion) -> Dashboard:
    from app.engine.autodash.generator import detect_domain, generate_dashboard, suggested_calc_fields
    from app.engine.formula.engine import FormulaError, validate

    domain, _, _ = detect_domain(v.schema or [])
    current = db.scalars(select(CalculatedField).where(CalculatedField.dataset_id == ds.id)).all()
    existing = {c.name for c in current}
    created = [{"name": c.name, "expression": c.expression, "kind": c.kind, "format": c.format or {}}
               for c in current if c.auto_generated]
    for cf in suggested_calc_fields(v.schema or [], domain):
        if cf["name"] in existing:
            continue
        try:
            res = validate(cf["expression"], v.schema or [], [])
        except FormulaError:
            continue
        row = CalculatedField(org_id=ds.org_id, dataset_id=ds.id, name=cf["name"], expression=cf["expression"],
                              kind=res.kind, result_type=res.result_type, format=cf.get("format", {}), auto_generated=True)
        db.add(row)
        created.append({"name": row.name, "expression": row.expression, "kind": row.kind, "format": row.format})
    gen = generate_dashboard(v.schema or [], v.profile, ds.name, created)
    config = gen["config"]
    config["rationale"] = gen["rationale"]
    dash = Dashboard(org_id=ds.org_id, workspace_id=ds.workspace_id, dataset_id=ds.id, name=gen["name"][:300],
                     draft_config=config, published_config=config, has_unpublished_changes=False,
                     auto_generated=True, domain=gen["domain"], created_by=ds.created_by, published_at=_now(),
                     published_by=ds.created_by)
    db.add(dash)
    db.flush()
    return dash


# ---------------------------------------------------------------- orphaned-job recovery


INTERRUPTED = "Processing was interrupted before it finished (the background worker stopped). Use Retry to process it again."


def _job_alive(job_id: str) -> bool:
    from rq.exceptions import NoSuchJobError
    from rq.job import Job

    from app.infra import get_redis

    try:
        status = Job.fetch(job_id, connection=get_redis()).get_status(refresh=True)
    except NoSuchJobError:
        return False
    return str(getattr(status, "value", status)) in ("queued", "started", "deferred", "scheduled")


def reap_orphaned_jobs(min_age_s: int = 120) -> int:
    """Fail versions/exports whose background job no longer exists or died with its worker
    (e.g. OOM-kill, deploy). Without this they would show "processing" forever. RQ itself moves
    jobs of dead workers from the started to the failed registry; we reconcile the database."""
    from app.infra import QUEUES, get_queue
    from app.models import Export

    if not get_settings().rq_async:
        return 0
    for q in QUEUES:
        try:
            get_queue(q).started_job_registry.cleanup()
        except Exception:  # noqa: BLE001 - best effort
            pass
    cutoff = _now() - timedelta(seconds=min_age_s)
    reaped = 0
    with session_scope() as db:
        stale = db.scalars(select(DatasetVersion.id).where(DatasetVersion.status.in_(("pending", "processing")),
                                                            DatasetVersion.created_at < cutoff)).all()
        versions = [(v, db.get_one(DatasetVersion, v).attempts) for v in stale]
        exports = db.scalars(select(Export).where(Export.status.in_(("queued", "running")), Export.created_at < cutoff)).all()
        dead_exports = [e.id for e in exports if not _job_alive(f"export-{e.id}")]
        for eid in dead_exports:
            e = db.get_one(Export, eid)
            e.status, e.error = "failed", INTERRUPTED
            reaped += 1
    for vid, attempts in versions:
        # the job id carries the attempt count at enqueue time; processing (and RQ retries) bump it
        if not any(_job_alive(f"ingest-{vid}-{k}") for k in range(max(0, attempts - 3), attempts + 1)):
            log.warning("ingest_job_orphaned", version_id=str(vid))
            _fail(vid, INTERRUPTED, retryable=True)
            reaped += 1
    return reaped

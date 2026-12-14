"""Query service: builds dataset contexts for a snapshot, executes analytical queries with Redis
result caching (keys bound to the immutable snapshot id + calculated-field definitions)."""

from __future__ import annotations

import time
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.engine.analytics import query as q
from app.engine.analytics.duck import QueryError, QueryTimeout, parquet_source
from app.engine.autodash.insights import compute_insights
from app.infra import cache_get, cache_key, cache_set
from app.models import CalculatedField, Dataset, DatasetVersion
from app.observability import QUERY_LATENCY
from app.storage import parquet_path


class Snapshot:
    def __init__(self, ds: Dataset, version: DatasetVersion, calcs: list[CalculatedField]):
        self.ds = ds
        self.version = version
        self.calc_defs = [{"name": c.name, "expression": c.expression, "kind": c.kind, "format": c.format} for c in calcs]

    @property
    def calc_hash(self) -> str:
        return cache_key(self.calc_defs)

    def ctx(self) -> q.DatasetContext:
        if not self.version.parquet_key:
            raise HTTPException(status_code=409, detail="This dataset version has no data yet.")
        src = parquet_source(parquet_path(self.version.parquet_key), str(self.ds.org_id))
        return q.DatasetContext(source_sql=src, schema=self.version.schema or [], calc_fields=self.calc_defs,
                                org_id=str(self.ds.org_id))


def load_snapshot(db: Session, ds: Dataset | None, version_id: Any = None) -> Snapshot:
    if ds is None:
        raise HTTPException(status_code=404, detail="Dataset not found.")
    vid = version_id or ds.current_version_id
    if vid is None:
        raise HTTPException(status_code=409, detail="This dataset is still processing.")
    v = db.scalar(select(DatasetVersion).where(DatasetVersion.id == vid, DatasetVersion.dataset_id == ds.id,
                                               DatasetVersion.org_id == ds.org_id))
    if v is None or v.status != "ready":
        raise HTTPException(status_code=404, detail="Dataset version not found or not ready.")
    calcs = db.scalars(select(CalculatedField).where(CalculatedField.dataset_id == ds.id)).all()
    return Snapshot(ds, v, list(calcs))


def _run(kind: str, snap: Snapshot, payload: Any, fn) -> dict[str, Any]:
    key = cache_key(kind, str(snap.version.id), snap.calc_hash, payload)
    t0 = time.perf_counter()
    hit = cache_get(key)
    if hit is not None:
        QUERY_LATENCY.labels(kind, "true").observe(time.perf_counter() - t0)
        hit["cached"] = True
        return hit
    try:
        res = fn(snap.ctx())
    except q.SpecError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    except QueryTimeout as e:
        raise HTTPException(status_code=504, detail=str(e)) from e
    except QueryError as e:
        raise HTTPException(status_code=422, detail=f"Query failed: {e}") from e
    QUERY_LATENCY.labels(kind, "false").observe(time.perf_counter() - t0)
    res["cached"] = False
    res["version_id"] = str(snap.version.id)
    cache_set(key, res)
    return res


def run_widget_query(snap: Snapshot, widget_type: str, spec: dict[str, Any]) -> dict[str, Any]:
    if widget_type == "kpi":
        return _run("kpi", snap, spec, lambda ctx: q.run_kpi(ctx, spec))
    return _run("agg", snap, spec, lambda ctx: q.run_aggregate(ctx, spec))


def run_records(snap: Snapshot, filters: list | None, sort: list | None, limit: int, offset: int,
                columns: list[str] | None = None) -> dict[str, Any]:
    payload = {"f": filters, "s": sort, "l": limit, "o": offset, "c": columns}
    return _run("records", snap, payload, lambda ctx: q.run_records(ctx, filters, sort, limit, offset, columns))


def run_values(snap: Snapshot, field: str, search: str | None, filters: list | None, limit: int) -> dict[str, Any]:
    return _run("values", snap, [field, search, filters, limit], lambda ctx: q.field_values(ctx, field, search, filters, limit))


def run_range(snap: Snapshot, field: str) -> dict[str, Any]:
    return _run("range", snap, field, lambda ctx: q.field_range(ctx, field))


def run_insights(snap: Snapshot, filters: list | None) -> dict[str, Any]:
    return _run("insights", snap, filters,
                lambda ctx: {"insights": compute_insights(ctx, snap.version.profile, filters), "method": "statistical"})


def merge_filters(*groups: list | None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for g in groups:
        for f in g or []:
            if isinstance(f, dict) and f.get("field"):
                out.append(f)
    return out


def run_cached(kind: str, snap: Snapshot, payload: Any, fn) -> dict[str, Any]:
    """Run an engine computation over a snapshot with the shared result cache (key = kind + snapshot + calc
    fields + payload, so anything that changes the answer must be in ``payload``)."""
    return _run(kind, snap, payload, fn)

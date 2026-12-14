"""Data connections: configure REST API / database connectors, test them, list streams, import and keep in sync.

Admins manage connections (they hold credentials); editors import from connections that exist. Secrets are written
once and never returned: responses only say which secret fields are set.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.connectors import CONNECTORS, ConnectorError, catalog, get_connector
from app.deps import OrgCtx, admin, editor, get_owned
from app.infra import audit, rate_limit
from app.models import DataConnection, Dataset, Workspace
from app.services import connections as svc

router = APIRouter(prefix="/api/orgs/{org_id}", tags=["connections"])


def connection_out(c: DataConnection) -> dict[str, Any]:
    conn = CONNECTORS.get(c.connector)
    secret_names = [f.name for f in conn.fields if f.secret] if conn else []
    stored = svc.load_secrets(c) if c.secrets_encrypted else {}
    return {"id": str(c.id), "connector": c.connector, "label": conn.label if conn else c.connector, "name": c.name,
            "config": c.config, "secrets_set": [k for k in secret_names if stored.get(k)], "status": c.status,
            "last_error": c.last_error, "last_tested_at": c.last_tested_at.isoformat() if c.last_tested_at else None,
            "created_at": c.created_at.isoformat()}


def _split(connector: str, values: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    conn = get_connector(connector)
    known = {f.name: f for f in conn.fields}
    unknown = [k for k in values if k not in known]
    if unknown:
        raise HTTPException(status_code=422, detail=f"Unknown setting(s): {', '.join(unknown)}")
    config = {k: v for k, v in values.items() if not known[k].secret}
    secrets = {k: v for k, v in values.items() if known[k].secret}
    return config, secrets


@router.get("/connectors")
def list_connectors(ctx: OrgCtx = Depends(editor)) -> dict[str, Any]:
    return {"connectors": catalog()}


@router.get("/connections")
def list_connections(ctx: OrgCtx = Depends(editor)) -> dict[str, Any]:
    rows = ctx.db.scalars(select(DataConnection).where(DataConnection.org_id == ctx.org_id)
                          .order_by(DataConnection.created_at)).all()
    return {"connections": [connection_out(c) for c in rows]}


class ConnectionIn(BaseModel):
    connector: str = Field(max_length=40)
    name: str = Field(min_length=1, max_length=200)
    settings: dict[str, Any] = Field(default_factory=dict)


@router.post("/connections", status_code=201)
def create_connection(body: ConnectionIn, request: Request, ctx: OrgCtx = Depends(admin)) -> dict[str, Any]:
    try:
        config, secrets = _split(body.connector, body.settings)
        get_connector(body.connector).validate(config, secrets)
    except ConnectorError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    c = DataConnection(org_id=ctx.org_id, connector=body.connector, name=body.name.strip(), config=config,
                       secrets_encrypted=svc.dump_secrets(secrets), created_by=ctx.user.id)
    ctx.db.add(c)
    ctx.db.flush()
    audit(ctx.db, "connection.created", org_id=ctx.org_id, user=ctx.user, target_type="data_connection", target_id=c.id,
          details={"connector": c.connector}, request=request)
    return {"connection": connection_out(c)}


class ConnectionPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    settings: dict[str, Any] = Field(default_factory=dict)


@router.patch("/connections/{connection_id}")
def update_connection(connection_id: uuid.UUID, body: ConnectionPatch, request: Request,
                      ctx: OrgCtx = Depends(admin)) -> dict[str, Any]:
    c = get_owned(ctx.db, DataConnection, connection_id, ctx.org_id)
    try:
        config, secrets = _split(c.connector, body.settings)
        # blank secret fields keep the stored value
        merged_secrets = {**svc.load_secrets(c), **{k: v for k, v in secrets.items() if v not in (None, "")}}
        merged_config = {**(c.config or {}), **config}
        get_connector(c.connector).validate(merged_config, merged_secrets)
    except ConnectorError as e:
        raise HTTPException(status_code=422, detail=str(e)) from e
    if body.name:
        c.name = body.name.strip()
    c.config, c.secrets_encrypted = merged_config, svc.dump_secrets(merged_secrets)
    c.status, c.last_error = "untested", None
    audit(ctx.db, "connection.updated", org_id=ctx.org_id, user=ctx.user, target_type="data_connection", target_id=c.id,
          details={"changed": sorted(body.settings)}, request=request)
    return {"connection": connection_out(c)}


@router.delete("/connections/{connection_id}")
def delete_connection(connection_id: uuid.UUID, request: Request, ctx: OrgCtx = Depends(admin)) -> dict[str, bool]:
    c = get_owned(ctx.db, DataConnection, connection_id, ctx.org_id)
    for ds in ctx.db.scalars(select(Dataset).where(Dataset.org_id == ctx.org_id,
                                                   Dataset.sync["connection_id"].astext == str(c.id))).all():
        ds.sync = {**(ds.sync or {}), "enabled": False, "last_error": "The data connection was deleted."}
    audit(ctx.db, "connection.deleted", org_id=ctx.org_id, user=ctx.user, target_type="data_connection", target_id=c.id,
          details={"connector": c.connector}, request=request)
    ctx.db.delete(c)
    return {"ok": True}


@router.post("/connections/{connection_id}/test")
def test_connection(connection_id: uuid.UUID, request: Request, ctx: OrgCtx = Depends(editor)) -> dict[str, Any]:
    c = get_owned(ctx.db, DataConnection, connection_id, ctx.org_id)
    rate_limit(f"conn-test:{c.id}", 20)
    c.last_tested_at = datetime.now(UTC)
    try:
        result = get_connector(c.connector).test(c.config or {}, svc.load_secrets(c))
        c.status, c.last_error = "connected", None
    except ConnectorError as e:
        c.status, c.last_error = "error", str(e)[:500]
        result = {"ok": False, "message": str(e), "streams": []}
    audit(ctx.db, "connection.tested", org_id=ctx.org_id, user=ctx.user, target_type="data_connection", target_id=c.id,
          details={"ok": result["ok"]}, request=request)
    return {**result, "connection": connection_out(c)}


@router.get("/connections/{connection_id}/streams")
def list_streams(connection_id: uuid.UUID, ctx: OrgCtx = Depends(editor)) -> dict[str, Any]:
    c = get_owned(ctx.db, DataConnection, connection_id, ctx.org_id)
    rate_limit(f"conn-streams:{c.id}", 60)
    try:
        return {"streams": get_connector(c.connector).streams(c.config or {}, svc.load_secrets(c))}
    except ConnectorError as e:
        raise HTTPException(status_code=502, detail=str(e)) from e


class ImportIn(BaseModel):
    stream: str = Field(min_length=1, max_length=300)
    workspace_id: uuid.UUID
    sync: bool = False
    interval_minutes: int = Field(default=60, ge=svc.MIN_INTERVAL, le=svc.MAX_INTERVAL)
    mode: str = "replace"  # how scheduled refreshes update the dataset: replace | append (incremental)
    cursor_column: str | None = Field(default=None, max_length=200)
    target_dataset_id: uuid.UUID | None = None


@router.post("/connections/{connection_id}/import", status_code=201)
def import_stream(connection_id: uuid.UUID, body: ImportIn, request: Request, ctx: OrgCtx = Depends(editor)) -> dict[str, Any]:
    c = get_owned(ctx.db, DataConnection, connection_id, ctx.org_id)
    get_owned(ctx.db, Workspace, body.workspace_id, ctx.org_id)
    if body.target_dataset_id:
        get_owned(ctx.db, Dataset, body.target_dataset_id, ctx.org_id)
    if body.mode not in ("replace", "append"):
        raise HTTPException(status_code=422, detail="mode must be replace or append.")
    if body.mode == "append" and body.sync and not (body.cursor_column or (c.config or {}).get("cursor_field")):
        raise HTTPException(status_code=422, detail="Appending on a schedule needs a cursor column, or every refresh "
                                                    "would add the same rows again.")
    rate_limit(f"conn-import:{ctx.org_id}", 30)
    try:
        up, result = svc.extract_to_upload(ctx.db, c, stream=body.stream, workspace_id=body.workspace_id,
                                           user_id=ctx.user.id, cursor_column=body.cursor_column,
                                           target_dataset_id=body.target_dataset_id,
                                           target_mode="replace" if body.target_dataset_id else None)
    except ConnectorError as e:
        raise HTTPException(status_code=502, detail=str(e)) from e
    assert up is not None
    up.inspection = {**(up.inspection or {}), "external": {
        "connection_id": str(c.id), "stream": body.stream, "sync": body.sync, "interval_minutes": body.interval_minutes,
        "mode": body.mode, "cursor": result.get("cursor"), "cursor_column": body.cursor_column}}
    audit(ctx.db, "upload.imported", org_id=ctx.org_id, user=ctx.user, target_type="upload", target_id=up.id,
          details={"connector": c.connector, "rows": result["rows"]}, request=request)
    from app.api.datasets import upload_out

    return {"upload": upload_out(up, full=True), "rows": result["rows"], "columns": result["columns"]}

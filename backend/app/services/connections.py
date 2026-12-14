"""Running data connectors: extract a stream to CSV and hand it to the normal ingestion pipeline."""

from __future__ import annotations

import json
import os
import tempfile
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.connectors import ConnectorError, get_connector
from app.models import DataConnection, Dataset, Upload
from app.observability import log
from app.security.crypto import decrypt_secret, encrypt_secret
from app.services import ingestion

MIN_INTERVAL, MAX_INTERVAL = 15, 7 * 24 * 60


def load_secrets(c: DataConnection) -> dict[str, Any]:
    return json.loads(decrypt_secret(c.secrets_encrypted)) if c.secrets_encrypted else {}


def dump_secrets(secrets: dict[str, Any]) -> str | None:
    clean = {k: v for k, v in secrets.items() if v not in (None, "")}
    return encrypt_secret(json.dumps(clean)) if clean else None


def source_key(c: DataConnection) -> str:
    return f"conn:{c.connector}"[:30]


def extract_to_upload(db: Session, c: DataConnection, *, stream: str, workspace_id: uuid.UUID, user_id: uuid.UUID | None,
                      cursor: Any = None, cursor_column: str | None = None, target_dataset_id: uuid.UUID | None = None,
                      target_mode: str | None = None, auto_ingest: bool = False,
                      skip_if_empty: bool = False) -> tuple[Upload | None, dict[str, Any]]:
    conn = get_connector(c.connector)
    config = {**(c.config or {}), **({"cursor_column": cursor_column} if cursor_column else {})}
    fd, tmp = tempfile.mkstemp(suffix=".csv")
    os.close(fd)
    try:
        result = conn.extract(config, load_secrets(c), stream, tmp, cursor=cursor)
        if skip_if_empty and not result["rows"]:
            return None, result
        if not result["columns"]:
            raise ConnectorError("The source returned no rows.")
        safe = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in stream)[:120] or "data"
        with open(tmp, "rb") as fh:
            up = ingestion.receive_file(db, org_id=c.org_id, workspace_id=workspace_id, user_id=user_id,
                                        filename=f"{c.name[:60]} - {safe}.csv", stream=fh, source=source_key(c),
                                        target_dataset_id=target_dataset_id, target_mode=target_mode, auto_ingest=auto_ingest)
    finally:
        for p in (tmp, tmp + ".jsonl"):
            if os.path.exists(p):
                os.unlink(p)
    return up, result


def due(sync: dict[str, Any], now: datetime) -> bool:
    last = sync.get("last_attempt_at") or sync.get("last_synced_at")
    if not last:
        return True
    interval = max(MIN_INTERVAL, min(int(sync.get("interval_minutes") or 60), MAX_INTERVAL))
    return now - datetime.fromisoformat(last) >= timedelta(minutes=interval)


def sync_dataset(db: Session, ds: Dataset, now: datetime | None = None) -> bool:
    """Refresh one connection-backed dataset if it is due. Returns True if a new version was started."""
    now = now or datetime.now(UTC)
    sync = dict(ds.sync or {})
    if not sync.get("enabled") or not sync.get("connection_id") or not due(sync, now):
        return False
    sync["last_attempt_at"] = now.isoformat()
    started = False
    try:
        c = db.scalar(select(DataConnection).where(DataConnection.id == uuid.UUID(sync["connection_id"]),
                                                   DataConnection.org_id == ds.org_id))
        if c is None:
            raise ConnectorError("The data connection was deleted.")
        incremental = sync.get("mode") == "append" and bool(sync.get("cursor_column") or (c.config or {}).get("cursor_field"))
        up, result = extract_to_upload(db, c, stream=sync["stream"], workspace_id=ds.workspace_id, user_id=None,
                                       cursor=sync.get("cursor") if incremental else None,
                                       cursor_column=sync.get("cursor_column"), target_dataset_id=ds.id,
                                       target_mode=sync.get("mode", "replace"), auto_ingest=True,
                                       skip_if_empty=incremental)
        if result.get("cursor") is not None:
            sync["cursor"] = result["cursor"]
        sync.update({"last_synced_at": now.isoformat(), "last_rows": result["rows"], "last_error": None})
        started = up is not None
    except (ConnectorError, HTTPException, KeyError, ValueError) as e:
        sync["last_error"] = str(getattr(e, "detail", e))[:300]
        log.warning("connector_sync_failed", dataset_id=str(ds.id), error=sync["last_error"])
    ds.sync = sync
    db.commit()
    return started

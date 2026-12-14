"""Cloud storage integrations, dataset auto-sync and email-to-ingest webhooks."""

from __future__ import annotations

import hashlib
import hmac
import os
import tempfile
import time
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.datastructures import UploadFile as StarletteUploadFile

from app.config import get_settings
from app.db import get_db, session_scope
from app.deps import OrgCtx, admin, current_user, editor, get_owned
from app.infra import audit, client_ip, rate_limit
from app.models import Dataset, Integration, Membership, Role, User, Workspace
from app.observability import log
from app.security.crypto import hash_token, sign_payload, verify_payload
from app.services import ingestion
from app.services.integrations.providers import PROVIDERS, IntegrationError, dump_tokens, fresh_tokens

router = APIRouter(prefix="/api/orgs/{org_id}", tags=["integrations"])
callback_router = APIRouter(prefix="/api", tags=["integrations"])


def integration_out(i: Integration) -> dict[str, Any]:
    return {"id": str(i.id), "provider": i.provider, "label": PROVIDERS[i.provider].label if i.provider in PROVIDERS else i.provider,
            "account_email": i.account_email, "status": i.status, "error": i.error, "created_at": i.created_at.isoformat()}


@router.get("/integrations")
def list_integrations(ctx: OrgCtx = Depends(editor)) -> dict[str, Any]:
    s = get_settings()
    rows = ctx.db.scalars(select(Integration).where(Integration.org_id == ctx.org_id)).all()
    available = [{"provider": k, "label": p.label, "configured": p.configured()} for k, p in PROVIDERS.items()]
    available.append({"provider": "email", "label": "Email-to-ingest", "configured": bool(s.inbound_email_domain and s.inbound_email_secret)})
    return {"available": available, "connections": [integration_out(i) for i in rows]}


@router.get("/integrations/{provider}/connect")
def connect(provider: str, ctx: OrgCtx = Depends(admin)) -> dict[str, str]:
    p = PROVIDERS.get(provider)
    if p is None or not p.configured():
        raise HTTPException(status_code=409, detail="This integration is not configured on the server. See docs/DEPLOYMENT.md.")
    state = sign_payload({"org": str(ctx.org_id), "uid": str(ctx.user.id), "p": provider}, 600)
    return {"url": p.auth_url(state)}


@callback_router.get("/integrations/callback/{provider}")
def oauth_callback(provider: str, request: Request, code: str = "", state: str = "", error: str = "",
                   user: User = Depends(current_user), db: Session = Depends(get_db, scope="function")) -> RedirectResponse:
    s = get_settings()
    st = verify_payload(state)
    if not st or st.get("p") != provider or st.get("uid") != str(user.id) or error or not code:
        return RedirectResponse(f"{s.app_base_url}/app?integration_error=1", status_code=302)
    org_id = uuid.UUID(st["org"])
    m = db.scalar(select(Membership).where(Membership.org_id == org_id, Membership.user_id == user.id))
    if m is None or m.role != Role.admin:
        return RedirectResponse(f"{s.app_base_url}/app?integration_error=1", status_code=302)
    p = PROVIDERS[provider]
    try:
        tokens = p.exchange(code)
        email = p.account_email(tokens)
    except IntegrationError as e:
        log.warning("integration_exchange_failed", provider=provider, error=str(e))
        return RedirectResponse(f"{s.app_base_url}/app/{org_id}/settings?integration_error=1", status_code=302)
    i = Integration(org_id=org_id, provider=provider, account_email=email, tokens_encrypted=dump_tokens(tokens), created_by=user.id)
    db.add(i)
    audit(db, "integration.connected", org_id=org_id, user=user, target_type="integration", details={"provider": provider}, request=request)
    return RedirectResponse(f"{s.app_base_url}/app/{org_id}/upload?connected={provider}", status_code=302)


@router.delete("/integrations/{integration_id}")
def disconnect(integration_id: uuid.UUID, request: Request, ctx: OrgCtx = Depends(admin)) -> dict[str, bool]:
    i = get_owned(ctx.db, Integration, integration_id, ctx.org_id)
    ctx.db.delete(i)
    audit(ctx.db, "integration.disconnected", org_id=ctx.org_id, user=ctx.user, target_type="integration", target_id=i.id, request=request)
    return {"ok": True}


def _tokens(db: Session, i: Integration) -> dict[str, Any]:
    p = PROVIDERS[i.provider]
    try:
        tokens, new = fresh_tokens(p, i.tokens_encrypted)
    except IntegrationError as e:
        i.status, i.error = "error", str(e)
        db.commit()
        raise HTTPException(status_code=409, detail=str(e)) from e
    if new:
        i.tokens_encrypted = new
    return tokens


@router.get("/integrations/{integration_id}/files")
def list_files(integration_id: uuid.UUID, q: str | None = None, ctx: OrgCtx = Depends(editor)) -> dict[str, Any]:
    i = get_owned(ctx.db, Integration, integration_id, ctx.org_id)
    try:
        return {"files": PROVIDERS[i.provider].list_files(_tokens(ctx.db, i), q)}
    except IntegrationError as e:
        raise HTTPException(status_code=502, detail=str(e)) from e


class ImportIn(BaseModel):
    file_id: str = Field(max_length=500)
    workspace_id: uuid.UUID
    sync: bool = False
    target_dataset_id: uuid.UUID | None = None
    mode: str = "replace"


@router.post("/integrations/{integration_id}/import", status_code=201)
def import_file(integration_id: uuid.UUID, body: ImportIn, request: Request, ctx: OrgCtx = Depends(editor)) -> dict[str, Any]:
    i = get_owned(ctx.db, Integration, integration_id, ctx.org_id)
    get_owned(ctx.db, Workspace, body.workspace_id, ctx.org_id)
    p = PROVIDERS[i.provider]
    tokens = _tokens(ctx.db, i)
    fd, tmp = tempfile.mkstemp()
    os.close(fd)
    try:
        try:
            meta = p.file_meta(tokens, body.file_id)
            name = p.download(tokens, body.file_id, tmp)
        except IntegrationError as e:
            raise HTTPException(status_code=502, detail=str(e)) from e
        with open(tmp, "rb") as fh:
            up = ingestion.receive_file(ctx.db, org_id=ctx.org_id, workspace_id=body.workspace_id, user_id=ctx.user.id,
                                        filename=name, stream=fh, source=i.provider,
                                        target_dataset_id=body.target_dataset_id, target_mode=body.mode if body.target_dataset_id else None)
    finally:
        os.unlink(tmp)
    up.inspection = {**(up.inspection or {}), "external": {"integration_id": str(i.id), "file_id": body.file_id,
                                                         "name": meta.get("name"), "etag": meta.get("etag"), "sync": body.sync}}
    audit(ctx.db, "upload.imported", org_id=ctx.org_id, user=ctx.user, target_type="upload", target_id=up.id,
          details={"provider": i.provider}, request=request)
    from app.api.datasets import upload_out

    return {"upload": upload_out(up, full=True)}


class SyncIn(BaseModel):
    integration_id: uuid.UUID
    file_id: str = Field(max_length=500)
    file_name: str = Field(default="", max_length=400)
    enabled: bool = True
    mode: str = "replace"


@router.put("/datasets/{dataset_id}/sync")
def configure_sync(dataset_id: uuid.UUID, body: SyncIn, request: Request, ctx: OrgCtx = Depends(editor)) -> dict[str, Any]:
    ds = get_owned(ctx.db, Dataset, dataset_id, ctx.org_id)
    i = get_owned(ctx.db, Integration, body.integration_id, ctx.org_id)
    if body.mode not in ("replace", "append"):
        raise HTTPException(status_code=422, detail="Invalid mode")
    meta = PROVIDERS[i.provider].file_meta(_tokens(ctx.db, i), body.file_id)
    ds.sync = {"enabled": body.enabled, "integration_id": str(i.id), "provider": i.provider, "file_id": body.file_id,
               "file_name": meta.get("name") or body.file_name, "mode": body.mode, "etag": meta.get("etag"),
               "last_synced_at": datetime.now(UTC).isoformat(), "last_error": None}
    audit(ctx.db, "dataset.sync_configured", org_id=ctx.org_id, user=ctx.user, target_type="dataset", target_id=ds.id,
          details={"provider": i.provider, "enabled": body.enabled}, request=request)
    return {"sync": ds.sync}


@router.delete("/datasets/{dataset_id}/sync")
def disable_sync(dataset_id: uuid.UUID, ctx: OrgCtx = Depends(editor)) -> dict[str, bool]:
    ds = get_owned(ctx.db, Dataset, dataset_id, ctx.org_id)
    ds.sync = {**(ds.sync or {}), "enabled": False}
    return {"ok": True}


def sync_poll_job() -> int:
    """Poll connected source files; a changed file triggers an automatic refresh of the dataset."""
    changed = 0
    with session_scope() as db:
        rows = db.scalars(select(Dataset).where(Dataset.sync["enabled"].astext == "true")).all()
        for ds in rows:
            sync = dict(ds.sync or {})
            if sync.get("connection_id"):
                from app.services.connections import sync_dataset

                changed += int(sync_dataset(db, ds))
                continue
            try:
                i = db.scalar(select(Integration).where(Integration.id == uuid.UUID(sync["integration_id"]),
                                                        Integration.org_id == ds.org_id))
                if i is None:
                    raise IntegrationError("The integration was disconnected.")
                p = PROVIDERS[i.provider]
                tokens, new = fresh_tokens(p, i.tokens_encrypted)
                if new:
                    i.tokens_encrypted = new
                meta = p.file_meta(tokens, sync["file_id"])
                if meta.get("etag") and meta.get("etag") == sync.get("etag"):
                    continue
                fd, tmp = tempfile.mkstemp()
                os.close(fd)
                try:
                    name = p.download(tokens, sync["file_id"], tmp)
                    with open(tmp, "rb") as fh:
                        ingestion.receive_file(db, org_id=ds.org_id, workspace_id=ds.workspace_id, user_id=None, filename=name,
                                               stream=fh, source=i.provider, target_dataset_id=ds.id,
                                               target_mode=sync.get("mode", "replace"), auto_ingest=True)
                finally:
                    os.unlink(tmp)
                sync.update({"etag": meta.get("etag"), "last_synced_at": datetime.now(UTC).isoformat(), "last_error": None})
                changed += 1
            except (IntegrationError, HTTPException, KeyError, ValueError) as e:
                sync["last_error"] = str(getattr(e, "detail", e))[:300]
                log.warning("sync_failed", dataset_id=str(ds.id), error=sync["last_error"])
            ds.sync = sync
            db.commit()
    return changed


# ---------------------------------------------------------------- email-to-ingest


@callback_router.post("/inbound/email")
async def inbound_email(request: Request, secret: str = "", db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    """Inbound-parse webhook (Mailgun / SendGrid compatible multipart). The recipient address
    ``ingest+<token>@<INBOUND_EMAIL_DOMAIN>`` selects the dataset; spreadsheet attachments are
    ingested as a new snapshot using the dataset's saved sheet/header selection."""
    s = get_settings()
    if not s.inbound_email_domain or not s.inbound_email_secret:
        raise HTTPException(status_code=404, detail="Not found")
    if not hmac.compare_digest(secret, s.inbound_email_secret):
        raise HTTPException(status_code=403, detail="Forbidden")
    rate_limit(f"inbound:{client_ip(request)}", 60)
    form = await request.form()
    if s.mailgun_signing_key and form.get("signature"):
        ts, tok, sig = str(form.get("timestamp", "")), str(form.get("token", "")), str(form.get("signature", ""))
        expected = hmac.new(s.mailgun_signing_key.encode(), (ts + tok).encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, sig) or abs(time.time() - int(ts or 0)) > 900:
            raise HTTPException(status_code=403, detail="Invalid signature")
    recipients = " ".join(str(form.get(k, "")) for k in ("recipient", "to", "envelope"))
    import re

    m = re.search(r"ingest\+([a-z0-9]{8,64})@", recipients.lower())
    if not m:
        return {"accepted": 0, "reason": "no ingest address"}
    ds = db.scalar(select(Dataset).where(Dataset.inbound_token_hash == hash_token(m.group(1))))
    if ds is None:
        return {"accepted": 0, "reason": "unknown address"}
    accepted = 0
    for _key, val in form.multi_items():
        if isinstance(val, StarletteUploadFile) and val.filename and val.filename.lower().endswith((".xlsx", ".xls", ".csv")):
            try:
                ingestion.receive_file(db, org_id=ds.org_id, workspace_id=ds.workspace_id, user_id=None, filename=val.filename,
                                       stream=val.file, source="email", target_dataset_id=ds.id, target_mode=ds.inbound_mode,
                                       auto_ingest=True)
                accepted += 1
            except HTTPException as e:
                log.warning("inbound_attachment_rejected", dataset_id=str(ds.id), reason=e.detail)
    audit(db, "dataset.email_ingest", org_id=ds.org_id, target_type="dataset", target_id=ds.id, details={"files": accepted}, request=request)
    return {"accepted": accepted}

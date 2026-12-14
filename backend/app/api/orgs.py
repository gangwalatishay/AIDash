from __future__ import annotations

import re
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.deps import OrgCtx, admin, current_user, get_owned, verified_user, viewer
from app.infra import audit, rate_limit
from app.models import AuditLog, Invitation, Membership, Organization, Role, User, Workspace
from app.security.crypto import hash_token, new_token
from app.services.lifecycle import delete_org_data
from app.services.notify import email_layout, queue_email

router = APIRouter(prefix="/api", tags=["organizations"])


class OrgIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    workspace_name: str = Field(default="General", max_length=200)


class OrgPatch(BaseModel):
    name: str | None = Field(default=None, max_length=200)
    settings: dict[str, Any] | None = None


class WorkspaceIn(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)


class InviteIn(BaseModel):
    email: EmailStr
    role: Role = Role.viewer


class RoleIn(BaseModel):
    role: Role


ALLOWED_SETTINGS = {"currency", "timezone", "date_format", "brand_color", "logo_url", "default_role",
                    "data_residency", "allow_public_sharing", "require_share_passwords", "ai_narrative", "ai_analyst"}


def org_out(o: Organization, role: Role | None = None) -> dict[str, Any]:
    return {"id": str(o.id), "name": o.name, "slug": o.slug, "settings": o.settings or {}, "plan": o.plan,
            "created_at": o.created_at.isoformat(), **({"role": role.value} if role else {})}


def _slug(db: Session, name: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:50] or "org"
    slug = base
    while db.scalar(select(Organization.id).where(Organization.slug == slug)):
        slug = f"{base}-{secrets.token_hex(3)}"
    return slug


@router.post("/orgs", status_code=201)
def create_org(body: OrgIn, request: Request, user: User = Depends(verified_user), db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    rate_limit(f"org-create:{user.id}", 10, 3600)
    org = Organization(name=body.name.strip(), slug=_slug(db, body.name), created_by=user.id,
                       settings={"currency": "USD", "timezone": "UTC", "allow_public_sharing": True})
    db.add(org)
    db.flush()
    db.add(Membership(org_id=org.id, user_id=user.id, role=Role.admin))
    ws = Workspace(org_id=org.id, name=body.workspace_name.strip() or "General")
    db.add(ws)
    audit(db, "org.created", org_id=org.id, user=user, target_type="org", target_id=org.id, request=request)
    db.flush()
    return {"organization": org_out(org, Role.admin), "workspace": ws_out(ws)}


@router.get("/orgs/{org_id}")
def get_org(ctx: OrgCtx = Depends(viewer)) -> dict[str, Any]:
    db = ctx.db
    workspaces = db.scalars(select(Workspace).where(Workspace.org_id == ctx.org_id).order_by(Workspace.created_at)).all()
    s = get_settings()
    caps = {"email": s.smtp_configured, "ai_narrative": bool(s.anthropic_api_key), "ai_analyst": bool(s.anthropic_api_key),
            "inbound_email": bool(s.inbound_email_domain and s.inbound_email_secret),
            "malware_scan": bool(s.clamav_host), "max_upload_mb": s.max_upload_mb}
    return {"organization": org_out(ctx.org, ctx.role), "workspaces": [ws_out(w) for w in workspaces], "capabilities": caps}


@router.patch("/orgs/{org_id}")
def update_org(body: OrgPatch, request: Request, ctx: OrgCtx = Depends(admin)) -> dict[str, Any]:
    if body.name:
        ctx.org.name = body.name.strip()
    if body.settings is not None:
        bad = set(body.settings) - ALLOWED_SETTINGS
        if bad:
            raise HTTPException(status_code=422, detail=f"Unknown settings: {', '.join(sorted(bad))}")
        ctx.org.settings = {**(ctx.org.settings or {}), **body.settings}
    audit(ctx.db, "org.updated", org_id=ctx.org_id, user=ctx.user, target_type="org", target_id=ctx.org_id,
          details={"fields": [k for k, v in body.model_dump().items() if v is not None]}, request=request)
    return {"organization": org_out(ctx.org, ctx.role)}


@router.delete("/orgs/{org_id}")
def delete_org(request: Request, confirm: str = "", ctx: OrgCtx = Depends(admin)) -> dict[str, bool]:
    if confirm != ctx.org.slug:
        raise HTTPException(status_code=400, detail="Pass ?confirm=<organization slug> to confirm permanent deletion.")
    audit(ctx.db, "org.deleted", org_id=ctx.org_id, user=ctx.user, target_type="org", target_id=ctx.org_id, request=request)
    delete_org_data(ctx.db, ctx.org_id)
    return {"ok": True}


# ---------------------------------------------------------------- workspaces


def ws_out(w: Workspace) -> dict[str, Any]:
    return {"id": str(w.id), "name": w.name, "description": w.description, "created_at": w.created_at.isoformat()}


@router.get("/orgs/{org_id}/workspaces")
def list_workspaces(ctx: OrgCtx = Depends(viewer)) -> dict[str, Any]:
    rows = ctx.db.scalars(select(Workspace).where(Workspace.org_id == ctx.org_id).order_by(Workspace.created_at)).all()
    return {"workspaces": [ws_out(w) for w in rows]}


@router.post("/orgs/{org_id}/workspaces", status_code=201)
def create_workspace(body: WorkspaceIn, request: Request, ctx: OrgCtx = Depends(admin)) -> dict[str, Any]:
    w = Workspace(org_id=ctx.org_id, name=body.name.strip(), description=body.description)
    ctx.db.add(w)
    ctx.db.flush()
    audit(ctx.db, "workspace.created", org_id=ctx.org_id, user=ctx.user, target_type="workspace", target_id=w.id, request=request)
    return {"workspace": ws_out(w)}


@router.patch("/orgs/{org_id}/workspaces/{workspace_id}")
def update_workspace(workspace_id: uuid.UUID, body: WorkspaceIn, ctx: OrgCtx = Depends(admin)) -> dict[str, Any]:
    w = get_owned(ctx.db, Workspace, workspace_id, ctx.org_id)
    w.name, w.description = body.name.strip(), body.description
    return {"workspace": ws_out(w)}


@router.delete("/orgs/{org_id}/workspaces/{workspace_id}")
def delete_workspace(workspace_id: uuid.UUID, request: Request, ctx: OrgCtx = Depends(admin)) -> dict[str, bool]:
    w = get_owned(ctx.db, Workspace, workspace_id, ctx.org_id)
    count = ctx.db.scalar(select(func.count()).select_from(Workspace).where(Workspace.org_id == ctx.org_id)) or 0
    if count <= 1:
        raise HTTPException(status_code=409, detail="An organization needs at least one workspace.")
    from app.models import Dataset
    from app.services.lifecycle import delete_dataset_files

    for ds in ctx.db.scalars(select(Dataset).where(Dataset.workspace_id == w.id)).all():
        delete_dataset_files(ctx.org_id, ds.id)
    ctx.db.delete(w)
    audit(ctx.db, "workspace.deleted", org_id=ctx.org_id, user=ctx.user, target_type="workspace", target_id=w.id, request=request)
    return {"ok": True}


# ---------------------------------------------------------------- members


@router.get("/orgs/{org_id}/members")
def list_members(ctx: OrgCtx = Depends(viewer)) -> dict[str, Any]:
    rows = ctx.db.scalars(select(Membership).where(Membership.org_id == ctx.org_id).order_by(Membership.created_at)).all()
    members = [{"id": str(m.id), "user_id": str(m.user_id), "email": m.user.email, "name": m.user.name,
                "role": m.role.value, "joined_at": m.created_at.isoformat(),
                "is_you": m.user_id == ctx.user.id} for m in rows]
    invites = []
    if ctx.can(Role.admin):
        inv = ctx.db.scalars(select(Invitation).where(Invitation.org_id == ctx.org_id, Invitation.accepted_at.is_(None),
                                                      Invitation.revoked_at.is_(None), Invitation.expires_at > datetime.now(UTC))
                             .order_by(Invitation.created_at.desc())).all()
        invites = [{"id": str(i.id), "email": i.email, "role": i.role.value, "created_at": i.created_at.isoformat(),
                    "expires_at": i.expires_at.isoformat()} for i in inv]
    return {"members": members, "invitations": invites, "your_role": ctx.role.value}


def _admin_count(db: Session, org_id: uuid.UUID) -> int:
    return db.scalar(select(func.count()).select_from(Membership).where(Membership.org_id == org_id, Membership.role == Role.admin)) or 0


@router.patch("/orgs/{org_id}/members/{member_id}")
def change_role(member_id: uuid.UUID, body: RoleIn, request: Request, ctx: OrgCtx = Depends(admin)) -> dict[str, Any]:
    m = get_owned(ctx.db, Membership, member_id, ctx.org_id)
    if m.role == Role.admin and body.role != Role.admin and _admin_count(ctx.db, ctx.org_id) <= 1:
        raise HTTPException(status_code=409, detail="The organization must keep at least one admin.")
    old = m.role
    m.role = body.role
    audit(ctx.db, "member.role_changed", org_id=ctx.org_id, user=ctx.user, target_type="user", target_id=m.user_id,
          details={"from": old.value, "to": body.role.value}, request=request)
    return {"ok": True, "role": m.role.value}


@router.delete("/orgs/{org_id}/members/{member_id}")
def remove_member(member_id: uuid.UUID, request: Request, ctx: OrgCtx = Depends(viewer)) -> dict[str, bool]:
    m = get_owned(ctx.db, Membership, member_id, ctx.org_id)
    leaving_self = m.user_id == ctx.user.id
    if not leaving_self and not ctx.can(Role.admin):
        raise HTTPException(status_code=403, detail="This action requires the admin role.")
    if m.role == Role.admin and _admin_count(ctx.db, ctx.org_id) <= 1:
        raise HTTPException(status_code=409, detail="The organization must keep at least one admin.")
    ctx.db.delete(m)
    audit(ctx.db, "member.removed" if not leaving_self else "member.left", org_id=ctx.org_id, user=ctx.user,
          target_type="user", target_id=m.user_id, request=request)
    return {"ok": True}


# ---------------------------------------------------------------- invitations


@router.post("/orgs/{org_id}/invitations", status_code=201)
def invite(body: InviteIn, request: Request, ctx: OrgCtx = Depends(admin)) -> dict[str, Any]:
    rate_limit(f"invite:{ctx.org_id}", 50, 3600)
    email = body.email.lower().strip()
    existing = ctx.db.scalar(select(Membership).join(User, User.id == Membership.user_id)
                             .where(Membership.org_id == ctx.org_id, func.lower(User.email) == email))
    if existing:
        raise HTTPException(status_code=409, detail="This person is already a member.")
    token = new_token(32)
    inv = Invitation(org_id=ctx.org_id, email=email, role=body.role, token_hash=hash_token(token), invited_by=ctx.user.id,
                     expires_at=datetime.now(UTC) + timedelta(days=7))
    ctx.db.add(inv)
    ctx.db.flush()
    url = f"{get_settings().app_base_url}/invite?token={token}"
    d = queue_email(ctx.db, to=email, subject=f"{ctx.user.name or ctx.user.email} invited you to {ctx.org.name} on AIDash",
                    kind="invitation", org_id=ctx.org_id, ref_id=inv.id,
                    text=f"You have been invited to join {ctx.org.name} as {body.role.value}.\nAccept: {url}\nThe invitation expires in 7 days.",
                    html=email_layout(f"Join {ctx.org.name}", f"<p>You have been invited to join <b>{ctx.org.name}</b> as <b>{body.role.value}</b>.</p>", url, "Accept invitation"))
    audit(ctx.db, "member.invited", org_id=ctx.org_id, user=ctx.user, target_type="invitation", target_id=inv.id,
          details={"role": body.role.value}, request=request)
    # The accept link is returned to the admin so it can be shared directly when email is not configured.
    return {"invitation": {"id": str(inv.id), "email": email, "role": body.role.value, "expires_at": inv.expires_at.isoformat()},
            "accept_url": url, "email_status": d.status}


@router.delete("/orgs/{org_id}/invitations/{invitation_id}")
def revoke_invite(invitation_id: uuid.UUID, request: Request, ctx: OrgCtx = Depends(admin)) -> dict[str, bool]:
    inv = get_owned(ctx.db, Invitation, invitation_id, ctx.org_id)
    inv.revoked_at = datetime.now(UTC)
    audit(ctx.db, "member.invite_revoked", org_id=ctx.org_id, user=ctx.user, target_type="invitation", target_id=inv.id, request=request)
    return {"ok": True}


def _find_invite(db: Session, token: str) -> Invitation:
    inv = db.scalar(select(Invitation).where(Invitation.token_hash == hash_token(token)))
    if not inv or inv.revoked_at or inv.accepted_at or inv.expires_at < datetime.now(UTC):
        raise HTTPException(status_code=404, detail="This invitation is invalid or has expired.")
    return inv


@router.get("/invitations/{token}")
def preview_invite(token: str, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    rate_limit(f"invite-preview:{request.client.host if request.client else ''}", 30)
    inv = _find_invite(db, token)
    org = db.get(Organization, inv.org_id)
    return {"organization": {"name": org.name if org else ""}, "email": inv.email, "role": inv.role.value}


@router.post("/invitations/{token}/accept")
def accept_invite(token: str, request: Request, user: User = Depends(current_user), db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    inv = _find_invite(db, token)
    if inv.email.lower() != user.email.lower():
        raise HTTPException(status_code=403, detail=f"This invitation was sent to {inv.email}. Sign in with that account to accept it.")
    existing = db.scalar(select(Membership).where(Membership.org_id == inv.org_id, Membership.user_id == user.id))
    if not existing:
        db.add(Membership(org_id=inv.org_id, user_id=user.id, role=inv.role))
    inv.accepted_at = datetime.now(UTC)
    if not user.email_verified_at:
        user.email_verified_at = datetime.now(UTC)  # the invite link proves mailbox control
    audit(db, "member.joined", org_id=inv.org_id, user=user, target_type="user", target_id=user.id,
          details={"role": inv.role.value}, request=request)
    return {"org_id": str(inv.org_id), "role": inv.role.value}


# ---------------------------------------------------------------- audit log


@router.get("/orgs/{org_id}/audit-logs")
def audit_logs(ctx: OrgCtx = Depends(admin), limit: int = 100, before: int | None = None, action: str | None = None) -> dict[str, Any]:
    q = select(AuditLog).where(AuditLog.org_id == ctx.org_id)
    if before:
        q = q.where(AuditLog.id < before)
    if action:
        q = q.where(AuditLog.action.startswith(action))
    rows = ctx.db.scalars(q.order_by(AuditLog.id.desc()).limit(max(1, min(limit, 500)))).all()
    return {"items": [{"id": r.id, "action": r.action, "actor": r.actor_email, "target_type": r.target_type,
                       "target_id": r.target_id, "details": r.details, "ip": r.ip, "created_at": r.created_at.isoformat()}
                      for r in rows]}


"""Authentication, CSRF and role-based authorization dependencies.

Every tenant route is mounted under ``/api/orgs/{org_id}/...`` and depends on ``require_role``,
which verifies membership of the current user in that org. Resources are then always loaded with
``org_id`` in the WHERE clause (see ``get_owned``), which prevents IDOR across tenants."""

from __future__ import annotations

import hmac
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import Depends, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.infra import client_ip
from app.models import ROLE_RANK, Membership, Organization, Role, User, UserSession
from app.security.crypto import hash_token, new_token

SESSION_COOKIE = "aidash_session"
CSRF_COOKIE = "aidash_csrf"
CSRF_HEADER = "x-csrf-token"
UNSAFE = {"POST", "PUT", "PATCH", "DELETE"}



def create_session(db: Session, user: User, request: Request, response: Response) -> None:
    s = get_settings()
    token = new_token(32)
    db.add(UserSession(
        token_hash=hash_token(token), user_id=user.id,
        expires_at=datetime.now(UTC) + timedelta(hours=s.session_ttl_hours),
        ip=client_ip(request), user_agent=(request.headers.get("user-agent") or "")[:400],
    ))
    user.last_login_at = datetime.now(UTC)
    set_session_cookies(response, token)


def set_session_cookies(response: Response, token: str) -> None:
    s = get_settings()
    max_age = s.session_ttl_hours * 3600
    response.set_cookie(SESSION_COOKIE, token, max_age=max_age, httponly=True, secure=s.cookie_secure,
                        samesite="lax", domain=s.cookie_domain, path="/")
    response.set_cookie(CSRF_COOKIE, new_token(24), max_age=max_age, httponly=False, secure=s.cookie_secure,
                        samesite="lax", domain=s.cookie_domain, path="/")


def clear_session_cookies(response: Response) -> None:
    s = get_settings()
    response.delete_cookie(SESSION_COOKIE, domain=s.cookie_domain, path="/")
    response.delete_cookie(CSRF_COOKIE, domain=s.cookie_domain, path="/")


def check_csrf(request: Request) -> None:
    if request.method not in UNSAFE:
        return
    cookie = request.cookies.get(CSRF_COOKIE)
    header = request.headers.get(CSRF_HEADER)
    if not cookie or not header or not hmac.compare_digest(cookie, header):
        raise HTTPException(status_code=403, detail="CSRF validation failed. Refresh the page and try again.")
    if not origin_allowed(request):
        raise HTTPException(status_code=403, detail="Cross-origin request rejected.")


_LOOPBACK = ("localhost", "127.0.0.1", "[::1]")


def _loopback_alias(origin: str) -> str:
    for host in _LOOPBACK:
        for scheme in ("http://", "https://"):
            if origin.startswith(scheme + host):
                return scheme + "localhost" + origin[len(scheme + host):]
    return origin


def origin_allowed(request: Request) -> bool:
    """Browsers send Origin on unsafe requests. Accept it when it is the API's own origin (same-origin), a configured
    app/API/CORS origin, or — in development only — the same thing spelled with another loopback name."""
    origin = (request.headers.get("origin") or "").rstrip("/")
    if not origin:
        return True
    s = get_settings()
    allowed = {o.rstrip("/") for o in s.cors_origins} | {s.app_base_url.rstrip("/"), s.api_base_url.rstrip("/")}
    host = request.headers.get("host")
    if host:
        allowed.add(f"{request.url.scheme}://{host}")
    if origin in allowed:
        return True
    if s.env != "production":
        return _loopback_alias(origin) in {_loopback_alias(o) for o in allowed}
    return False


def _session_user(request: Request, db: Session) -> tuple[User, UserSession] | None:
    token = request.cookies.get(SESSION_COOKIE)
    if not token:
        return None
    sess = db.scalar(select(UserSession).where(UserSession.token_hash == hash_token(token)))
    now = datetime.now(UTC)
    if not sess or sess.revoked_at is not None or sess.expires_at < now:
        return None
    user = db.get(User, sess.user_id)
    if not user or not user.is_active:
        return None
    if (now - sess.last_seen_at) > timedelta(minutes=5):
        sess.last_seen_at = now
    return user, sess


def current_user(request: Request, db: Session = Depends(get_db, scope="function")) -> User:
    found = _session_user(request, db)
    if not found:
        raise HTTPException(status_code=401, detail="Not authenticated")
    check_csrf(request)
    request.state.user = found[0]
    request.state.session = found[1]
    return found[0]


def optional_user(request: Request, db: Session = Depends(get_db, scope="function")) -> User | None:
    found = _session_user(request, db)
    return found[0] if found else None


def verified_user(user: User = Depends(current_user)) -> User:
    if get_settings().require_email_verification and not user.email_verified_at:
        raise HTTPException(status_code=403, detail="Please verify your email address first.")
    return user


@dataclass
class OrgCtx:
    org: Organization
    user: User
    role: Role
    db: Session

    @property
    def org_id(self) -> uuid.UUID:
        return self.org.id

    def can(self, role: Role) -> bool:
        return ROLE_RANK[self.role] >= ROLE_RANK[role]


def require_role(min_role: Role):
    def dep(org_id: uuid.UUID, user: User = Depends(verified_user), db: Session = Depends(get_db, scope="function")) -> OrgCtx:
        m = db.scalar(select(Membership).where(Membership.org_id == org_id, Membership.user_id == user.id))
        if m is None:
            # 404 (not 403) so org ids cannot be probed for existence
            raise HTTPException(status_code=404, detail="Not found")
        if ROLE_RANK[m.role] < ROLE_RANK[min_role]:
            raise HTTPException(status_code=403, detail=f"This action requires the {min_role.value} role.")
        org = db.get(Organization, org_id)
        if org is None:
            raise HTTPException(status_code=404, detail="Not found")
        return OrgCtx(org=org, user=user, role=m.role, db=db)

    return dep


viewer = require_role(Role.viewer)
editor = require_role(Role.editor)
admin = require_role(Role.admin)


def get_owned[M](db: Session, model: type[M], obj_id: Any, org_id: uuid.UUID, **extra: Any) -> M:
    """Load a tenant-owned row by id *and* org_id; 404 otherwise (IDOR protection)."""
    try:
        oid = uuid.UUID(str(obj_id))
    except ValueError as e:
        raise HTTPException(status_code=404, detail="Not found") from e
    stmt = select(model).where(model.id == oid, model.org_id == org_id)  # type: ignore[attr-defined]
    for k, v in extra.items():
        stmt = stmt.where(getattr(model, k) == v)
    obj = db.scalar(stmt)
    if obj is None:
        raise HTTPException(status_code=404, detail="Not found")
    return obj

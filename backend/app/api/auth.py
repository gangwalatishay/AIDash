from __future__ import annotations

import base64
import hashlib
import secrets
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.deps import (
    clear_session_cookies,
    create_session,
    current_user,
    origin_allowed,
)
from app.infra import audit, client_ip, rate_limit
from app.models import Membership, OAuthAccount, Organization, Role, User, UserSession, UserToken
from app.security import totp
from app.security.crypto import (
    decrypt_secret,
    encrypt_secret,
    hash_token,
    new_token,
    sign_payload,
    verify_payload,
)
from app.security.passwords import hash_password, password_problems, verify_password
from app.services.notify import email_layout, queue_email

router = APIRouter(prefix="/api/auth", tags=["auth"])


class RegisterIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=256)
    name: str = Field(default="", max_length=200)


class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(max_length=256)


class TokenIn(BaseModel):
    token: str = Field(max_length=200)


class ResetIn(BaseModel):
    token: str = Field(max_length=200)
    password: str = Field(max_length=256)


class EmailIn(BaseModel):
    email: EmailStr


class ProfileIn(BaseModel):
    name: str | None = Field(default=None, max_length=200)
    preferences: dict[str, Any] | None = None


class ChangePasswordIn(BaseModel):
    current_password: str = Field(default="", max_length=256)
    new_password: str = Field(max_length=256)


def user_out(u: User) -> dict[str, Any]:
    return {"id": str(u.id), "email": u.email, "name": u.name, "email_verified": u.email_verified_at is not None,
            "created_at": u.created_at.isoformat(), "has_password": u.password_hash is not None,
            "mfa_enabled": u.mfa_enabled_at is not None, "preferences": u.preferences or {}}


def _origin_guard(request: Request) -> None:
    if not origin_allowed(request):
        raise HTTPException(status_code=403, detail="Cross-origin request rejected.")


def _issue_token(db: Session, user: User, purpose: str, ttl: timedelta) -> str:
    token = new_token(32)
    db.add(UserToken(user_id=user.id, purpose=purpose, token_hash=hash_token(token),
                     expires_at=datetime.now(UTC) + ttl))
    return token


def _consume_token(db: Session, token: str, purpose: str) -> User:
    t = db.scalar(select(UserToken).where(UserToken.token_hash == hash_token(token), UserToken.purpose == purpose))
    if not t or t.used_at is not None or t.expires_at < datetime.now(UTC):
        raise HTTPException(status_code=400, detail="This link is invalid or has expired.")
    t.used_at = datetime.now(UTC)
    user = db.get(User, t.user_id)
    if not user:
        raise HTTPException(status_code=400, detail="This link is invalid or has expired.")
    return user


def send_verification(db: Session, user: User) -> None:
    token = _issue_token(db, user, "verify_email", timedelta(days=3))
    url = f"{get_settings().app_base_url}/verify-email?token={token}"
    queue_email(db, to=user.email, subject="Verify your AIDash email", kind="verify_email", ref_id=user.id,
                text=f"Confirm your email address by opening this link:\n{url}\n\nThe link expires in 3 days.",
                html=email_layout("Confirm your email", "<p>Confirm your email address to finish setting up AIDash.</p>", url, "Verify email"))


@router.post("/register", status_code=201)
def register(body: RegisterIn, request: Request, response: Response, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    _origin_guard(request)
    rate_limit(f"register:{client_ip(request)}", get_settings().rate_limit_auth_per_min)
    email = body.email.lower().strip()
    problems = password_problems(body.password, email)
    if problems:
        raise HTTPException(status_code=422, detail=" ".join(problems))
    if db.scalar(select(User).where(func.lower(User.email) == email)):
        raise HTTPException(status_code=409, detail="An account with this email already exists. Try signing in.")
    user = User(email=email, name=body.name.strip() or email.split("@")[0], password_hash=hash_password(body.password))
    db.add(user)
    db.flush()
    send_verification(db, user)
    create_session(db, user, request, response)
    audit(db, "user.register", user=user, target_type="user", target_id=user.id, request=request)
    return {"user": user_out(user)}


@router.post("/login")
def login(body: LoginIn, request: Request, response: Response, db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    _origin_guard(request)
    email = body.email.lower().strip()
    s = get_settings()
    rate_limit(f"login:{client_ip(request)}", s.rate_limit_auth_per_min)
    rate_limit(f"login-email:{hashlib.sha256(email.encode()).hexdigest()[:16]}", 10, 300)
    user = db.scalar(select(User).where(func.lower(User.email) == email))
    if not user or not verify_password(user.password_hash, body.password) or not user.is_active:
        audit(db, "user.login_failed", details={"email_hash": hashlib.sha256(email.encode()).hexdigest()[:16]},
              request=request, durable=True)
        raise HTTPException(status_code=401, detail="Incorrect email or password.")
    if s.require_email_verification and not user.email_verified_at:
        raise HTTPException(status_code=403, detail="Please verify your email address before signing in.")
    if user.mfa_enabled_at is not None:
        # password is right but a second factor is required: no session yet, only a 5-minute challenge
        challenge = sign_payload({"p": "mfa-login", "uid": str(user.id)}, 300)
        return {"mfa_required": True, "mfa_token": challenge}
    create_session(db, user, request, response)
    audit(db, "user.login", user=user, target_type="user", target_id=user.id, request=request)
    return {"user": user_out(user)}


class MfaLoginIn(BaseModel):
    mfa_token: str = Field(max_length=1000)
    code: str | None = Field(default=None, max_length=20)
    recovery_code: str | None = Field(default=None, max_length=40)


def _check_second_factor(db: Session, user: User, code: str | None, recovery_code: str | None) -> str | None:
    """Verify a TOTP code (with replay protection) or consume a recovery code. Returns the method used."""
    if code and user.mfa_secret_encrypted:
        step = totp.verify(decrypt_secret(user.mfa_secret_encrypted), code, user.mfa_last_step)
        if step is not None:
            user.mfa_last_step = step
            return "totp"
    if recovery_code:
        h = hash_token(recovery_code.strip().lower())
        remaining = list(user.mfa_recovery_hashes or [])
        if h in remaining:
            remaining.remove(h)
            user.mfa_recovery_hashes = remaining
            return "recovery_code"
    return None


@router.post("/login/mfa")
def login_mfa(body: MfaLoginIn, request: Request, response: Response,
              db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    _origin_guard(request)
    rate_limit(f"login:{client_ip(request)}", get_settings().rate_limit_auth_per_min)
    claims = verify_payload(body.mfa_token)
    if not claims or claims.get("p") != "mfa-login":
        raise HTTPException(status_code=401, detail="Your sign-in attempt expired. Enter your password again.")
    rate_limit(f"mfa:{claims['uid']}", 10, 300)  # brute-force guard per account
    user = db.get(User, uuid.UUID(claims["uid"]))
    if user is None or not user.is_active or user.mfa_enabled_at is None:
        raise HTTPException(status_code=401, detail="Your sign-in attempt expired. Enter your password again.")
    method = _check_second_factor(db, user, body.code, body.recovery_code)
    if method is None:
        audit(db, "user.mfa_failed", user=user, target_type="user", target_id=user.id, request=request, durable=True)
        raise HTTPException(status_code=401, detail="That code isn't valid. Check your authenticator app and try again.")
    create_session(db, user, request, response)
    audit(db, "user.login", user=user, target_type="user", target_id=user.id, request=request,
          details={"second_factor": method, "recovery_codes_left": len(user.mfa_recovery_hashes or [])})
    return {"user": user_out(user), "recovery_codes_left": len(user.mfa_recovery_hashes or [])}


class MfaCodeIn(BaseModel):
    code: str = Field(max_length=20)


class MfaDisableIn(BaseModel):
    password: str = Field(max_length=256)
    code: str | None = Field(default=None, max_length=20)
    recovery_code: str | None = Field(default=None, max_length=40)


def _new_recovery(user: User) -> list[str]:
    codes = totp.new_recovery_codes()
    user.mfa_recovery_hashes = [hash_token(c) for c in codes]
    return codes


@router.post("/mfa/setup")
def mfa_setup(request: Request, user: User = Depends(current_user)) -> dict[str, Any]:
    if user.password_hash is None:
        raise HTTPException(status_code=400, detail="Two-factor authentication applies to password sign-in. "
                                                    "Accounts that use Google or Microsoft sign-in are protected by that provider.")
    if user.mfa_enabled_at is not None:
        raise HTTPException(status_code=409, detail="Two-factor authentication is already on.")
    secret = totp.new_secret()
    user.mfa_secret_encrypted = encrypt_secret(secret)  # pending until confirmed with a code
    return {"secret": secret, "otpauth_uri": totp.provisioning_uri(secret, user.email)}


@router.post("/mfa/enable")
def mfa_enable(body: MfaCodeIn, request: Request, user: User = Depends(current_user),
               db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    if user.mfa_enabled_at is not None:
        raise HTTPException(status_code=409, detail="Two-factor authentication is already on.")
    if not user.mfa_secret_encrypted:
        raise HTTPException(status_code=400, detail="Start the setup first.")
    rate_limit(f"mfa-enable:{user.id}", 10, 300)
    step = totp.verify(decrypt_secret(user.mfa_secret_encrypted), body.code)
    if step is None:
        raise HTTPException(status_code=400, detail="That code isn't valid. Check the time on your phone and try again.")
    user.mfa_last_step = step
    user.mfa_enabled_at = datetime.now(UTC)
    codes = _new_recovery(user)
    audit(db, "user.mfa_enabled", user=user, target_type="user", target_id=user.id, request=request)
    return {"user": user_out(user), "recovery_codes": codes}


@router.post("/mfa/recovery-codes")
def mfa_recovery_codes(body: MfaCodeIn, request: Request, user: User = Depends(current_user),
                       db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    if user.mfa_enabled_at is None:
        raise HTTPException(status_code=400, detail="Two-factor authentication is off.")
    rate_limit(f"mfa-codes:{user.id}", 10, 300)
    if _check_second_factor(db, user, body.code, None) is None:
        raise HTTPException(status_code=400, detail="That code isn't valid.")
    codes = _new_recovery(user)
    audit(db, "user.mfa_recovery_regenerated", user=user, target_type="user", target_id=user.id, request=request)
    return {"recovery_codes": codes}


@router.post("/mfa/disable")
def mfa_disable(body: MfaDisableIn, request: Request, user: User = Depends(current_user),
                db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    if user.mfa_enabled_at is None:
        raise HTTPException(status_code=400, detail="Two-factor authentication is off.")
    rate_limit(f"mfa-disable:{user.id}", 10, 300)
    if not user.password_hash or not verify_password(user.password_hash, body.password):
        raise HTTPException(status_code=400, detail="Your password is incorrect.")
    if _check_second_factor(db, user, body.code, body.recovery_code) is None:
        raise HTTPException(status_code=400, detail="That code isn't valid.")
    user.mfa_secret_encrypted = None
    user.mfa_enabled_at = None
    user.mfa_recovery_hashes = None
    user.mfa_last_step = None
    audit(db, "user.mfa_disabled", user=user, target_type="user", target_id=user.id, request=request)
    return {"user": user_out(user)}


@router.post("/logout")
def logout(request: Request, response: Response, user: User = Depends(current_user), db: Session = Depends(get_db, scope="function")) -> dict[str, bool]:
    sess = getattr(request.state, "session", None)
    if sess is not None:
        sess.revoked_at = datetime.now(UTC)
    clear_session_cookies(response)
    return {"ok": True}


@router.get("/me")
def me(user: User = Depends(current_user), db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    rows = db.execute(
        select(Membership, Organization).join(Organization, Organization.id == Membership.org_id)
        .where(Membership.user_id == user.id).order_by(Organization.created_at)
    ).all()
    return {
        "user": user_out(user),
        "organizations": [{"id": str(o.id), "name": o.name, "slug": o.slug, "role": m.role.value} for m, o in rows],
        "require_email_verification": get_settings().require_email_verification,
    }


@router.patch("/me")
def update_me(body: ProfileIn, user: User = Depends(current_user)) -> dict[str, Any]:
    if body.name is not None:
        user.name = body.name.strip()[:200]
    if body.preferences is not None:
        allowed = {k: v for k, v in body.preferences.items() if k in ("theme", "timezone", "locale", "number_locale")}
        user.preferences = {**(user.preferences or {}), **allowed}
    return {"user": user_out(user)}


@router.post("/change-password")
def change_password(body: ChangePasswordIn, request: Request, user: User = Depends(current_user),
                    db: Session = Depends(get_db, scope="function")) -> dict[str, bool]:
    if user.password_hash and not verify_password(user.password_hash, body.current_password):
        raise HTTPException(status_code=400, detail="Current password is incorrect.")
    problems = password_problems(body.new_password, user.email)
    if problems:
        raise HTTPException(status_code=422, detail=" ".join(problems))
    user.password_hash = hash_password(body.new_password)
    current = getattr(request.state, "session", None)
    stmt = update(UserSession).where(UserSession.user_id == user.id, UserSession.revoked_at.is_(None))
    if current is not None:
        stmt = stmt.where(UserSession.id != current.id)
    db.execute(stmt.values(revoked_at=datetime.now(UTC)))
    audit(db, "user.password_changed", user=user, target_type="user", target_id=user.id, request=request)
    return {"ok": True}


@router.post("/verify-email")
def verify_email(body: TokenIn, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, bool]:
    rate_limit(f"verify:{client_ip(request)}", 30)
    user = _consume_token(db, body.token, "verify_email")
    user.email_verified_at = user.email_verified_at or datetime.now(UTC)
    audit(db, "user.email_verified", user=user, target_type="user", target_id=user.id, request=request)
    return {"ok": True}


@router.post("/resend-verification")
def resend_verification(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db, scope="function")) -> dict[str, bool]:
    rate_limit(f"resend:{user.id}", 3, 600)
    if not user.email_verified_at:
        send_verification(db, user)
    return {"ok": True}


@router.post("/forgot-password")
def forgot_password(body: EmailIn, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, bool]:
    _origin_guard(request)
    rate_limit(f"forgot:{client_ip(request)}", 5, 600)
    user = db.scalar(select(User).where(func.lower(User.email) == body.email.lower().strip()))
    if user and user.is_active:
        token = _issue_token(db, user, "reset_password", timedelta(hours=1))
        url = f"{get_settings().app_base_url}/reset-password?token={token}"
        queue_email(db, to=user.email, subject="Reset your AIDash password", kind="reset_password", ref_id=user.id,
                    text=f"Reset your password using this link (valid for 1 hour):\n{url}\n\nIf you did not request this, ignore this email.",
                    html=email_layout("Reset your password", "<p>We received a request to reset your password. The link is valid for 1 hour.</p>", url, "Reset password"))
        audit(db, "user.password_reset_requested", user=user, target_type="user", target_id=user.id, request=request)
    # identical response whether or not the account exists (no user enumeration)
    return {"ok": True}


@router.post("/reset-password")
def reset_password(body: ResetIn, request: Request, db: Session = Depends(get_db, scope="function")) -> dict[str, bool]:
    _origin_guard(request)
    rate_limit(f"reset:{client_ip(request)}", 10, 600)
    user = _consume_token(db, body.token, "reset_password")
    problems = password_problems(body.password, user.email)
    if problems:
        raise HTTPException(status_code=422, detail=" ".join(problems))
    user.password_hash = hash_password(body.password)
    user.email_verified_at = user.email_verified_at or datetime.now(UTC)  # proved control of mailbox
    db.execute(update(UserSession).where(UserSession.user_id == user.id, UserSession.revoked_at.is_(None))
               .values(revoked_at=datetime.now(UTC)))
    audit(db, "user.password_reset", user=user, target_type="user", target_id=user.id, request=request)
    return {"ok": True}


@router.get("/sessions")
def list_sessions(request: Request, user: User = Depends(current_user), db: Session = Depends(get_db, scope="function")) -> dict[str, Any]:
    cur = getattr(request.state, "session", None)
    rows = db.scalars(select(UserSession).where(UserSession.user_id == user.id, UserSession.revoked_at.is_(None),
                                                UserSession.expires_at > datetime.now(UTC))
                      .order_by(UserSession.last_seen_at.desc())).all()
    return {"sessions": [{"id": str(s.id), "created_at": s.created_at.isoformat(), "last_seen_at": s.last_seen_at.isoformat(),
                          "ip": s.ip, "user_agent": s.user_agent, "current": cur is not None and s.id == cur.id} for s in rows]}


@router.delete("/sessions/{session_id}")
def revoke_session(session_id: uuid.UUID, user: User = Depends(current_user), db: Session = Depends(get_db, scope="function")) -> dict[str, bool]:
    s = db.scalar(select(UserSession).where(UserSession.id == session_id, UserSession.user_id == user.id))
    if not s:
        raise HTTPException(status_code=404, detail="Not found")
    s.revoked_at = datetime.now(UTC)
    return {"ok": True}


@router.delete("/me")
def delete_account(request: Request, response: Response, user: User = Depends(current_user),
                   db: Session = Depends(get_db, scope="function")) -> dict[str, bool]:
    """GDPR right to erasure for the user account. Blocked while the user is the last admin of an
    organization that has other members (ownership must be transferred or the org deleted)."""
    for m in db.scalars(select(Membership).where(Membership.user_id == user.id, Membership.role == Role.admin)).all():
        admins = db.scalar(select(func.count()).select_from(Membership).where(Membership.org_id == m.org_id, Membership.role == Role.admin))
        members = db.scalar(select(func.count()).select_from(Membership).where(Membership.org_id == m.org_id)) or 0
        if admins == 1 and members > 1:
            raise HTTPException(status_code=409, detail="Transfer the admin role in your organizations before deleting your account.")
    from app.services.lifecycle import delete_org_data

    for m in db.scalars(select(Membership).where(Membership.user_id == user.id)).all():
        members = db.scalar(select(func.count()).select_from(Membership).where(Membership.org_id == m.org_id)) or 0
        if members == 1:
            delete_org_data(db, m.org_id)
    audit(db, "user.deleted", target_type="user", target_id=user.id, request=request)
    db.execute(delete(User).where(User.id == user.id))
    clear_session_cookies(response)
    return {"ok": True}


# ---------------------------------------------------------------- OAuth / OIDC sign-in

PROVIDERS = {
    "google": {
        "authorize": "https://accounts.google.com/o/oauth2/v2/auth",
        "token": "https://oauth2.googleapis.com/token",
        "userinfo": "https://openidconnect.googleapis.com/v1/userinfo",
        "scope": "openid email profile",
    },
    "microsoft": {
        "authorize": "https://login.microsoftonline.com/{tenant}/oauth2/v2.0/authorize",
        "token": "https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token",
        "userinfo": "https://graph.microsoft.com/oidc/userinfo",
        "scope": "openid email profile",
    },
}


def _provider_creds(provider: str) -> tuple[str, str] | None:
    s = get_settings()
    if provider == "google" and s.oidc_google_client_id and s.oidc_google_client_secret:
        return s.oidc_google_client_id, s.oidc_google_client_secret
    if provider == "microsoft" and s.oidc_microsoft_client_id and s.oidc_microsoft_client_secret:
        return s.oidc_microsoft_client_id, s.oidc_microsoft_client_secret
    return None


@router.get("/providers")
def providers() -> dict[str, Any]:
    return {"providers": [p for p in PROVIDERS if _provider_creds(p)]}


@router.get("/oidc/{provider}/start")
def oidc_start(provider: str, request: Request, next: str = "/app") -> RedirectResponse:
    creds = _provider_creds(provider)
    if provider not in PROVIDERS or not creds:
        raise HTTPException(status_code=404, detail="This sign-in provider is not configured.")
    s = get_settings()
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    nonce = secrets.token_urlsafe(16)
    safe_next = next if (next.startswith("/") and not next.startswith(("//", "/\\")) and "\\" not in next
                         and not any(ord(ch) < 32 for ch in next)) else "/app"
    state = sign_payload({"p": provider, "n": nonce, "next": safe_next}, 600)
    cfg = PROVIDERS[provider]
    params = {"client_id": creds[0], "response_type": "code", "scope": cfg["scope"], "state": state,
              "redirect_uri": f"{s.api_base_url}/api/auth/oidc/{provider}/callback", "code_challenge": challenge,
              "code_challenge_method": "S256", "nonce": nonce, "prompt": "select_account"}
    url = cfg["authorize"].format(tenant=s.oidc_microsoft_tenant) + "?" + urlencode(params)
    resp = RedirectResponse(url, status_code=302)
    resp.set_cookie("aidash_oidc", sign_payload({"v": verifier, "n": nonce}, 600), max_age=600, httponly=True,
                    secure=s.cookie_secure, samesite="lax", path="/api/auth/oidc")
    return resp


@router.get("/oidc/{provider}/callback")
def oidc_callback(provider: str, request: Request, code: str = "", state: str = "", db: Session = Depends(get_db, scope="function")) -> RedirectResponse:
    s = get_settings()
    creds = _provider_creds(provider)
    st = verify_payload(state)
    ck = verify_payload(request.cookies.get("aidash_oidc", ""))
    if not creds or not st or not ck or st.get("p") != provider or st.get("n") != ck.get("n") or not code:
        return RedirectResponse(f"{s.app_base_url}/login?error=oauth_state", status_code=302)
    cfg = PROVIDERS[provider]
    try:
        tok = httpx.post(cfg["token"].format(tenant=s.oidc_microsoft_tenant), data={
            "grant_type": "authorization_code", "code": code, "client_id": creds[0], "client_secret": creds[1],
            "redirect_uri": f"{s.api_base_url}/api/auth/oidc/{provider}/callback", "code_verifier": ck["v"],
        }, timeout=15)
        tok.raise_for_status()
        info = httpx.get(cfg["userinfo"], headers={"Authorization": f"Bearer {tok.json()['access_token']}"}, timeout=15)
        info.raise_for_status()
        claims = info.json()
    except (httpx.HTTPError, KeyError, ValueError):
        return RedirectResponse(f"{s.app_base_url}/login?error=oauth_exchange", status_code=302)
    sub, email = str(claims.get("sub", "")), str(claims.get("email") or claims.get("preferred_username") or "").lower()
    if not sub or not email:
        return RedirectResponse(f"{s.app_base_url}/login?error=oauth_email", status_code=302)
    acct = db.scalar(select(OAuthAccount).where(OAuthAccount.provider == provider, OAuthAccount.subject == sub))
    if acct:
        user = db.get(User, acct.user_id)
    else:
        user = db.scalar(select(User).where(func.lower(User.email) == email))
        email_verified = claims.get("email_verified", provider == "microsoft")
        if user and not email_verified:
            return RedirectResponse(f"{s.app_base_url}/login?error=oauth_unverified", status_code=302)
        if not user:
            user = User(email=email, name=claims.get("name") or email.split("@")[0], email_verified_at=datetime.now(UTC))
            db.add(user)
            db.flush()
        db.add(OAuthAccount(user_id=user.id, provider=provider, subject=sub, email=email))
    if user is None or not user.is_active:
        return RedirectResponse(f"{s.app_base_url}/login?error=oauth_disabled", status_code=302)
    if not user.email_verified_at:
        user.email_verified_at = datetime.now(UTC)
    resp = RedirectResponse(f"{s.app_base_url}{st.get('next', '/app')}", status_code=302)
    create_session(db, user, request, resp)
    resp.delete_cookie("aidash_oidc", path="/api/auth/oidc")
    audit(db, "user.login_oidc", user=user, target_type="user", target_id=user.id, details={"provider": provider}, request=request)
    return resp


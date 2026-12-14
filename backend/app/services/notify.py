"""Notification delivery (SMTP email, Slack incoming webhooks) with persistent delivery records,
encrypted payloads, background retries and dead-lettering (failed status + RQ failed registry)."""

from __future__ import annotations

import json
import os
import smtplib
import ssl
import uuid
from datetime import UTC, datetime
from email.message import EmailMessage
from email.utils import make_msgid
from typing import Any

import httpx
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import session_scope
from app.infra import enqueue
from app.models import NotificationDelivery
from app.observability import NOTIFY, log
from app.security.crypto import decrypt_secret, encrypt_secret


class DeliveryError(Exception):
    pass


def queue_email(db: Session, *, to: str, subject: str, text: str, html: str | None = None, kind: str,
                org_id: uuid.UUID | None = None, ref_id: uuid.UUID | None = None,
                attachment: dict[str, Any] | None = None, send_now: bool = False) -> NotificationDelivery:
    payload = {"to": to, "subject": subject, "text": text, "html": html, "attachment": attachment}
    d = NotificationDelivery(org_id=org_id, kind=kind, ref_id=ref_id, channel="email", target=to[:400],
                             subject=subject[:400], payload_encrypted=encrypt_secret(json.dumps(payload)))
    db.add(d)
    db.flush()
    _dispatch(db, d, send_now)
    return d


def queue_slack(db: Session, *, webhook_url: str, text: str, blocks: list[dict[str, Any]] | None = None, kind: str,
                org_id: uuid.UUID | None = None, ref_id: uuid.UUID | None = None) -> NotificationDelivery:
    if not webhook_url.startswith("https://hooks.slack.com/") and get_settings().env == "production":
        raise DeliveryError("Slack webhook URL must start with https://hooks.slack.com/")
    payload = {"webhook_url": webhook_url, "text": text, "blocks": blocks}
    d = NotificationDelivery(org_id=org_id, kind=kind, ref_id=ref_id, channel="slack",
                             target="slack:" + webhook_url.split("/")[-2][:20] if webhook_url.count("/") > 3 else "slack",
                             subject=text[:200], payload_encrypted=encrypt_secret(json.dumps(payload)))
    db.add(d)
    db.flush()
    _dispatch(db, d, False)
    return d


def _dispatch(db: Session, d: NotificationDelivery, send_now: bool) -> None:
    s = get_settings()
    if send_now or not s.rq_async:
        db.flush()
        try:
            _deliver_row(d)
        except Exception as e:  # noqa: BLE001
            d.status = "failed"
            d.error = str(e)[:500]
        return
    db.commit()  # the worker must be able to see the row
    enqueue("app.services.notify.deliver_job", str(d.id), queue="default", retries=3)


def deliver_job(delivery_id: str) -> str:
    with session_scope() as db:
        d = db.get(NotificationDelivery, uuid.UUID(delivery_id))
        if d is None or d.status == "sent":
            return "skipped"
        try:
            _deliver_row(d)
        except Exception as e:
            d.status = "failed"
            d.error = str(e)[:500]
            db.commit()
            raise  # let RQ retry; after the last retry it lands in the failed registry
        return d.status


def _deliver_row(d: NotificationDelivery) -> None:
    payload = json.loads(decrypt_secret(d.payload_encrypted or "")) if d.payload_encrypted else {}
    d.attempts += 1
    if d.channel == "email":
        status = send_email_now(payload["to"], payload["subject"], payload["text"], payload.get("html"),
                                payload.get("attachment"), d.org_id)
    else:
        status = send_slack_now(payload["webhook_url"], payload["text"], payload.get("blocks"))
    d.status = status
    d.error = None if status == "sent" else d.error
    if status == "sent":
        d.sent_at = datetime.now(UTC)
        # payload no longer needed: drop it (contains links/tokens)
        d.payload_encrypted = None
    NOTIFY.labels(d.channel, d.status).inc()


def send_email_now(to: str, subject: str, text: str, html: str | None = None,
                   attachment: dict[str, Any] | None = None, org_id: uuid.UUID | None = None) -> str:
    s = get_settings()
    msg = EmailMessage()
    msg["From"] = s.email_from
    msg["To"] = to
    msg["Subject"] = subject
    msg["Message-ID"] = make_msgid(domain="aidash")
    msg.set_content(text)
    if html:
        msg.add_alternative(html, subtype="html")
    if attachment:
        from app.storage import read_decrypted_bytes

        data = read_decrypted_bytes(attachment["key"], str(org_id))
        maintype, subtype = attachment.get("content_type", "application/octet-stream").split("/", 1)
        msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=attachment.get("filename", "report"))
    if not s.smtp_configured:
        if s.env != "production":
            # development without SMTP: write to a local outbox (never to logs, links contain tokens)
            outbox = os.path.join(s.storage_local_path, "..", "outbox")
            os.makedirs(outbox, exist_ok=True)
            with open(os.path.join(outbox, f"{datetime.now(UTC).strftime('%Y%m%dT%H%M%S%f')}.eml"), "wb") as fh:
                fh.write(bytes(msg))
        log.warning("email_not_configured", subject=subject)
        return "not_configured"
    ctx = ssl.create_default_context()
    if s.smtp_ssl:
        server: smtplib.SMTP = smtplib.SMTP_SSL(s.smtp_host or "", s.smtp_port, context=ctx, timeout=20)
    else:
        server = smtplib.SMTP(s.smtp_host or "", s.smtp_port, timeout=20)
    try:
        if s.smtp_starttls and not s.smtp_ssl:
            server.starttls(context=ctx)
        if s.smtp_username:
            server.login(s.smtp_username, s.smtp_password or "")
        server.send_message(msg)
    finally:
        try:
            server.quit()
        except Exception:  # noqa: BLE001
            pass
    log.info("email_sent", subject=subject)
    return "sent"


def send_slack_now(webhook_url: str, text: str, blocks: list[dict[str, Any]] | None = None) -> str:
    body: dict[str, Any] = {"text": text}
    if blocks:
        body["blocks"] = blocks
    r = httpx.post(webhook_url, json=body, timeout=10)
    if r.status_code >= 300:
        raise DeliveryError(f"Slack responded with HTTP {r.status_code}")
    return "sent"


def email_layout(title: str, body_html: str, cta_url: str | None = None, cta: str | None = None) -> str:
    button = (f'<p style="margin:24px 0"><a href="{cta_url}" style="background:#4f46e5;color:#fff;padding:10px 18px;'
              f'border-radius:8px;text-decoration:none;font-weight:600">{cta}</a></p>') if cta_url else ""
    return (
        '<div style="font-family:Inter,Segoe UI,Arial,sans-serif;max-width:560px;margin:0 auto;padding:24px;color:#0f172a">'
        f'<div style="font-weight:700;font-size:18px;margin-bottom:16px">AIDash</div>'
        f'<h1 style="font-size:20px;margin:0 0 12px">{title}</h1>{body_html}{button}'
        '<p style="color:#64748b;font-size:12px;margin-top:32px">You received this email because of activity on your AIDash account.</p></div>'
    )


def encrypt_webhook(url: str | None) -> str | None:
    return encrypt_secret(url) if url else None


def decrypt_webhook(value: str | None) -> str | None:
    return decrypt_secret(value) if value else None

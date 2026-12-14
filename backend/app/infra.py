"""Shared infrastructure: Redis client, job queues, rate limiting, query cache, audit logging."""

from __future__ import annotations

import hashlib
import json
import time
import uuid
from functools import lru_cache
from typing import Any

import redis
from fastapi import HTTPException, Request
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import AuditLog
from app.observability import log


@lru_cache
def get_redis() -> redis.Redis:
    return redis.Redis.from_url(get_settings().redis_url, socket_timeout=5, socket_connect_timeout=3)


# ---------------------------------------------------------------- queues

QUEUES = ("ingest", "default", "reports")


def get_queue(name: str = "default"):
    from rq import Queue

    s = get_settings()
    return Queue(name, connection=get_redis(), is_async=s.rq_async, default_timeout=s.queue_default_timeout)


def enqueue(func: str, *args: Any, queue: str = "default", job_id: str | None = None, retries: int = 2,
            **kwargs: Any) -> str | None:
    """Enqueue a job by dotted path. ``job_id`` makes enqueueing idempotent."""
    from rq import Retry

    q = get_queue(queue)
    if job_id and get_settings().rq_async:
        from rq.job import Job

        try:
            existing = Job.fetch(job_id, connection=get_redis())
            if existing.get_status(refresh=True) in ("queued", "started", "deferred", "scheduled"):
                return job_id
        except Exception:  # noqa: BLE001 - job does not exist
            pass
    job = q.enqueue(func, *args, job_id=job_id, retry=Retry(max=retries, interval=[10, 60, 300][:retries]) if retries else None,
                    failure_ttl=7 * 24 * 3600, result_ttl=3600, **kwargs)
    return job.id if job else None


# ---------------------------------------------------------------- rate limiting


def client_ip(request: Request) -> str:
    # Trust X-Forwarded-For only as set by our reverse proxy (first hop appended by ALB/nginx).
    fwd = request.headers.get("x-forwarded-for")
    if fwd:
        return fwd.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def rate_limit(key: str, limit: int, window_s: int = 60) -> None:
    s = get_settings()
    if not s.rate_limit_enabled:
        return
    bucket = int(time.time() // window_s)
    k = f"rl:{key}:{bucket}"
    try:
        r = get_redis()
        pipe = r.pipeline()
        pipe.incr(k)
        pipe.expire(k, window_s + 5)
        count, _ = pipe.execute()
    except redis.RedisError:
        log.warning("rate_limit_unavailable")
        return  # fail open on limiter outage; auth still enforced
    if count > limit:
        raise HTTPException(status_code=429, detail="Too many requests. Please slow down.",
                            headers={"Retry-After": str(window_s)})


# ---------------------------------------------------------------- query cache


def cache_key(*parts: Any) -> str:
    raw = json.dumps(parts, sort_keys=True, default=str, separators=(",", ":"))
    return "q:" + hashlib.sha256(raw.encode()).hexdigest()


def cache_get(key: str) -> Any | None:
    try:
        v = get_redis().get(key)
        return json.loads(v) if v else None
    except (redis.RedisError, ValueError):
        return None


def cache_set(key: str, value: Any, ttl: int | None = None) -> None:
    try:
        get_redis().set(key, json.dumps(value, default=str), ex=ttl or get_settings().query_cache_ttl_s)
    except redis.RedisError:
        pass


# ---------------------------------------------------------------- audit


def audit(db: Session, action: str, *, org_id: uuid.UUID | str | None = None, user: Any = None,
          target_type: str | None = None, target_id: Any = None, details: dict[str, Any] | None = None,
          request: Request | None = None, durable: bool = False) -> None:
    """Record an audit event in the request's transaction. ``durable=True`` commits it in its own transaction,
    for events about a request that is about to fail (failed sign-ins): the request rollback must not erase them."""
    if durable:
        from app.db import session_scope

        with session_scope() as own:
            audit(own, action, org_id=org_id, user=user, target_type=target_type, target_id=target_id,
                  details=details, request=request)
        return
    db.add(AuditLog(
        org_id=uuid.UUID(str(org_id)) if org_id else None,
        actor_user_id=getattr(user, "id", None),
        actor_email=getattr(user, "email", None),
        action=action,
        target_type=target_type,
        target_id=str(target_id) if target_id is not None else None,
        details=details or {},
        ip=client_ip(request) if request else None,
    ))
    log.info("audit", action=action, org_id=str(org_id) if org_id else None, target_type=target_type,
             target_id=str(target_id) if target_id else None)

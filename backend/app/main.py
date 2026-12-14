from __future__ import annotations

import hmac
import time
import uuid
from pathlib import Path

import structlog
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from sqlalchemy import select, text

from app.api import (
    actions,
    auth,
    automation,
    connections,
    dashboards,
    datasets,
    integrations,
    intelligence,
    orgs,
    public,
)
from app.config import get_settings
from app.db import get_engine, session_scope
from app.models import Share
from app.observability import HTTP_LATENCY, log, setup_logging, setup_tracing
from app.security.crypto import hash_token


def create_app() -> FastAPI:
    s = get_settings()
    setup_logging("api")
    app = FastAPI(title="AIDash API", version="1.0.0", docs_url="/api/docs" if s.env != "production" else None,
                  redoc_url=None, openapi_url="/api/openapi.json" if s.env != "production" else None)
    app.add_middleware(GZipMiddleware, minimum_size=1024)
    app.add_middleware(CORSMiddleware, allow_origins=s.cors_origins, allow_credentials=True,
                       allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
                       allow_headers=["content-type", "x-csrf-token", "x-share-access"])

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        rid = request.headers.get("x-request-id") or uuid.uuid4().hex
        structlog.contextvars.bind_contextvars(request_id=rid)
        t0 = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:  # noqa: BLE001
            log.exception("unhandled_error", path=request.url.path)
            response = JSONResponse({"detail": "Internal server error", "request_id": rid}, status_code=500)
        dt = time.perf_counter() - t0
        route = request.scope.get("route")
        tmpl = getattr(route, "path", "unmatched")
        HTTP_LATENCY.labels(request.method, tmpl, str(response.status_code)).observe(dt)
        response.headers["x-request-id"] = rid
        _security_headers(request, response)
        if request.url.path.startswith("/api/") and tmpl not in ("/api/healthz", "/api/readyz"):
            log.info("http_request", method=request.method, route=tmpl, status=response.status_code, ms=round(dt * 1000, 1))
        structlog.contextvars.unbind_contextvars("request_id")
        return response

    @app.exception_handler(RequestValidationError)
    async def validation_handler(_: Request, exc: RequestValidationError):
        errors = [{"loc": [str(x) for x in e.get("loc", [])], "msg": e.get("msg")} for e in exc.errors()[:20]]
        return JSONResponse({"detail": "Invalid request", "errors": errors}, status_code=422)

    for r in (auth.router, orgs.router, datasets.router, dashboards.router, public.router, automation.router,
              automation.public_router, integrations.router, integrations.callback_router, intelligence.router, connections.router, actions.router):
        app.include_router(r)

    @app.get("/api/healthz", include_in_schema=False)
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/readyz", include_in_schema=False)
    def readyz() -> JSONResponse:
        checks = {}
        try:
            with get_engine().connect() as c:
                c.execute(text("SELECT 1"))
            checks["database"] = "ok"
        except Exception:  # noqa: BLE001
            checks["database"] = "fail"
        try:
            from app.infra import get_redis

            get_redis().ping()
            checks["redis"] = "ok"
        except Exception:  # noqa: BLE001
            checks["redis"] = "fail"
        from app.storage import get_storage

        checks["storage"] = "ok" if get_storage().healthcheck() else "fail"
        try:
            from app.engine.analytics.duck import execute

            execute("SELECT 1")
            checks["analytics"] = "ok"
        except Exception:  # noqa: BLE001
            checks["analytics"] = "fail"
        ok = all(v == "ok" for v in checks.values())
        return JSONResponse({"status": "ready" if ok else "degraded", "checks": checks}, status_code=200 if ok else 503)

    @app.get("/metrics", include_in_schema=False)
    def metrics(request: Request) -> Response:
        # With METRICS_TOKEN set, scrapers must send "Authorization: Bearer <token>". Without it, the endpoint is
        # open only outside production, so a proxy that forwards everything cannot leak it by accident.
        s = get_settings()
        if s.metrics_token:
            given = request.headers.get("authorization", "")
            if not hmac.compare_digest(given.encode(), f"Bearer {s.metrics_token}".encode()):
                return Response(status_code=401)
        elif s.env == "production":
            return Response(status_code=404)
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    _mount_web(app)
    setup_tracing(app)
    return app


def _security_headers(request: Request, response: Response) -> None:
    s = get_settings()
    h = response.headers
    h.setdefault("X-Content-Type-Options", "nosniff")
    h.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    h.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    if s.cookie_secure:
        h.setdefault("Strict-Transport-Security", "max-age=63072000; includeSubDomains")
    if "content-security-policy" not in h:
        h["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
            "font-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'; object-src 'none'"
        )
        h.setdefault("X-Frame-Options", "DENY")
    if request.url.path.startswith("/api/"):
        h.setdefault("Cache-Control", "no-store")


def _mount_web(app: FastAPI) -> None:
    """Serve the built SPA (production). /embed/<token> gets a per-share frame-ancestors CSP."""
    dist = get_settings().web_dist_dir
    if not dist or not Path(dist, "index.html").exists():
        return
    root = Path(dist).resolve()
    index = (root / "index.html").read_text()

    @app.get("/embed/{token}", include_in_schema=False)
    def embed(token: str) -> HTMLResponse:
        origins = []
        with session_scope() as db:
            share = db.scalar(select(Share).where(Share.token_hash == hash_token(token), Share.kind == "embed"))
            if share is not None and share.revoked_at is None:
                origins = list(share.allowed_origins or [])
        ancestors = " ".join(origins) if origins else "'none'"
        resp = HTMLResponse(index)
        resp.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; "
            f"font-src 'self' data:; connect-src 'self'; frame-ancestors {ancestors}; base-uri 'self'; object-src 'none'"
        )
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa(full_path: str) -> Response:
        if full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="Not found")
        candidate = (root / full_path).resolve()
        if full_path and candidate.is_relative_to(root) and candidate.is_file():
            fresp = FileResponse(candidate)
            if full_path.startswith("assets/"):
                fresp.headers["Cache-Control"] = "public, max-age=31536000, immutable"
            return fresp
        if full_path.startswith("assets/"):
            # a hashed bundle from another release: a real 404 lets the SPA show "new version, reload"
            # instead of executing index.html as JavaScript
            raise HTTPException(status_code=404, detail="Not found")
        resp = HTMLResponse(index)
        resp.headers["Cache-Control"] = "no-cache"
        return resp


app = create_app()

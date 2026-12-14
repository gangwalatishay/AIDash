"""Structured JSON logging (with secret redaction), Prometheus metrics, OpenTelemetry tracing and
Sentry error monitoring. Tracing/Sentry activate only when configured."""

from __future__ import annotations

import logging
import re
import sys
from typing import Any

import structlog
from prometheus_client import Counter, Gauge, Histogram

from app.config import get_settings

SENSITIVE = re.compile(r"(pass(word)?|secret|token|authorization|cookie|api[_-]?key|session|signature|webhook)", re.I)

HTTP_LATENCY = Histogram("aidash_http_request_seconds", "HTTP request latency", ["method", "route", "status"],
                         buckets=(0.01, 0.025, 0.05, 0.1, 0.2, 0.3, 0.5, 1, 2, 5, 10))
QUERY_LATENCY = Histogram("aidash_query_seconds", "Analytical query latency", ["kind", "cached"],
                          buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.2, 0.3, 0.5, 1, 2, 5, 15))
INGEST_LATENCY = Histogram("aidash_ingest_seconds", "End-to-end ingestion latency", ["kind", "size_class"],
                           buckets=(0.5, 1, 2, 3, 5, 10, 20, 30, 60, 120, 300))
JOBS = Counter("aidash_jobs_total", "Background jobs", ["job", "outcome"])
QUEUE_DEPTH = Gauge("aidash_queue_depth", "Jobs waiting in queue", ["queue"])
NOTIFY = Counter("aidash_notifications_total", "Notification deliveries", ["channel", "status"])


def _redact(_: Any, __: str, event: dict[str, Any]) -> dict[str, Any]:
    for k in list(event.keys()):
        if SENSITIVE.search(k) and k not in ("event",):
            event[k] = "[REDACTED]"
    return event


def setup_logging(service: str = "api") -> None:
    s = get_settings()
    level = getattr(logging, s.log_level.upper(), logging.INFO)
    processors: list[Any] = [
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        _redact,
        structlog.processors.format_exc_info,
    ]
    processors.append(structlog.processors.JSONRenderer() if s.log_json else structlog.dev.ConsoleRenderer())
    structlog.configure(
        processors=processors,
        wrapper_class=structlog.make_filtering_bound_logger(level),
        logger_factory=structlog.PrintLoggerFactory(file=sys.stdout),
        cache_logger_on_first_use=True,
    )
    structlog.contextvars.bind_contextvars(service=service, env=s.env)
    logging.basicConfig(level=level, format="%(message)s", stream=sys.stdout)
    for noisy in ("uvicorn.access", "httpx", "botocore", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def setup_tracing(app: Any | None = None, service: str = "aidash-api") -> None:
    s = get_settings()
    if s.sentry_dsn:
        import sentry_sdk

        sentry_sdk.init(dsn=s.sentry_dsn, environment=s.env, traces_sample_rate=0.05)  # PII is off by default
    if not s.otel_exporter_otlp_endpoint:
        return
    from opentelemetry import trace
    from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
    from opentelemetry.sdk.resources import Resource
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import BatchSpanProcessor

    provider = TracerProvider(resource=Resource.create({"service.name": service, "deployment.environment": s.env}))
    provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=s.otel_exporter_otlp_endpoint.rstrip("/") + "/v1/traces")))
    trace.set_tracer_provider(provider)
    if app is not None:
        from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

        FastAPIInstrumentor.instrument_app(app, excluded_urls="healthz,readyz,metrics")
    from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor

    from app.db import get_engine

    SQLAlchemyInstrumentor().instrument(engine=get_engine())


def tracer():
    from opentelemetry import trace

    return trace.get_tracer("aidash")


log = structlog.get_logger("aidash")

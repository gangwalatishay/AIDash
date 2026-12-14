"""Application configuration. All secrets come from environment variables / secret managers."""

from __future__ import annotations

import base64
from functools import lru_cache
from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    env: Literal["development", "test", "production"] = "development"
    app_name: str = "AIDash"
    # Public URL of the web app (used in emails, OAuth redirects, share links)
    app_base_url: str = "http://localhost:5173"
    # Public URL of the API (OAuth callbacks). Same origin as app in production.
    api_base_url: str = "http://localhost:8000"
    cors_origins: Annotated[list[str], NoDecode] = Field(default_factory=lambda: ["http://localhost:5173"])

    database_url: str = "postgresql+psycopg://localhost:5432/aidash"
    db_pool_size: int = 10
    db_max_overflow: int = 20
    redis_url: str = "redis://localhost:6379/0"

    # Secrets (must be overridden in production)
    secret_key: str = "dev-insecure-secret-key-change-me-0123456789abcdef"
    # base64-encoded 32 byte master key used to derive per-tenant AES-256 keys
    data_encryption_key: str = base64.b64encode(b"dev-insecure-master-key-32bytes!").decode()

    session_ttl_hours: int = 24 * 7
    cookie_secure: bool = False
    cookie_domain: str | None = None
    require_email_verification: bool = False

    # Storage
    storage_backend: Literal["local", "s3"] = "local"
    storage_local_path: str = "./var/storage"
    analytics_cache_dir: str = "./var/cache"
    analytics_cache_max_gb: float = 20.0
    s3_bucket: str | None = None
    s3_region: str | None = None
    s3_endpoint_url: str | None = None
    s3_kms_key_id: str | None = None

    # Limits
    max_upload_mb: int = 100
    max_rows: int = 1_000_000
    max_columns: int = 500
    max_zip_uncompressed_mb: int = 1024
    max_zip_ratio: int = 200
    max_zip_entries: int = 10_000

    # Analytics engine
    query_timeout_s: float = 15.0
    duckdb_memory_limit: str = "2GB"
    duckdb_threads: int = 4
    query_cache_ttl_s: int = 3600
    query_max_rows: int = 5000

    # Queue
    rq_async: bool = True
    queue_default_timeout: int = 900

    # Malware scanning (ClamAV clamd)
    clamav_host: str | None = None
    clamav_port: int = 3310
    malware_scan_required: bool = False

    # Email
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_username: str | None = None
    smtp_password: str | None = None
    smtp_starttls: bool = True
    smtp_ssl: bool = False
    email_from: str = "AIDash <no-reply@aidash.local>"

    # Slack (optional default workspace webhook; per-alert webhooks also supported)
    slack_default_webhook_url: str | None = None

    # OAuth / OIDC login
    oidc_google_client_id: str | None = None
    oidc_google_client_secret: str | None = None
    oidc_microsoft_client_id: str | None = None
    oidc_microsoft_client_secret: str | None = None
    oidc_microsoft_tenant: str = "common"

    # Cloud storage integrations (can reuse the same OAuth apps)
    google_drive_client_id: str | None = None
    google_drive_client_secret: str | None = None
    microsoft_graph_client_id: str | None = None
    microsoft_graph_client_secret: str | None = None
    microsoft_graph_tenant: str = "common"
    sync_poll_interval_s: int = 300

    # Email-to-ingest
    inbound_email_domain: str | None = None
    inbound_email_secret: str | None = None
    mailgun_signing_key: str | None = None

    # Data connectors (REST API, PostgreSQL). Private/loopback/link-local targets are refused in production unless
    # explicitly allowed (SSRF protection); development and test allow them.
    connector_allow_private_networks: bool | None = None
    connector_max_rows: int = 1_000_000
    connector_timeout_s: float = 60.0

    @property
    def connectors_allow_private(self) -> bool:
        return self.connector_allow_private_networks if self.connector_allow_private_networks is not None \
            else self.env != "production"

    # AI narrative and the experimental AI analyst (optional; insights are always computed deterministically)
    anthropic_api_key: str | None = None
    anthropic_model: str = "claude-opus-5-5"

    # Observability
    log_level: str = "INFO"
    log_json: bool = True
    sentry_dsn: str | None = None
    metrics_token: str | None = None
    otel_exporter_otlp_endpoint: str | None = None
    otel_service_name: str = "aidash-api"

    # Rate limiting
    rate_limit_enabled: bool = True
    rate_limit_auth_per_min: int = 20
    rate_limit_api_per_min: int = 600

    # Static frontend (served by the API in production)
    web_dist_dir: str | None = None

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _split_origins(cls, v: object) -> object:
        if isinstance(v, str) and not v.startswith("["):
            return [o.strip() for o in v.split(",") if o.strip()]
        return v

    @model_validator(mode="after")
    def _check_production(self) -> Settings:
        if self.env == "production":
            problems = []
            if "insecure" in self.secret_key or len(self.secret_key) < 32:
                problems.append("SECRET_KEY must be a strong random value (>=32 chars)")
            if base64.b64decode(self.data_encryption_key) == b"dev-insecure-master-key-32bytes!":
                problems.append("DATA_ENCRYPTION_KEY must be set")
            if not self.cookie_secure:
                problems.append("COOKIE_SECURE must be true")
            if problems:
                raise ValueError("; ".join(problems))
        if len(base64.b64decode(self.data_encryption_key)) != 32:
            raise ValueError("DATA_ENCRYPTION_KEY must be base64 of exactly 32 bytes")
        return self

    @property
    def master_key(self) -> bytes:
        return base64.b64decode(self.data_encryption_key)

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    @property
    def smtp_configured(self) -> bool:
        return bool(self.smtp_host)


@lru_cache
def get_settings() -> Settings:
    return Settings()

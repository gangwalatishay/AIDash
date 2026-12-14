# syntax=docker/dockerfile:1.7
# One image, three roles (api | worker | beat), selected by the container command.

# ---------- web: build the SPA ----------
FROM node:22-alpine AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

# ---------- python deps ----------
FROM python:3.12-slim AS deps
COPY --from=ghcr.io/astral-sh/uv:0.9 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/opt/venv
WORKDIR /app
COPY backend/pyproject.toml backend/uv.lock ./
RUN uv sync --frozen --no-dev --no-install-project
# DuckDB extensions are fetched at build time, never at runtime (runtime auto-install is disabled).
ENV HOME=/opt/duckdb-home
RUN mkdir -p /opt/duckdb-home && /opt/venv/bin/python -c "import duckdb; c=duckdb.connect(); c.execute('INSTALL httpfs'); c.execute('LOAD httpfs')"

# ---------- runtime ----------
FROM python:3.12-slim AS runtime
RUN apt-get update && apt-get install -y --no-install-recommends libpq5 fonts-dejavu-core curl \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --system --gid 10001 app && useradd --system --uid 10001 --gid app --home /home/app --create-home app
COPY --from=deps /opt/venv /opt/venv
COPY --from=deps --chown=app:app /opt/duckdb-home/.duckdb /home/app/.duckdb
WORKDIR /app
COPY --chown=app:app backend/ ./
COPY --from=web --chown=app:app /web/dist /app/web
ENV PATH=/opt/venv/bin:$PATH PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    ENV=production WEB_DIST_DIR=/app/web STORAGE_LOCAL_PATH=/data/storage ANALYTICS_CACHE_DIR=/data/cache \
    MPLCONFIGDIR=/tmp/mpl HOME=/home/app
RUN mkdir -p /data/storage /data/cache && chown -R app:app /data
USER app
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=3s --start-period=20s --retries=3 CMD curl -fsS http://localhost:8000/api/healthz || exit 1
# api (default). Workers/beat override: `python -m app.worker` / `python -m app.beat`.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--workers", "4", "--proxy-headers", "--forwarded-allow-ips", "*", "--no-server-header"]

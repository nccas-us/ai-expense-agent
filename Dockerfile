# syntax=docker/dockerfile:1
# Production images (ADR-021), built on the server by docker-compose.prod.yml:
#   app    the API, the worker and one-shot commands (migrations, bootstrap-admin)
#   proxy  Caddy with the built web UI: HTTPS, static files, /api reverse proxy

# --- web UI bundle -------------------------------------------------------------------------
FROM node:22.23.3-alpine AS web-build
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
# CI type-checks and tests the UI; here only the bundle is needed.
RUN npx vite build

# --- Python wheels ---------------------------------------------------------------------------
FROM python:3.12.15-slim-bookworm AS python-build
WORKDIR /src
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
COPY pyproject.toml README.md ./
COPY app/ app/
RUN pip wheel --wheel-dir /wheels .

# --- app: API + worker -----------------------------------------------------------------------
FROM python:3.12.15-slim-bookworm AS app
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN --mount=type=bind,from=python-build,source=/wheels,target=/wheels \
    pip install /wheels/*.whl \
    && useradd --system --uid 10001 --home-dir /app --shell /usr/sbin/nologin app
WORKDIR /app
COPY alembic.ini ./
COPY migrations/ migrations/
# Mount points for the named volumes. A fresh volume copies this ownership, so the non-root
# user can write receipts and the rotated QuickBooks refresh token.
RUN mkdir -p var/storage var/qbo && chown -R app:app var
USER app
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/v1/health', timeout=4)"]
# No access log: query strings can carry OAuth codes (Caddy logs requests, with those removed).
CMD ["uvicorn", "--factory", "app.main:create_app", "--host", "0.0.0.0", "--port", "8000", \
     "--workers", "2", "--no-access-log", "--no-server-header"]

# --- proxy: Caddy + UI -----------------------------------------------------------------------
FROM caddy:2.11.7-alpine AS proxy
COPY deploy/Caddyfile /etc/caddy/Caddyfile
COPY --from=web-build /web/dist /srv

# ==============================================================================
# Nexus QuantOS Production Multi-Stage Dockerfile
# ==============================================================================
# Stage 1: React 19 / Vite 6 SPA build (Node.js/npm never enters runtime image)
# Stage 2: Python C-wheel & dependency build in isolated /opt/venv (no gcc in runtime)
# Stage 3: Collect only the code, demo inputs and built UI
# Stage 4: Non-root runtime (UID 10001) with quantos CLI, OpenMP & CJK fonts
# ==============================================================================

# ------------------------------------------------------------------------------
# Stage 1: Frontend SPA Build
# ------------------------------------------------------------------------------
FROM node:22-alpine AS frontend-builder
# vite.config.ts outputs to ../dist; building in /build/app places bundle at /build/dist
WORKDIR /build/app

COPY frontend/app/package*.json ./
RUN npm ci --no-audit --no-fund

COPY frontend/app/ ./
COPY frontend/vendor/ibm-plex-mono-latin-*-normal.woff2 /build/vendor/
RUN npm run build


# ------------------------------------------------------------------------------
# Stage 2: Python Dependency Wheel & Venv Build
# ------------------------------------------------------------------------------
FROM python:3.12-slim-bookworm AS python-builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

WORKDIR /build

RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    && rm -rf /var/lib/apt/lists/*

RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

COPY requirements.txt ./
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install --upgrade pip setuptools wheel && \
    pip install -r requirements.txt


# Stage 3. Assemble the small inputs on an empty filesystem. On copy-based
# storage drivers this avoids copying the Python environment for every directory.
FROM scratch AS app-files
COPY --from=frontend-builder /build/dist /app/frontend/dist

# Keep private workspace data and build dependencies out of the runtime.
COPY pyproject.toml README.md LICENSE app.py main.py cron_runner.py /app/
COPY core /app/core
COPY api /app/api
COPY taiwan_strategy /app/taiwan_strategy
COPY pipelines /app/pipelines
COPY scripts /app/scripts
COPY tools /app/tools
COPY config /app/config
COPY docker /app/docker
COPY examples /app/examples
COPY models /app/models
COPY frontend/market.html frontend/terminal.html frontend/terminal_*.js frontend/terminal_*.css frontend/index.html frontend/shared.css /app/frontend/
COPY frontend/vendor /app/frontend/vendor

# ------------------------------------------------------------------------------
# Stage 4: Non-Root Runtime
# ------------------------------------------------------------------------------
FROM python:3.12-slim-bookworm AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Taipei \
    QUANTOS_STRATEGY_DB_PATH=/app/data/strategy.db \
    PATH="/opt/venv/bin:$PATH"

WORKDIR /app

# Runtime dynamic libs, PID-1 signal reaper (tini), timezone DB, CJK fonts & CA certs
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    libgomp1 \
    curl \
    tini \
    tzdata \
    fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*

# Non-root service user (UID 10001)
RUN groupadd -g 10001 quantos && \
    useradd -u 10001 -g quantos -m -s /bin/bash quantos

# Copy compiled Python venv and React 19 production bundle (root-owned, read-only to UID 10001)
COPY --from=python-builder /opt/venv /opt/venv
COPY --from=app-files /app /app

# Install quantos CLI entry point into /opt/venv without network access;
# keep code & /opt/venv root-owned (read-only) and grant write ownership ONLY to mutable runtime dirs
# Git checkouts made with a restrictive umask still need to be readable by the service.
RUN chmod -R a+rX,go-w /app && \
    pip install --no-deps --no-build-isolation --no-cache-dir . && \
    chmod +x /app/docker/daily_cron.sh && \
    mkdir -p /app/data/cache /app/data/logs /app/data/results/daily_scan /app/logs /app/reports/charts /app/price_cache && \
    chown -R quantos:quantos /app/data /app/logs /app/reports /app/price_cache

USER quantos
EXPOSE 8501

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD curl -fsS http://localhost:8501/health || exit 1

ENTRYPOINT ["/usr/bin/tini", "--"]
CMD ["python", "main.py", "serve", "--host", "0.0.0.0", "--port", "8501"]

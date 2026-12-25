# ==============================================================================
# Nexus QuantOS Production Multi-Stage Dockerfile
# ==============================================================================
# Stage 1: React 19 / Vite 6 SPA build (Node.js/npm never enters runtime image)
# Stage 2: Python C-wheel & dependency build in isolated /opt/venv (no gcc in runtime)
# Stage 3: Minimal non-root runtime (UID 10001) with quantos CLI, OpenMP & CJK fonts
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
RUN npm run build


# ------------------------------------------------------------------------------
# Stage 2: Python Dependency Wheel & Venv Build
# ------------------------------------------------------------------------------
FROM python:3.15-slim-bookworm AS python-builder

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


# ------------------------------------------------------------------------------
# Stage 3: Minimal Non-Root Production Runtime
# ------------------------------------------------------------------------------
FROM python:3.15-slim-bookworm AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Taipei \
    PATH="/opt/venv/bin:$PATH"

WORKDIR /app

# Runtime dynamic libs, timezone DB, CJK fonts for 2K Matplotlib charts & CA certs
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    libgomp1 \
    curl \
    tzdata \
    fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*

# Non-root service user (UID 10001)
RUN groupadd -g 10001 quantos && \
    useradd -u 10001 -g quantos -m -s /bin/bash quantos

# Copy compiled Python venv and React 19 production bundle from builder stages
COPY --from=python-builder --chown=quantos:quantos /opt/venv /opt/venv
COPY --from=frontend-builder --chown=quantos:quantos /build/dist /app/frontend/dist

# Selective runtime COPY (zero frontend/app source bloat in runtime image layers)
COPY --chown=quantos:quantos pyproject.toml README.md app.py main.py cron_runner.py /app/
COPY --chown=quantos:quantos core /app/core
COPY --chown=quantos:quantos api /app/api
COPY --chown=quantos:quantos taiwan_strategy /app/taiwan_strategy
COPY --chown=quantos:quantos pipelines /app/pipelines
COPY --chown=quantos:quantos scripts /app/scripts
COPY --chown=quantos:quantos tools /app/tools
COPY --chown=quantos:quantos config /app/config
COPY --chown=quantos:quantos docker /app/docker
COPY --chown=quantos:quantos examples /app/examples
COPY --chown=quantos:quantos models /app/models
COPY --chown=quantos:quantos frontend/terminal.html frontend/terminal_fdc3.js frontend/index.html frontend/shared.css frontend/sw.js /app/frontend/
COPY --chown=quantos:quantos frontend/vendor /app/frontend/vendor

# Install quantos CLI entry point into /opt/venv without network access & ensure writable runtime dirs
RUN pip install --no-deps --no-build-isolation --no-cache-dir . && \
    chmod +x /app/docker/daily_cron.sh && \
    mkdir -p /app/data/cache /app/data/logs /app/data/results/daily_scan /app/logs /app/reports/charts /app/price_cache && \
    chown quantos:quantos /app && \
    chown -R quantos:quantos /app/data /app/logs /app/reports /app/price_cache /opt/venv

USER quantos
EXPOSE 8501

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD curl -fsS http://localhost:8501/health || exit 1

CMD ["python", "main.py", "serve", "--host", "0.0.0.0", "--port", "8501"]

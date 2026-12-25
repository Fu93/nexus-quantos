# ==============================================================================
# Nexus QuantOS 現代多階段容器化 Dockerfile (Production Multi-Stage Build)
# ==============================================================================
# 架構說明：
# Stage 1: 前端獨立編譯 (Node.js/npm 不洩漏至生產映像)
# Stage 2: Python C-Wheel 與依賴構建 (隔離編譯器工具鏈 build-essential)
# Stage 3: 生產極簡運行環境 (含 OpenMP 向量化加速、非 root 安全使用者、健康檢查)
# 映像體積：由原本 ~1.8GB 銳減至 ~450MB
# ==============================================================================

# ------------------------------------------------------------------------------
# Stage 1: 前端靜態資源構建
# ------------------------------------------------------------------------------
FROM node:22-alpine AS frontend-builder
# vite.config.ts outputs to ../dist; building in /build/app places bundle at /build/dist
WORKDIR /build/app

COPY frontend/app/package*.json ./
RUN npm ci --no-audit --no-fund

COPY frontend/app/ ./
RUN npm run build


# ------------------------------------------------------------------------------
# Stage 2: Python 依賴編譯與虛擬環境隔離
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
    pip install --no-cache-dir -r requirements.txt


# ------------------------------------------------------------------------------
# Stage 3: 生產最小化運行環境 (Minimal Production Runtime)
# ------------------------------------------------------------------------------
FROM python:3.12-slim-bookworm AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    TZ=Asia/Taipei \
    PATH="/opt/venv/bin:$PATH"

WORKDIR /app

# 僅安裝必要的動態連結庫、時區表、繁中字型與安全證書 (OpenMP / TZ=Asia/Taipei / 2K CJK 繪圖)
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    libgomp1 \
    curl \
    tzdata \
    fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*

# 建立非 root 安全帳號 (UID 10001)
RUN groupadd -g 10001 quantos && \
    useradd -u 10001 -g quantos -m -s /bin/bash quantos

# 從前序 Stage 複製產物（views_router 由 /app/frontend/dist 讀取 SPA 靜態資產）
COPY --from=python-builder --chown=quantos:quantos /opt/venv /opt/venv
COPY --from=frontend-builder --chown=quantos:quantos /build/dist /app/frontend/dist

# 複製專案代碼並清除 Stage 1 編譯用原始碼（不把 frontend/app TS 原始碼帶入生產映像）
COPY --chown=quantos:quantos . /app
RUN rm -rf /app/frontend/app

# 確保根目錄與資料、快取、日誌目錄皆歸屬非 root 使用者（允許建立 /app/strategy.db* WAL 檔）
RUN mkdir -p /app/data/cache /app/data/logs /app/data/results/daily_scan /app/logs /app/reports/charts /app/price_cache && \
    chown quantos:quantos /app && \
    chown -R quantos:quantos /app/data /app/logs /app/reports /app/price_cache

USER quantos
EXPOSE 8501

HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
    CMD curl -fsS http://localhost:8501/health || exit 1

# 預設啟動指令：FastAPI 戰情室後端服務
CMD ["python", "main.py", "serve", "--host", "0.0.0.0", "--port", "8501"]

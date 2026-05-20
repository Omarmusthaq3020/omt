# syntax=docker/dockerfile:1.7

# ---------- Stage 1: Build the React SPA ----------
FROM node:20-bookworm-slim AS frontend-builder

WORKDIR /workspace/frontend

# Install dependencies separately so node_modules can be cached.
COPY frontend/package.json frontend/package-lock.json* ./
RUN --mount=type=cache,target=/root/.npm \
    npm install --no-audit --no-fund

COPY frontend/ ./
RUN npm run build


# ---------- Stage 2: Python backend image ----------
FROM python:3.12-slim-bookworm AS runtime

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

# Install Azure CLI from Microsoft's apt repo, pinned to the last
# version that still supports `az login --access-token` for user
# tokens (≤ 2.70). Newer versions removed the flag with no equivalent
# for our flow. Technical debt: refactor
# backend/app/tools/assessment/service/script.py to use the Azure SDK
# directly so we can unpin and pick up CLI security updates.
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        curl ca-certificates gnupg lsb-release apt-transport-https \
        build-essential \
    && mkdir -p /etc/apt/keyrings \
    && curl -fsSL https://packages.microsoft.com/keys/microsoft.asc \
        | gpg --dearmor -o /etc/apt/keyrings/microsoft.gpg \
    && chmod go+r /etc/apt/keyrings/microsoft.gpg \
    && AZ_DIST=$(lsb_release -cs) \
    && echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/microsoft.gpg] https://packages.microsoft.com/repos/azure-cli/ ${AZ_DIST} main" \
        > /etc/apt/sources.list.d/azure-cli.list \
    && apt-get update \
    && AZ_INSTALLED=0 \
    && for ver in 2.70.0 2.69.0 2.68.0 2.67.0 2.66.0 2.65.0; do \
           if apt-get install -y "azure-cli=${ver}-1~${AZ_DIST}"; then \
               AZ_INSTALLED=1; break; \
           fi; \
       done \
    && if [ "$AZ_INSTALLED" -ne 1 ]; then echo "No supported azure-cli version available" >&2; exit 1; fi \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/* \
    && az version

WORKDIR /app

# Install Python dependencies first (better layer caching).
COPY backend/requirements.txt ./backend/requirements.txt
RUN pip install --upgrade pip && pip install -r ./backend/requirements.txt

# Copy backend source.
COPY backend ./backend
COPY .env.example ./.env.example

# Copy built frontend assets from stage 1.
COPY --from=frontend-builder /workspace/frontend/dist ./frontend/dist

# Runtime directory for caches (move_support_cache.json, etc.).
RUN mkdir -p /app/runtime

ENV APP_HOST=0.0.0.0 \
    APP_PORT=8000 \
    WEBSITES_PORT=8000 \
    PYTHONPATH=/app/backend

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD curl -fsS http://localhost:${WEBSITES_PORT:-8000}/healthz || exit 1

CMD ["sh", "-c", "uvicorn app.main:app --app-dir /app/backend --host 0.0.0.0 --port ${WEBSITES_PORT:-${APP_PORT:-8000}}"]

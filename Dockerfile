# syntax=docker/dockerfile:1
# Stage 1: build the React web app into src/codeatlas/api/static
FROM node:22-alpine AS ui
WORKDIR /build/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# Stage 2: the Python app (git is needed to read repositories)
FROM python:3.12-slim AS app
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    CODEATLAS_HOME=/data/workspace \
    CODEATLAS_ROOTS=/repos:/data/demo-data
RUN apt-get update \
 && apt-get install -y --no-install-recommends git \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
COPY --from=ui /build/src/codeatlas/api/static ./src/codeatlas/api/static
RUN pip install --no-cache-dir . \
 && useradd --create-home --uid 10001 atlas \
 && mkdir -p /data /repos && chown atlas /data
COPY scripts ./scripts
COPY scripts/docker-entrypoint.sh /usr/local/bin/codeatlas-entrypoint
USER atlas
# Repositories mounted from the host may be owned by another user.
RUN git config --global --add safe.directory '*'
VOLUME ["/data"]
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=3s CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/api/health')"
ENTRYPOINT ["codeatlas-entrypoint"]

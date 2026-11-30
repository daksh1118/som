# syntax=docker/dockerfile:1.7
# SOM Polypharmacy backend image: agent-api (default) and event-worker (same image, other command).
# Multi-stage: uv resolves from uv.lock (exact versions); the runtime is slim, non-root, with no
# build tools, no shell use at runtime and a read-only root filesystem (set in Helm).
# TODO(ops): pin base images by digest (Renovate keeps digests current).

FROM python:3.12-slim-bookworm AS build
COPY --from=ghcr.io/astral-sh/uv:0.11.33 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_FROZEN=1 UV_PYTHON_DOWNLOADS=never
WORKDIR /app
COPY pyproject.toml uv.lock README.md ./
RUN uv sync --no-dev --no-install-project
COPY services ./services
COPY knowledge_base ./knowledge_base
COPY migrations ./migrations
COPY alembic.ini ./
RUN uv sync --no-dev

FROM python:3.12-slim-bookworm AS runtime
LABEL org.opencontainers.image.title="som-polypharmacy" \
      org.opencontainers.image.description="SOM Polypharmacy Safety Agent (clinical decision support; not for autonomous use)" \
      org.opencontainers.image.source="https://github.com/TODO-org/som-polypharmacy"
RUN groupadd --system --gid 10001 som && useradd --system --uid 10001 --gid som --no-create-home som \
    && apt-get update && apt-get upgrade -y --no-install-recommends && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY --from=build --chown=root:root /app /app
# The synthetic fixture is never shipped in the production image (ADR-0004).
RUN rm -rf /app/knowledge_base/fixtures
ENV PATH="/app/.venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    SOM_ENVIRONMENT=production SOM_KB__ALLOW_SYNTHETIC=false SOM_KB__SOURCE=database \
    SOM_SERVER_WORKERS=2 PROMETHEUS_MULTIPROC_DIR=/tmp/prometheus
USER 10001:10001
EXPOSE 8000 9100
HEALTHCHECK --interval=15s --timeout=3s --retries=3 \
    CMD ["python", "-c", "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health/live', timeout=2).status == 200 else 1)"]
# Event worker: command ["python", "-m", "services.event_worker"]. Migrations: ["alembic", "upgrade", "head"].
CMD ["python", "-m", "services.agent_api.serve"]

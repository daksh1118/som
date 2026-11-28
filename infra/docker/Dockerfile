# syntax=docker/dockerfile:1.7
# Multi-stage build: uv resolves from uv.lock (exact versions), runtime is slim + non-root.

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
RUN groupadd --system --gid 10001 som && useradd --system --uid 10001 --gid som --no-create-home som
WORKDIR /app
COPY --from=build --chown=som:som /app /app
ENV PATH="/app/.venv/bin:$PATH" PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    SOM_ENVIRONMENT=production SOM_KB__ALLOW_SYNTHETIC=false
USER 10001:10001
# Phase 3 replaces this with the agent-api server (gunicorn + uvicorn workers).
ENTRYPOINT ["som-kb"]
CMD ["--help"]

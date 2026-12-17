# syntax=docker/dockerfile:1

FROM python:3.12-slim AS builder

COPY --from=ghcr.io/astral-sh/uv:0.5 /uv /uvx /bin/

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy

COPY pyproject.toml uv.lock README.md ./
RUN uv sync --frozen --no-install-project --no-dev

COPY src/ src/
RUN uv sync --frozen --no-dev

# ---------------------------------------------------------------------------
FROM python:3.12-slim AS runtime

RUN groupadd --system painradar && useradd --system --gid painradar --create-home painradar

WORKDIR /app
ENV PATH="/app/.venv/bin:$PATH" PYTHONUNBUFFERED=1

COPY --from=builder /app/.venv /app/.venv
COPY --from=builder /app/src /app/src
COPY alembic.ini ./
COPY alembic/ alembic/
COPY config/ config/

RUN mkdir -p /app/data/backups && chown -R painradar:painradar /app/data

USER painradar

HEALTHCHECK --interval=60s --timeout=10s --start-period=120s --retries=3 \
  CMD ["painradar", "health"]

CMD ["sh", "-c", "alembic upgrade head && exec painradar run"]

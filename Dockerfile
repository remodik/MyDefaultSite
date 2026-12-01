FROM ghcr.io/astral-sh/uv:0.13.10 AS uv
FROM docker.io/library/python:3.12-slim

WORKDIR /app

COPY --from=uv /uv /usr/local/bin/uv
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project --no-cache --python /usr/local/bin/python

COPY backend/ backend/
COPY alembic/ alembic/
COPY alembic.ini ./

RUN groupadd --system appuser \
    && useradd --system --gid appuser --create-home appuser \
    && install -d -o appuser -g appuser /app/backend/data /app/uploads

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONPATH="/app/backend" \
    PYTHONUNBUFFERED=1 \
    DATABASE_URL="sqlite+aiosqlite:////app/backend/data/projects.db"

USER appuser
EXPOSE 8000
CMD ["sh", "-c", "alembic upgrade head && PORT=\"${PORT:-8000}\" exec python -m server"]

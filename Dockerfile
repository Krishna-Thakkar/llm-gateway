# One image for every Python service. The command in the compose file decides which one runs.
FROM python:3.13-slim-trixie AS model
# The model changes less often than anything else, so its download is almost never repeated.
COPY src/tomato/gateway/cache/download.py /
RUN python /download.py /model

FROM ghcr.io/astral-sh/uv:python3.13-trixie-slim AS build
WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never
COPY pyproject.toml uv.lock README.md ./
# Dependencies change less often than the code, so they get their own layer.
RUN uv sync --locked --no-dev --no-install-project
COPY src ./src
RUN uv sync --locked --no-dev --no-editable

FROM python:3.13-slim-trixie
WORKDIR /app
RUN useradd --system tomato
COPY --from=model /model ./models/potion-multilingual-128M
COPY --from=build /app/.venv ./.venv
COPY alembic.ini ./
COPY migrations ./migrations
ENV PATH=/app/.venv/bin:$PATH PYTHONUNBUFFERED=1
USER tomato

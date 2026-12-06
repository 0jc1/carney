# syntax=docker/dockerfile:1.7

# --- Web UI: static SvelteKit build -------------------------------------------------------
FROM node:24-alpine AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN --mount=type=cache,target=/root/.npm npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

# --- Python app: API server and worker ----------------------------------------------------
FROM python:3.12-slim AS app
COPY --from=ghcr.io/astral-sh/uv:0.12 /uv /bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv \
    PYTHONUNBUFFERED=1
WORKDIR /app

# Dependencies first, so code changes don't reinstall them.
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev --no-install-project
COPY README.md LICENSE ./
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev

COPY --from=web /web/build ./web/build

RUN useradd --system --uid 1000 --home-dir /app carney \
    && mkdir -p /data \
    && chown carney:carney /data
ENV PATH=/app/.venv/bin:$PATH \
    CARNEY_SERVER__STATIC_DIR=/app/web/build \
    CARNEY_GENERAL__DATA_DIR=/data
USER carney
VOLUME ["/data"]
EXPOSE 8000
CMD ["carney", "serve"]

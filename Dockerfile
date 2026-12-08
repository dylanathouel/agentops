# One image for both processes: the API (default command) and the MCP server
# (`python -m agentops.mcp_server`). Pattern from the uv Docker guide:
# dependencies in their own cached layer, non-editable install, and only the
# virtual environment is copied to the runtime stage (no uv, no build tools).

# ---- build stage --------------------------------------------------------------
FROM python:3.12-slim AS builder
COPY --from=ghcr.io/astral-sh/uv:0.11.19 /uv /uvx /bin/

# Compile .pyc at build time (faster start), copy files out of the cache mount,
# use the image's Python (same path in both stages), no dev dependencies.
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=0 \
    UV_NO_DEV=1

WORKDIR /app

# 1. Dependencies only: this layer is rebuilt only when uv.lock changes.
RUN --mount=type=cache,target=/root/.cache/uv \
    --mount=type=bind,source=uv.lock,target=uv.lock \
    --mount=type=bind,source=pyproject.toml,target=pyproject.toml \
    uv sync --locked --no-install-project --no-editable

# 2. The project itself.
COPY pyproject.toml uv.lock README.md ./
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-editable

# ---- runtime stage --------------------------------------------------------------
FROM python:3.12-slim

# Non-root user with a fixed uid, so Kubernetes can enforce runAsNonRoot.
RUN groupadd --system --gid 10001 app \
    && useradd --system --uid 10001 --gid app --create-home --home-dir /home/app app

WORKDIR /app
# Owned by root, so the application user cannot modify its own code.
COPY --from=builder /app/.venv /app/.venv
COPY alembic.ini policies.yaml ./
COPY migrations ./migrations

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    HOME=/home/app

USER 10001
EXPOSE 8080 8081
CMD ["uvicorn", "agentops.api.main:app", "--host", "0.0.0.0", "--port", "8080"]

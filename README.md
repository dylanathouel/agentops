# AgentOps

Agent platform for engineering teams (work in progress — full README in a later phase).

## Quick start (dev)

```bash
docker compose up -d                       # PostgreSQL on localhost:5440
cp .env.example .env
uv run alembic upgrade head                # create tables
uv run python -m agentops.db.seed          # load demo data (idempotent)
uv run uvicorn agentops.api.main:app --port 8080
curl localhost:8080/readyz
```

## Checks

```bash
uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest --cov=agentops
```

"""Kubernetes-style health endpoints.

- /healthz (liveness): "is the process alive?" No dependency is checked, so a
  database outage never makes Kubernetes restart healthy API pods.
- /readyz (readiness): "can this pod serve traffic?" Checks the database; while
  it fails, Kubernetes stops routing requests to the pod but does not kill it.
"""

from fastapi import APIRouter, Request, Response, status

from agentops.db.engine import database_is_ready

router = APIRouter(tags=["health"])


@router.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/readyz")
async def readyz(request: Request, response: Response) -> dict[str, str]:
    if not await database_is_ready(request.app.state.engine):
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return {"status": "unavailable", "database": "down"}
    return {"status": "ok", "database": "up"}

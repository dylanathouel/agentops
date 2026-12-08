"""The web UI: one static page that drives the runs API (no build step, no framework).

The page only calls the public endpoints (POST /runs, GET /runs/{id}, approve,
reject, audit), so it adds no business logic. Text written by the models is
inserted with `textContent`, never as HTML; the Content-Security-Policy below
is a second layer: only this origin's own script and styles can run.
"""

from pathlib import Path

from fastapi import APIRouter
from fastapi.responses import FileResponse

STATIC_DIR = Path(__file__).parent / "static"

CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; connect-src 'self'; "
    "img-src 'self' data:; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)

router = APIRouter(tags=["ui"])


@router.get("/", include_in_schema=False)
async def index() -> FileResponse:
    return FileResponse(
        STATIC_DIR / "index.html",
        headers={"Content-Security-Policy": CSP, "X-Content-Type-Options": "nosniff"},
    )

"""Liveness and readiness probes."""

from fastapi import APIRouter, Request, Response, status

from app.database import Database
from app.schemas import HealthResponse, ReadinessChecks, ReadinessResponse

router = APIRouter(tags=["health"])


@router.get("/health", summary="Liveness: the process is serving requests")
async def health() -> HealthResponse:
    return HealthResponse(status="ok")


@router.get(
    "/ready",
    summary="Readiness: the database is initialised and answering queries",
    responses={
        status.HTTP_503_SERVICE_UNAVAILABLE: {
            "model": ReadinessResponse,
            "description": "Not ready; the body says which check failed",
        }
    },
)
def ready(request: Request, response: Response) -> ReadinessResponse:
    # Regular `def`: the SQLite query blocks, so FastAPI runs it in the thread pool.
    database: Database | None = getattr(request.app.state, "database", None)
    if database is not None and database.is_ready():
        return ReadinessResponse(status="ready", checks=ReadinessChecks(database="ok"))
    response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return ReadinessResponse(status="unavailable", checks=ReadinessChecks(database="unavailable"))

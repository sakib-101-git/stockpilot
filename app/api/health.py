from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from redis.asyncio import Redis
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.session import get_session

router = APIRouter(tags=["health"])


# HEAD as well as GET: uptime monitors and some hosting health probes send
# HEAD, which previously got a 405 from a perfectly healthy API.
@router.api_route("/health", methods=["GET", "HEAD"])
async def health() -> dict:
    """Liveness: the process is up."""
    return {"status": "ok"}


async def _check_database(session: AsyncSession) -> str:
    try:
        await session.execute(text("SELECT 1"))
    except Exception:
        return "unavailable"
    return "ok"


async def _check_redis() -> str:
    try:
        redis = Redis.from_url(settings.redis_url, socket_connect_timeout=3, socket_timeout=3)
    except Exception:
        return "unavailable"
    try:
        await redis.ping()
    except Exception:
        return "unavailable"
    finally:
        await redis.aclose()
    return "ok"


@router.api_route("/health/ready", methods=["GET", "HEAD"])
async def ready(session: AsyncSession = Depends(get_session)) -> JSONResponse:
    """Readiness: the dependencies this deployment actually uses are reachable.

    Reports each dependency separately, so a failure says which one is down.
    Redis only carries Celery jobs, so with INLINE_TASKS on (no worker, as on
    the free hosted deployment) it is reported but does not fail readiness.
    """
    checks = {"database": await _check_database(session), "redis": await _check_redis()}
    if settings.inline_tasks and checks["redis"] != "ok":
        checks["redis"] = "not used (INLINE_TASKS is on)"
    required = ["database"] if settings.inline_tasks else ["database", "redis"]

    is_ready = all(checks[name] == "ok" for name in required)
    return JSONResponse(
        status_code=200 if is_ready else 503,
        content={"status": "ready" if is_ready else "unavailable", "checks": checks},
    )

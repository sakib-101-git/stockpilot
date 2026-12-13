"""Admin-only endpoints for automated, cross-tenant operations — not
reachable by any regular user's JWT. Protected by a shared secret
(ADMIN_JOB_SECRET), checked via a header, meant to be called only by a
trusted automated caller (the scheduled .github/workflows/nightly.yml
workflow in production) or by the project owner by hand.
"""

import hmac

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, EmailStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.db.models import User
from app.db.session import get_session

router = APIRouter(prefix="/admin", tags=["admin"])


def _check_admin_secret(x_admin_secret: str | None) -> None:
    if not settings.admin_job_secret:
        raise HTTPException(
            status_code=503, detail="admin endpoints are not configured on this deployment"
        )
    # Constant-time comparison, so response timing can't leak the secret.
    if x_admin_secret is None or not hmac.compare_digest(
        x_admin_secret.encode(), settings.admin_job_secret.encode()
    ):
        raise HTTPException(status_code=401, detail="invalid admin secret")


@router.post("/run-nightly-job")
async def run_nightly_job(x_admin_secret: str | None = Header(default=None)) -> dict:
    _check_admin_secret(x_admin_secret)

    from workers.tasks_forecast import DEFAULT_CALENDAR_PATH, _run_nightly_forecasts_async

    result = await _run_nightly_forecasts_async(DEFAULT_CALENDAR_PATH)
    return {"results": result}


class SeedDemoRequest(BaseModel):
    email: EmailStr


@router.post("/seed-demo")
async def seed_demo(
    body: SeedDemoRequest,
    x_admin_secret: str | None = Header(default=None),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Fill an existing, empty account's shop with invented demo data, then
    generate its first forecasts, so a fresh deployment has something to show.
    """
    _check_admin_secret(x_admin_secret)

    from app.services.demo_data import seed_demo_tenant
    from workers.tasks_forecast import DEFAULT_CALENDAR_PATH, generate_forecasts_for_tenant

    user = await session.scalar(select(User).where(User.email == body.email.lower()))
    if user is None:
        raise HTTPException(status_code=404, detail="no user with that email")
    tenant_id = user.tenant_id

    try:
        seeded = await seed_demo_tenant(session, tenant_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from None

    forecasts = await generate_forecasts_for_tenant(session, tenant_id, DEFAULT_CALENDAR_PATH)
    return {"tenant_id": str(tenant_id), **seeded, "forecasts": forecasts}

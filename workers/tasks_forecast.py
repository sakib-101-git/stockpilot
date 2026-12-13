"""Nightly forecast generation: trains on real stock_movements history,
registers the model via MLflow, and writes Forecast rows for the next
28 days per product.

Price and zero-sale-day simplifications: see app/services/forecast_data.py.
"""

import uuid
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pandas as pd
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Forecast, Tenant
from app.services.drift import check_drift
from app.services.forecast_data import load_tenant_history
from ml.calendar import build_calendar
from ml.features import calendar_features, training_table
from ml.lgbm import fit
from ml.lgbm import forecast_future as lgbm_forecast_future
from ml.quantiles import fit_quantile
from ml.registry import (
    champion_version,
    log_and_register,
    promote_to_champion,
    tenant_model_name,
)
from workers.celery_app import celery_app, run_async

HORIZON = 28
MIN_HISTORY = 56
DEFAULT_FIRST_ORIGIN = 100
DEFAULT_STRIDE = 7
DEFAULT_CALENDAR_PATH = (
    Path(__file__).resolve().parents[1] / "data" / "processed" / "calendar.parquet"
)


async def _set_tenant(session: AsyncSession, tenant_id: uuid.UUID) -> None:
    await session.execute(
        text("SELECT set_config('app.current_tenant', :tenant_id, true)"),
        {"tenant_id": str(tenant_id)},
    )


def align_calendar(calendar_path, first_day: date, n_days: int) -> pd.DataFrame:
    """Calendar features indexed 1..n_days, aligned to the tenant's actual first_day.

    Works for any dates: the M5 calendar file is used where it exists and
    covers a date, and the rest is built from the dates themselves (see
    ml/calendar.py). Previously this raised for any date outside M5's
    2011-2016 range, and failed outright where the file was absent, as it
    is in the deployed API image.
    """
    return calendar_features(build_calendar(first_day, n_days, calendar_path))


def train_point_model(
    history,
    states: list[str],
    calendar_path,
    horizon: int = HORIZON,
    first_origin: int = DEFAULT_FIRST_ORIGIN,
    stride: int = DEFAULT_STRIDE,
):
    """Fit the weighted point-forecast model on a tenant's full history.

    Returns (model, training_table). Shared by the nightly job and by the
    explain endpoint, which retrains when no registered model is available
    (a free-tier container loses its local MLflow store on every restart).
    """
    cal_train = align_calendar(calendar_path, history.first_day, history.n_days)
    table = training_table(
        history.values,
        history.prices,
        cal_train,
        states,
        cutoff=history.n_days,
        horizon=horizon,
        stride=stride,
        first_origin=first_origin,
    )
    return fit(table, weighted=True), table


async def generate_forecasts_for_tenant(
    session: AsyncSession,
    tenant_id: uuid.UUID,
    calendar_path,
    horizon: int = HORIZON,
    min_history: int = MIN_HISTORY,
    first_origin: int = DEFAULT_FIRST_ORIGIN,
    stride: int = DEFAULT_STRIDE,
) -> int:
    """Train, register, and forecast for one tenant. Returns the number of
    Forecast rows written. Raises ValueError if there is not enough history.
    """
    await _set_tenant(session, tenant_id)

    tenant = await session.get(Tenant, tenant_id)
    if tenant is None:
        raise ValueError(f"tenant {tenant_id} not found")

    history = await load_tenant_history(session, tenant_id)
    required_days = max(min_history, first_origin) + horizon
    if history.n_days < required_days:
        raise ValueError(
            f"tenant {tenant_id} has {history.n_days} days of history, "
            f"need at least {required_days}"
        )

    states = [tenant.state or "CA"] * len(history.product_ids)
    model, table = train_point_model(
        history, states, calendar_path, horizon=horizon, first_origin=first_origin, stride=stride
    )
    model_name = tenant_model_name(tenant_id)
    origin = history.n_days
    version = log_and_register(
        model,
        params={"tenant_id": str(tenant_id), "origin": origin, "weighted": True},
        metrics={},
        run_name=f"tenant-{tenant_id}-{datetime.now(UTC).isoformat()}",
        model_name=model_name,
    )
    promote_to_champion(version, model_name)
    model_version = champion_version(model_name)

    # Calendar for the forecast horizon must extend past the training data's
    # own range, up to origin + horizon, unlike cal_train above.
    cal_forecast = align_calendar(calendar_path, history.first_day, history.n_days + horizon)

    point, keep = lgbm_forecast_future(
        model, history.values, history.prices, cal_forecast, states, origin, horizon, min_history
    )

    upper_model = fit_quantile(table, q=0.9, weighted=False)
    upper, _ = lgbm_forecast_future(
        upper_model,
        history.values,
        history.prices,
        cal_forecast,
        states,
        origin,
        horizon,
        min_history,
    )

    eligible_ids = [history.product_ids[i] for i in keep]

    written = 0
    for row_i, product_id in enumerate(eligible_ids):
        for h in range(horizon):
            target_date = history.first_day + timedelta(days=origin + h)
            session.add(
                Forecast(
                    tenant_id=tenant_id,
                    product_id=product_id,
                    target_date=target_date,
                    point_estimate=round(float(max(0, point[row_i, h])), 2),
                    upper_bound=round(float(max(0, upper[row_i, h])), 2),
                    model_version=model_version,
                )
            )
            written += 1
    await session.commit()
    return written


async def _run_nightly_forecasts_async(calendar_path: Path) -> dict[str, int]:
    import time

    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.core import metrics
    from app.core.config import settings
    from app.core.logging import get_logger, log_with_fields

    logger = get_logger("stockpilot.nightly")

    engine = create_async_engine(settings.database_url, pool_pre_ping=True)
    results: dict[str, int] = {}
    try:
        session_maker = async_sessionmaker(engine, expire_on_commit=False)
        async with session_maker() as session:
            tenants = (await session.execute(select(Tenant))).scalars().all()

        for tenant in tenants:
            async with session_maker() as session:
                await _set_tenant(session, tenant.id)
                try:
                    drift = await check_drift(session, tenant.id)
                    metrics.drift_share.labels(tenant_id=str(tenant.id)).observe(drift.drift_share)
                    log_with_fields(
                        logger,
                        30 if drift.is_significant else 20,  # WARNING if drifted, else INFO
                        "drift check completed",
                        tenant_id=str(tenant.id),
                        tenant_name=tenant.name,
                        drift_share=drift.drift_share,
                        drifted_columns=drift.drifted_columns,
                        is_significant=drift.is_significant,
                    )
                except ValueError as exc:
                    log_with_fields(
                        logger,
                        20,
                        "drift check skipped",
                        tenant_id=str(tenant.id),
                        tenant_name=tenant.name,
                        reason=str(exc),
                    )

            async with session_maker() as session:
                start = time.monotonic()
                try:
                    written = await generate_forecasts_for_tenant(session, tenant.id, calendar_path)
                    duration_ms = round((time.monotonic() - start) * 1000, 1)
                    results[str(tenant.id)] = written
                    metrics.forecast_generation_seconds.labels(
                        tenant_id=str(tenant.id), outcome="success"
                    ).observe(duration_ms / 1000)
                    log_with_fields(
                        logger,
                        20,
                        "forecast generation succeeded",
                        tenant_id=str(tenant.id),
                        tenant_name=tenant.name,
                        rows_written=written,
                        duration_ms=duration_ms,
                    )
                except Exception as exc:
                    duration_ms = round((time.monotonic() - start) * 1000, 1)
                    results[str(tenant.id)] = -1
                    metrics.forecast_generation_seconds.labels(
                        tenant_id=str(tenant.id), outcome="failure"
                    ).observe(duration_ms / 1000)
                    log_with_fields(
                        logger,
                        40,  # ERROR
                        "forecast generation failed",
                        tenant_id=str(tenant.id),
                        tenant_name=tenant.name,
                        error=str(exc),
                        duration_ms=duration_ms,
                    )
    finally:
        await engine.dispose()
    return results


@celery_app.task(name="workers.run_nightly_forecasts")
def run_nightly_forecasts() -> dict[str, int]:
    """Celery entry point. Generates forecasts for every tenant, nightly."""
    return run_async(_run_nightly_forecasts_async(DEFAULT_CALENDAR_PATH))

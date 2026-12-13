"""Per-forecast feature explanations using SHAP.

Computed on demand against the champion model, not pre-stored — SHAP on a
single row is fast, and storing per-row explanations for every forecast
would multiply the forecasts table's size for data rarely looked at.
"""

import numpy as np
import pandas as pd
import shap

from ml.features import FEATURE_COLUMNS


def explain_row(model, feature_row: pd.Series) -> list[dict]:
    """SHAP values for one feature row, sorted by absolute impact, descending.

    `feature_row` must have exactly FEATURE_COLUMNS' columns, in a single-row
    DataFrame-compatible Series (e.g. one row from build_forecast_rows).
    """
    explainer = shap.TreeExplainer(model)
    row_df = feature_row[FEATURE_COLUMNS].to_frame().T
    shap_values = explainer.shap_values(row_df)

    values = np.asarray(shap_values).reshape(-1)
    contributions = [
        {"feature": col, "value": float(feature_row[col]), "impact": float(val)}
        for col, val in zip(FEATURE_COLUMNS, values, strict=True)
    ]
    contributions.sort(key=lambda c: abs(c["impact"]), reverse=True)
    return contributions


async def explain_forecast(session, tenant_id, product_id, target_date, calendar_path):
    """Rebuild the feature row for one (product, target_date) forecast and explain it.

    Loads the current champion model and tenant history fresh — this is a
    read-only, on-demand operation, not something the nightly task needs.
    """
    from app.db.models import Product, Tenant
    from app.services.forecast_data import load_tenant_history
    from ml.features import build_forecast_rows
    from workers.tasks_forecast import align_calendar

    product = await session.get(Product, product_id)
    if product is None or product.tenant_id != tenant_id:
        raise ValueError("product not found for this tenant")

    tenant = await session.get(Tenant, tenant_id)
    history = await load_tenant_history(session, tenant_id)
    if product_id not in history.product_ids:
        raise ValueError("no history available for this product")

    origin = history.n_days
    target_day_number = (target_date - history.first_day).days + 1
    horizon_h = target_day_number - origin
    if horizon_h < 1:
        raise ValueError("target_date is not in the future relative to the tenant's history")

    cal = align_calendar(calendar_path, history.first_day, origin + horizon_h)
    states = [tenant.state or "CA"] * len(history.product_ids)

    rows = build_forecast_rows(
        history.values, history.prices, cal, states, origin=origin, horizon=horizon_h
    )
    product_row_idx = history.product_ids.index(product_id)
    row = rows[(rows["series_idx"] == product_row_idx) & (rows["h"] == horizon_h)]
    if row.empty:
        raise ValueError("could not rebuild the feature row (insufficient history)")

    model = _tenant_model(tenant_id, history, states, calendar_path)
    return explain_row(model, row.iloc[0])


# Models retrained on demand, keyed by tenant and the exact history they saw,
# so repeated "explain" clicks don't retrain every time.
_retrained: dict[tuple, object] = {}


def _tenant_model(tenant_id, history, states, calendar_path):
    """This tenant's registered champion, or a model retrained on the same
    history when none is registered (the nightly job has not run yet, or a
    free-tier container restarted and lost its local MLflow store).

    Only ever this tenant's own model: the registry keeps one model per
    tenant, so another shop's champion can't be picked up here.
    """
    from ml.registry import load_champion, tenant_model_name
    from workers.tasks_forecast import train_point_model

    try:
        return load_champion(tenant_model_name(tenant_id))
    except Exception:
        pass

    key = (str(tenant_id), history.first_day, history.n_days, len(history.product_ids))
    if key not in _retrained:
        _retrained.clear()  # keep at most one retrained model in memory
        model, _ = train_point_model(history, states, calendar_path)
        _retrained[key] = model
    return _retrained[key]

"""Thin wrapper around MLflow's tracking and model registry.

Uses aliases (not the deprecated "stages" concept) to mark which registered
model version is currently in production use — see docs/decisions for why,
confirmed against the actual installed MLflow version (3.16.1) in Week 8's
exploratory notebook work.
"""

import os
from pathlib import Path

import mlflow
import mlflow.lightgbm
from mlflow import MlflowClient

MODEL_NAME = "stockpilot-point-forecast"
CHAMPION_ALIAS = "champion"
ROOT = Path(__file__).resolve().parents[1]
TRACKING_DB = ROOT / "mlflow.db"
# Read once, at import: mlflow.set_tracking_uri() writes MLFLOW_TRACKING_URI
# back into the environment, so reading it later would just return whatever
# this process last set rather than the deployment's own setting.
CONFIGURED_TRACKING_URI = os.environ.get("MLFLOW_TRACKING_URI")

_configured = False


def tenant_model_name(tenant_id) -> str:
    """One registered model per tenant, so one shop's champion alias can never
    point at a model trained on another shop's sales."""
    return f"{MODEL_NAME}-{tenant_id}"


def _configure() -> None:
    global _configured
    if _configured:
        return
    # MLFLOW_TRACKING_URI lets a deployment point at durable storage; the
    # default local SQLite file is lost whenever a free-tier container restarts.
    mlflow.set_tracking_uri(CONFIGURED_TRACKING_URI or f"sqlite:///{TRACKING_DB}")
    mlflow.set_experiment("stockpilot-forecast")
    _configured = True


def log_and_register(
    model, params: dict, metrics: dict, run_name: str, model_name: str = MODEL_NAME
) -> int:
    """Log a training run and register the model as a new version. Returns the version number."""
    _configure()
    with mlflow.start_run(run_name=run_name) as run:
        for key, value in params.items():
            mlflow.log_param(key, value)
        for key, value in metrics.items():
            mlflow.log_metric(key, value)
        mlflow.lightgbm.log_model(model, artifact_path="model", registered_model_name=model_name)
        run_id = run.info.run_id

    client = MlflowClient()
    versions = client.search_model_versions(f"run_id='{run_id}'")
    if not versions:
        raise RuntimeError(f"model was logged but no version found for run {run_id}")
    return int(versions[0].version)


def promote_to_champion(version: int, model_name: str = MODEL_NAME) -> None:
    """Mark a registered model version as the one the nightly job should use."""
    _configure()
    client = MlflowClient()
    client.set_registered_model_alias(model_name, CHAMPION_ALIAS, version)


def load_champion(model_name: str = MODEL_NAME):
    """Load whatever model version currently holds the champion alias."""
    _configure()
    return mlflow.lightgbm.load_model(f"models:/{model_name}@{CHAMPION_ALIAS}")


def champion_version(model_name: str = MODEL_NAME) -> int:
    """The version number currently aliased as champion, for recording on Forecast rows."""
    _configure()
    client = MlflowClient()
    mv = client.get_model_version_by_alias(model_name, CHAMPION_ALIAS)
    return int(mv.version)

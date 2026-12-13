import pytest

from app.core.config import settings
from ml import registry
from tests.helpers import login_headers, register

SECRET = "test-admin-secret"


@pytest.fixture
def admin_secret(monkeypatch):
    monkeypatch.setattr(settings, "admin_job_secret", SECRET)


@pytest.fixture(autouse=True)
def isolated_mlflow(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "TRACKING_DB", tmp_path / "mlflow.db")
    monkeypatch.setattr(registry, "_configured", False)


async def test_admin_endpoints_are_off_without_a_configured_secret(client, monkeypatch) -> None:
    monkeypatch.setattr(settings, "admin_job_secret", "")
    response = await client.post("/admin/run-nightly-job", headers={"X-Admin-Secret": "x"})
    assert response.status_code == 503


@pytest.mark.parametrize("headers", [{}, {"X-Admin-Secret": "wrong"}])
async def test_admin_endpoints_reject_a_missing_or_wrong_secret(
    client, admin_secret, headers
) -> None:
    response = await client.post("/admin/run-nightly-job", headers=headers)
    assert response.status_code == 401


async def test_seed_demo_for_an_unknown_email_is_404(client, admin_secret) -> None:
    response = await client.post(
        "/admin/seed-demo",
        json={"email": "nobody@example.com"},
        headers={"X-Admin-Secret": SECRET},
    )
    assert response.status_code == 404


async def test_seed_demo_fills_the_shop_and_makes_forecasts(client, admin_secret) -> None:
    await register(client, "Demo Shop", "Demo-Owner@example.com")

    response = await client.post(
        "/admin/seed-demo",
        json={"email": "demo-owner@example.com"},
        headers={"X-Admin-Secret": SECRET},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["products"] > 0
    assert body["forecasts"] > 0

    # The owner now sees forecasts on the dashboard's summary endpoint.
    headers = await login_headers(client, "demo-owner@example.com")
    summary = await client.get("/forecasts/summary", headers=headers)
    assert summary.status_code == 200
    assert len(summary.json()) == body["products"]

    # A second run is refused rather than doubling the data.
    again = await client.post(
        "/admin/seed-demo",
        json={"email": "demo-owner@example.com"},
        headers={"X-Admin-Secret": SECRET},
    )
    assert again.status_code == 409

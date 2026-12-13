from httpx import ASGITransport, AsyncClient

from app.main import app


async def test_health_returns_ok() -> None:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_health_answers_head_requests() -> None:
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.head("/health")

    assert response.status_code == 200


async def test_ready_reports_each_dependency(client) -> None:
    response = await client.get("/health/ready")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ready"
    assert body["checks"] == {"database": "ok", "redis": "ok"}


async def test_ready_ignores_redis_when_tasks_run_inline(client, monkeypatch) -> None:
    from app.api import health
    from app.core.config import settings

    async def redis_down() -> str:
        return "unavailable"

    monkeypatch.setattr(health, "_check_redis", redis_down)
    monkeypatch.setattr(settings, "inline_tasks", True)

    response = await client.get("/health/ready")

    assert response.status_code == 200
    assert response.json()["checks"]["redis"] == "not used (INLINE_TASKS is on)"


async def test_ready_fails_when_redis_is_needed_and_down(client, monkeypatch) -> None:
    from app.api import health
    from app.core.config import settings

    async def redis_down() -> str:
        return "unavailable"

    monkeypatch.setattr(health, "_check_redis", redis_down)
    monkeypatch.setattr(settings, "inline_tasks", False)

    response = await client.get("/health/ready")

    assert response.status_code == 503
    assert response.json()["checks"] == {"database": "ok", "redis": "unavailable"}

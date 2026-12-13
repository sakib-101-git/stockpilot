import uuid
from datetime import date

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from app.db.models import MovementType, Product, ProductSupplier, StockMovement
from app.services.demo_data import DEMO_CATALOG, DEMO_DAYS, plan_demo_shop, seed_demo_tenant
from tests.helpers import register

END_DAY = date(2026, 6, 30)


def test_plan_covers_every_catalog_product_for_every_day() -> None:
    plans = plan_demo_shop(END_DAY)
    assert [p.sku for p in plans] == [row[0] for row in DEMO_CATALOG]
    assert all(len(p.daily_sales) == DEMO_DAYS for p in plans)


def test_plan_is_deterministic() -> None:
    assert plan_demo_shop(END_DAY) == plan_demo_shop(END_DAY)


def test_plan_never_sells_more_than_is_on_the_shelf() -> None:
    for plan in plan_demo_shop(END_DAY):
        received = dict.fromkeys(range(DEMO_DAYS), 0)
        for day, quantity in plan.receipts:
            received[day] += quantity
        stock = 0
        for day, sold in enumerate(plan.daily_sales):
            stock += received[day] - sold
            assert stock >= 0, plan.sku


def test_plan_has_enough_history_for_the_nightly_job() -> None:
    from workers.tasks_forecast import DEFAULT_FIRST_ORIGIN, HORIZON, MIN_HISTORY

    assert DEMO_DAYS >= max(MIN_HISTORY, DEFAULT_FIRST_ORIGIN) + HORIZON
    # Every product sells within its first week, so its history starts on day one.
    for plan in plan_demo_shop(END_DAY):
        assert any(plan.daily_sales[:7]), plan.sku


def test_plan_costs_are_below_prices() -> None:
    for plan in plan_demo_shop(END_DAY):
        assert 0 < plan.unit_cost < plan.price


async def test_seed_demo_tenant_fills_an_empty_shop(client, db_engine: AsyncEngine) -> None:
    user = await register(client, "Demo Shop", "demo-seed@example.com")
    tenant_id = uuid.UUID(user["tenant_id"])

    maker = async_sessionmaker(db_engine, expire_on_commit=False)
    async with maker() as session:
        result = await seed_demo_tenant(session, tenant_id, end_day=END_DAY)

    assert result["products"] == len(DEMO_CATALOG)
    async with maker() as session:
        products = await session.scalar(
            select(func.count()).select_from(Product).where(Product.tenant_id == tenant_id)
        )
        links = await session.scalar(
            select(func.count())
            .select_from(ProductSupplier)
            .where(ProductSupplier.tenant_id == tenant_id)
        )
        last_sale = await session.scalar(
            select(func.max(StockMovement.occurred_at)).where(
                StockMovement.tenant_id == tenant_id,
                StockMovement.movement_type == MovementType.SALE,
            )
        )
    assert products == links == len(DEMO_CATALOG)
    assert last_sale.date() == END_DAY


async def test_seed_demo_tenant_refuses_a_shop_that_has_products(
    client, db_engine: AsyncEngine
) -> None:
    user = await register(client, "Real Shop", "real-shop@example.com")
    tenant_id = uuid.UUID(user["tenant_id"])

    maker = async_sessionmaker(db_engine, expire_on_commit=False)
    async with maker() as session:
        session.add(Product(tenant_id=tenant_id, sku="REAL-1", name="Real product"))
        await session.commit()

    async with maker() as session:
        with pytest.raises(ValueError, match="already has products"):
            await seed_demo_tenant(session, tenant_id, end_day=END_DAY)

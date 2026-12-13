"""Demo data for a live deployment that has no M5 files on disk.

The M5-based seeding scripts (scripts/synth/*) need data/processed/*.parquet,
which is gitignored and never shipped in the API image, so a fresh hosted
deployment has an empty shop: no products, no sales, no forecasts, and every
dashboard page shows nothing. This module fills one existing tenant with a
small, clearly synthetic corner shop: suppliers, products, supplier links,
opening stock, restocks and about six months of daily sales ending yesterday,
with weekly seasonality, so forecasts, reorder advice and the assistant all
have something real to work on.

Every number here is invented. Nothing pretends to be observed data.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

import numpy as np
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import MovementType, Product, ProductSupplier, StockMovement, Supplier

DEMO_SEED = 7
DEMO_DAYS = 180
RESTOCK_EVERY_DAYS = 14
# Busier on Friday/Saturday, quieter early in the week (Monday = 0).
WEEKDAY_FACTOR = (0.85, 0.85, 0.9, 0.95, 1.15, 1.3, 1.0)

# (sku, name, category, price, average units a day)
DEMO_CATALOG: tuple[tuple[str, str, str, float, float], ...] = (
    ("FOODS-MILK-1L", "Whole milk 1L", "FOODS", 1.29, 14.0),
    ("FOODS-BREAD", "Sliced white bread", "FOODS", 2.49, 11.0),
    ("FOODS-EGGS-12", "Free-range eggs, 12", "FOODS", 3.99, 6.0),
    ("FOODS-BANANA", "Bananas, per bunch", "FOODS", 1.79, 9.0),
    ("FOODS-RICE-2KG", "Basmati rice 2kg", "FOODS", 5.49, 2.5),
    ("FOODS-PASTA", "Spaghetti 500g", "FOODS", 1.19, 5.0),
    ("FOODS-COFFEE", "Ground coffee 250g", "FOODS", 6.99, 2.0),
    ("FOODS-TEA-80", "Black tea, 80 bags", "FOODS", 3.49, 2.2),
    ("FOODS-COLA-6", "Cola, 6 cans", "FOODS", 4.29, 4.5),
    ("FOODS-WATER-6", "Still water, 6 x 1.5L", "FOODS", 3.19, 5.5),
    ("FOODS-CHIPS", "Salted crisps 150g", "FOODS", 1.99, 7.0),
    ("FOODS-CHOC", "Milk chocolate bar", "FOODS", 1.49, 8.0),
    ("HOUSEHOLD-TP-9", "Toilet paper, 9 rolls", "HOUSEHOLD", 5.99, 2.0),
    ("HOUSEHOLD-DISH", "Dish soap 500ml", "HOUSEHOLD", 2.29, 1.4),
    ("HOUSEHOLD-LAUNDRY", "Laundry liquid 1.5L", "HOUSEHOLD", 8.49, 0.9),
    ("HOUSEHOLD-BAGS", "Bin bags, 20", "HOUSEHOLD", 2.99, 1.1),
    ("HOUSEHOLD-AA-4", "AA batteries, 4", "HOUSEHOLD", 4.99, 0.8),
    ("HOBBIES-CARDS", "Playing cards", "HOBBIES", 3.49, 0.4),
    ("HOBBIES-PUZZLE", "500-piece puzzle", "HOBBIES", 9.99, 0.3),
    ("HOBBIES-MAGAZINE", "Weekly puzzle magazine", "HOBBIES", 2.50, 1.2),
)

DEMO_SUPPLIERS = (
    ("Demo Fresh Foods Ltd", "orders@fresh-foods.example", "FOODS", (2.0, 4.0)),
    ("Demo Home Supplies Co", "orders@home-supplies.example", "HOUSEHOLD", (5.0, 8.0)),
    ("Demo Leisure Wholesale", "orders@leisure.example", "HOBBIES", (6.0, 10.0)),
)
COST_MARGIN = 0.6


@dataclass(frozen=True)
class DemoProductPlan:
    sku: str
    name: str
    category: str
    price: float
    unit_cost: float
    lead_time_days_mean: float
    lead_time_days_std: float
    moq: int
    pack_size: int
    daily_sales: list[int]  # one entry per day, oldest first
    receipts: list[tuple[int, int]]  # (day index, quantity)


def plan_demo_shop(
    end_day: date, n_days: int = DEMO_DAYS, seed: int = DEMO_SEED
) -> list[DemoProductPlan]:
    """Pure planning step: every product's sales and restocks over n_days
    ending on end_day (inclusive). Deterministic for a given seed.

    Stock never goes negative: each product starts with three weeks of
    cover and is topped up every RESTOCK_EVERY_DAYS days back to that level,
    and a day's sales are capped at what is on the shelf.
    """
    rng = np.random.default_rng(seed)
    first_day = end_day - timedelta(days=n_days - 1)
    weekday = np.array(
        [WEEKDAY_FACTOR[(first_day + timedelta(days=d)).weekday()] for d in range(n_days)]
    )
    # A gentle upward trend over the period, the same for every product.
    trend = np.linspace(0.92, 1.08, n_days)

    plans = []
    for sku, name, category, price, mean_units in DEMO_CATALOG:
        supplier = next(s for s in DEMO_SUPPLIERS if s[2] == category)
        lo, hi = supplier[3]
        lead_mean = round(float(rng.uniform(lo, hi)), 1)
        pack_size = 12 if mean_units >= 5 else 6 if mean_units >= 1 else 1
        target_stock = int(np.ceil(mean_units * 21))

        demand = rng.poisson(mean_units * weekday * trend)
        stock = target_stock
        receipts = [(0, target_stock)]
        sales: list[int] = []
        for d in range(n_days):
            if d > 0 and d % RESTOCK_EVERY_DAYS == 0 and stock < target_stock:
                top_up = target_stock - stock
                receipts.append((d, top_up))
                stock += top_up
            sold = int(min(demand[d], stock))
            stock -= sold
            sales.append(sold)

        plans.append(
            DemoProductPlan(
                sku=sku,
                name=name,
                category=category,
                price=price,
                unit_cost=round(price * COST_MARGIN, 2),
                lead_time_days_mean=lead_mean,
                lead_time_days_std=round(lead_mean * 0.2, 1),
                moq=pack_size,
                pack_size=pack_size,
                daily_sales=sales,
                receipts=receipts,
            )
        )
    return plans


def _at_noon(day: date) -> datetime:
    return datetime.combine(day, datetime.min.time(), tzinfo=UTC) + timedelta(hours=12)


async def seed_demo_tenant(
    session: AsyncSession, tenant_id: uuid.UUID, end_day: date | None = None
) -> dict[str, int]:
    """Write the demo shop into an existing tenant and commit.

    Refuses (ValueError) if the tenant already has products, so it can never
    mix invented data into a real shop or run twice.
    """
    await session.execute(
        text("SELECT set_config('app.current_tenant', :tenant_id, true)"),
        {"tenant_id": str(tenant_id)},
    )
    existing = await session.scalar(
        select(func.count()).select_from(Product).where(Product.tenant_id == tenant_id)
    )
    if existing:
        raise ValueError("this tenant already has products; demo data is only for an empty shop")

    end_day = end_day or (datetime.now(UTC).date() - timedelta(days=1))
    first_day = end_day - timedelta(days=DEMO_DAYS - 1)
    plans = plan_demo_shop(end_day)

    suppliers = {
        category: Supplier(tenant_id=tenant_id, name=name, contact_email=email)
        for name, email, category, _ in DEMO_SUPPLIERS
    }
    session.add_all(suppliers.values())
    await session.flush()

    movements = 0
    for plan in plans:
        product = Product(
            tenant_id=tenant_id,
            sku=plan.sku,
            name=plan.name,
            category=plan.category,
            current_price=plan.price,
        )
        session.add(product)
        await session.flush()
        session.add(
            ProductSupplier(
                tenant_id=tenant_id,
                product_id=product.id,
                supplier_id=suppliers[plan.category].id,
                unit_cost=plan.unit_cost,
                lead_time_days_mean=plan.lead_time_days_mean,
                lead_time_days_std=plan.lead_time_days_std,
                moq=plan.moq,
                pack_size=plan.pack_size,
            )
        )
        for day_index, quantity in plan.receipts:
            session.add(
                StockMovement(
                    tenant_id=tenant_id,
                    product_id=product.id,
                    movement_type=MovementType.RECEIPT,
                    quantity=quantity,
                    reference="demo restock",
                    # Morning delivery, before that day's sales.
                    occurred_at=_at_noon(first_day + timedelta(days=day_index))
                    - timedelta(hours=4),
                )
            )
            movements += 1
        for day_index, sold in enumerate(plan.daily_sales):
            if sold == 0:
                continue
            session.add(
                StockMovement(
                    tenant_id=tenant_id,
                    product_id=product.id,
                    movement_type=MovementType.SALE,
                    quantity=-sold,
                    reference="demo daily sales",
                    occurred_at=_at_noon(first_day + timedelta(days=day_index)),
                )
            )
            movements += 1

    await session.commit()
    return {"suppliers": len(suppliers), "products": len(plans), "stock_movements": movements}

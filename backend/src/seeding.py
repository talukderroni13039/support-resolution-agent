"""Wipe and fill the database from `data/seed/*.json` and `data/policies/*.md`.

Every date is an offset from the injected clock, so "delivered 10 days ago" is true at seed time and
evals that use a fixed clock are repeatable.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

from sqlalchemy import Engine
from sqlalchemy.orm import Session

from src.core.clock import Clock
from src.core.config import BACKEND_DIR
from src.core.database import create_all, drop_all
from src.domains.orders.models import Customer, Order, OrderItem, Product, Shipment
from src.domains.policies.loader import load_policies

SEED_DIR = BACKEND_DIR / "data" / "seed"
POLICIES_DIR = BACKEND_DIR / "data" / "policies"


def _days_ago(now: datetime, days: int | None) -> datetime | None:
    return None if days is None else now - timedelta(days=days)


def _read(name: str, seed_dir: Path) -> object:
    return json.loads((seed_dir / name).read_text(encoding="utf-8"))


def seed_database(
    db: Session, clock: Clock, seed_dir: Path = SEED_DIR, policies_dir: Path = POLICIES_DIR
) -> dict[str, int]:
    """Insert all seed rows. Expects empty tables."""
    now = clock.now()

    customers = _read("customers.json", seed_dir)
    for row in customers:
        db.add(
            Customer(id=row["id"], name=row["name"], email=row["email"], created_at=now - timedelta(days=400))
        )
    customer_by_email = {row["email"]: row["id"] for row in customers}

    products = _read("products.json", seed_dir)
    for row in products:
        db.add(Product(**{**row, "list_price": Decimal(str(row["list_price"]))}))
    product_by_sku = {row["sku"]: row["id"] for row in products}

    orders = _read("orders.json", seed_dir)["orders"]
    item_count = 0
    for row in orders:
        order_id = f"ord_{row['order_number']}"
        total = sum(Decimal(str(i["unit_price"])) * i["quantity"] for i in row["items"])
        db.add(
            Order(
                id=order_id,
                order_number=row["order_number"],
                customer_id=customer_by_email[row["customer"]],
                status=row["status"],
                placed_at=_days_ago(now, row["placed_days_ago"]),
                shipped_at=_days_ago(now, row["shipped_days_ago"]),
                delivered_at=_days_ago(now, row["delivered_days_ago"]),
                total_amount=total,
                internal_note=row["internal_note"],
            )
        )
        for item in row["items"]:
            item_count += 1
            db.add(
                OrderItem(
                    id=item["id"],
                    order_id=order_id,
                    product_id=product_by_sku[item["sku"]],
                    size=item["size"],
                    quantity=item["quantity"],
                    unit_price=Decimal(str(item["unit_price"])),
                    is_final_sale=item.get("is_final_sale", False),
                    return_status=item.get("return_status", "none"),
                )
            )
        if shipment := row["shipment"]:
            db.add(
                Shipment(
                    id=f"shp_{row['order_number']}",
                    order_id=order_id,
                    carrier=shipment["carrier"],
                    tracking_number=shipment["tracking_number"],
                    status=shipment["status"],
                    estimated_delivery=(now + timedelta(days=shipment["eta_in_days"])).date(),
                    last_update_at=now - timedelta(days=shipment["last_update_days_ago"]),
                )
            )

    policy_count = load_policies(db, policies_dir, now)
    db.commit()
    return {
        "customers": len(customers),
        "products": len(products),
        "orders": len(orders),
        "order_items": item_count,
        "policies": policy_count,
    }


def reset_and_seed(engine: Engine, clock: Clock) -> dict[str, int]:
    """Drop every table, recreate them, and reseed."""
    drop_all(engine)
    create_all(engine)
    with Session(engine) as db:
        return seed_database(db, clock)

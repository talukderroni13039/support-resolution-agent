"""Order queries. Every lookup is scoped to one customer, so another customer's order is never loaded."""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from src.domains.orders.models import Customer, Order, OrderItem


def list_customers(db: Session) -> list[Customer]:
    return list(db.scalars(select(Customer).order_by(Customer.name)))


def get_customer(db: Session, customer_id: str) -> Customer | None:
    return db.get(Customer, customer_id)


def get_customer_by_email(db: Session, email: str) -> Customer | None:
    return db.scalar(select(Customer).where(Customer.email == email.strip().lower()))


def list_orders_for_customer(db: Session, customer_id: str) -> list[Order]:
    stmt = (
        select(Order)
        .where(Order.customer_id == customer_id)
        .options(selectinload(Order.items).selectinload(OrderItem.product), selectinload(Order.shipment))
        .order_by(Order.placed_at.desc())
    )
    return list(db.scalars(stmt))


def get_order_for_customer(db: Session, customer_id: str, order_number: str) -> Order | None:
    stmt = (
        select(Order)
        .where(Order.customer_id == customer_id, Order.order_number == order_number)
        .options(selectinload(Order.items).selectinload(OrderItem.product), selectinload(Order.shipment))
    )
    return db.scalar(stmt)

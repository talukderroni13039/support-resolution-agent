"""Order facts for the agent's tools, plus the adapter from ORM rows to the pure eligibility rules."""

from __future__ import annotations

from datetime import date

from sqlalchemy.orm import Session

from src.core.clock import iso_utc
from src.domains.orders import repositories
from src.domains.orders.models import Order, OrderItem
from src.domains.orders.services.eligibility_service import (
    Condition,
    EligibilityLimits,
    EligibilityResult,
    ItemFacts,
    OrderFacts,
    check_eligibility,
    days_since,
)


def item_to_dict(item: OrderItem) -> dict:
    return {
        "item_id": item.id,
        "product": item.product.name,
        "category": item.product.category,
        "size": item.size,
        "quantity": item.quantity,
        "unit_price": float(item.unit_price),
        "is_final_sale": item.is_final_sale,
        "return_status": item.return_status,
    }


def order_summary(order: Order, today: date) -> dict:
    return {
        "order_number": order.order_number,
        "status": order.status,
        "placed_at": iso_utc(order.placed_at),
        "delivered_at": iso_utc(order.delivered_at),
        "days_since_delivery": days_since(order.delivered_at, today),
        "items": [f"{i.product.name} (size {i.size})" for i in order.items],
        "total_amount": float(order.total_amount),
    }


def order_detail(order: Order, today: date) -> dict:
    return {
        "order_number": order.order_number,
        "status": order.status,
        "placed_at": iso_utc(order.placed_at),
        "shipped_at": iso_utc(order.shipped_at),
        "delivered_at": iso_utc(order.delivered_at),
        "days_since_delivery": days_since(order.delivered_at, today),
        "total_amount": float(order.total_amount),
        "items": [item_to_dict(i) for i in order.items],
        "internal_note": order.internal_note,
    }


def list_orders(db: Session, customer_id: str, today: date) -> list[dict]:
    return [order_summary(o, today) for o in repositories.list_orders_for_customer(db, customer_id)]


def get_order_detail(db: Session, customer_id: str, order_number: str, today: date) -> dict | None:
    order = repositories.get_order_for_customer(db, customer_id, order_number)
    return order_detail(order, today) if order else None


def evaluate_return(
    db: Session,
    customer_id: str,
    order_number: str,
    item_id: str,
    condition: Condition,
    today: date,
    limits: EligibilityLimits,
) -> EligibilityResult:
    """Load the facts for this customer's order item and apply the section 4 rules."""
    order = repositories.get_order_for_customer(db, customer_id, order_number)
    if order is None:
        return check_eligibility(None, None, condition, today, limits)
    item = next((i for i in order.items if i.id == item_id), None)
    order_facts = OrderFacts(belongs_to_customer=True, status=order.status, delivered_at=order.delivered_at)
    item_facts = (
        ItemFacts(
            unit_price=item.unit_price,
            quantity=item.quantity,
            is_final_sale=item.is_final_sale,
            return_status=item.return_status,
        )
        if item
        else None
    )
    return check_eligibility(order_facts, item_facts, condition, today, limits)

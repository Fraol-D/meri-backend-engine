from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session

from app.errors import InsufficientStockError
from app.models import Event, active_events_query
from app.services.normalization import (
    decimal_from_value,
    format_number,
    normalize_item_name,
    quantity_to_json,
)

STOCK_EVENT_TYPES = ("purchase", "sale", "sale_return", "inventory_adjustment")
_NAME_PRIORITY = {
    "purchase": 2,
    "inventory_adjustment": 1,
    "sale_return": 0,
    "sale": 0,
}
_MIN_UTC = datetime.min.replace(tzinfo=timezone.utc)


def _event_created_at_utc(event: Event) -> datetime:
    if event.created_at is None:
        return _MIN_UTC
    if event.created_at.tzinfo is None:
        return event.created_at.replace(tzinfo=timezone.utc)
    return event.created_at.astimezone(timezone.utc)


def compute_inventory_state(
    events: Iterable[Event],
    *,
    exclude_event_id: str | None = None,
) -> dict[str, dict[str, Any]]:
    """Compute current stock per normalized item name over active events.

    Quantity per item = purchases + inventory_adjustments + sale_returns - sales.
    An item is marked ``tracked=True`` iff it has at least one active purchase
    or inventory_adjustment event.
    """
    relevant = [
        e
        for e in events
        if e.deleted_at is None
        and (exclude_event_id is None or e.id != exclude_event_id)
        and e.event_type in STOCK_EVENT_TYPES
        and isinstance(e.data, dict)
    ]
    # Process newest first (same order as dashboard) for deterministic display/unit/threshold.
    relevant.sort(key=lambda e: (_event_created_at_utc(e), e.id), reverse=True)

    items: dict[str, dict[str, Any]] = {}
    for event in relevant:
        data = event.data
        raw_item = data.get("item")
        if not isinstance(raw_item, str) or not raw_item.strip():
            continue
        item_name = raw_item.strip()
        norm_key = normalize_item_name(item_name)

        raw_unit = data.get("unit")
        clean_unit = (
            raw_unit.strip() if isinstance(raw_unit, str) and raw_unit.strip() else None
        )
        raw_threshold = data.get("low_stock_threshold")
        if raw_threshold is None:
            raw_threshold = data.get("threshold")
        threshold = (
            decimal_from_value(raw_threshold) if raw_threshold is not None else None
        )

        priority = _NAME_PRIORITY[event.event_type]
        entry = items.get(norm_key)
        if entry is None:
            entry = {
                "item": item_name,
                "name_priority": priority,
                "quantity": Decimal("0"),
                "tracked": False,
                "unit": clean_unit,
                "threshold": threshold,
            }
            items[norm_key] = entry
        else:
            if priority > entry["name_priority"]:
                entry["item"] = item_name
                entry["name_priority"] = priority
            if clean_unit is not None and entry["unit"] is None:
                entry["unit"] = clean_unit
            if threshold is not None and entry["threshold"] is None:
                entry["threshold"] = threshold

        qty = decimal_from_value(data.get("quantity"))
        if event.event_type == "purchase":
            entry["quantity"] += qty
            entry["tracked"] = True
        elif event.event_type == "inventory_adjustment":
            entry["quantity"] += qty
            entry["tracked"] = True
        elif event.event_type == "sale_return":
            entry["quantity"] += qty
        elif event.event_type == "sale":
            entry["quantity"] -= qty

    return items


def load_inventory_state(
    db: Session,
    business_id: str,
    *,
    exclude_event_id: str | None = None,
) -> dict[str, dict[str, Any]]:
    stmt = active_events_query(business_id).where(Event.event_type.in_(STOCK_EVENT_TYPES))
    if exclude_event_id is not None:
        stmt = stmt.where(Event.id != exclude_event_id)
    events = list(db.scalars(stmt).all())
    return compute_inventory_state(events, exclude_event_id=exclude_event_id)


def sale_edit_can_reduce_stock(
    existing_data: dict[str, Any] | None,
    updated_data: dict[str, Any],
    *,
    event_type: str = "sale",
) -> bool:
    """Return True iff editing a sale or sale_return can reduce stock further."""
    raw_new_item = updated_data.get("item")
    if not isinstance(raw_new_item, str) or not raw_new_item.strip():
        return False

    raw_old_item = existing_data.get("item") if isinstance(existing_data, dict) else None
    if not isinstance(raw_old_item, str) or not raw_old_item.strip():
        return True

    if normalize_item_name(raw_old_item) != normalize_item_name(raw_new_item):
        return True

    old_qty = decimal_from_value(existing_data.get("quantity"))
    new_qty = decimal_from_value(updated_data.get("quantity"))
    if event_type == "sale_return":
        return new_qty < old_qty
    return new_qty > old_qty


def enforce_sale_stock_guard(
    db: Session,
    business_id: str,
    sale_data: dict[str, Any],
    *,
    exclude_event_id: str | None = None,
) -> None:
    """Reject a sale when requested quantity exceeds available stock of a tracked item."""
    raw_item = sale_data.get("item")
    if not isinstance(raw_item, str) or not raw_item.strip():
        return
    requested = decimal_from_value(sale_data.get("quantity"))
    if requested <= 0:
        return

    inventory = load_inventory_state(db, business_id, exclude_event_id=exclude_event_id)
    norm_key = normalize_item_name(raw_item)
    entry = inventory.get(norm_key)
    if entry is None or not entry["tracked"]:
        return

    available: Decimal = entry["quantity"]
    if requested > available:
        stock_item = str(entry["item"])
        details: dict[str, Any] = {
            "item": stock_item,
            "available": quantity_to_json(available),
            "requested": quantity_to_json(requested),
            "unit": entry["unit"],
        }
        if available <= 0:
            message = (
                f"No {stock_item} left in stock, "
                f"but this sale is for {format_number(requested)}."
            )
        else:
            message = (
                f"Only {format_number(available)} {stock_item} in stock, "
                f"but this sale is for {format_number(requested)}."
            )
        raise InsufficientStockError(message=message, details=details)

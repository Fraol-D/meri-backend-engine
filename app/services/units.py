from __future__ import annotations

from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session

from app.models import Event, active_events_query
from app.services.normalization import (
    decimal_from_value,
    normalize_item_name,
    normalize_key,
)

UNIT_WORDS: frozenset[str] = frozenset(
    {
        "pair",
        "pairs",
        "pc",
        "pcs",
        "piece",
        "pieces",
        "unit",
        "units",
        "item",
        "items",
        "kg",
        "kgs",
        "kilo",
        "kilos",
        "gram",
        "grams",
        "g",
        "liter",
        "liters",
        "litre",
        "litres",
        "l",
        "box",
        "boxes",
        "dozen",
        "dozens",
        "pack",
        "packs",
        "packet",
        "packets",
        "carton",
        "cartons",
        "set",
        "sets",
        "bundle",
        "bundles",
        "roll",
        "rolls",
        "meter",
        "meters",
        "metre",
        "metres",
    }
)


def is_unit_word(item: str) -> bool:
    """Return True if item (normalized, singular/plural-insensitive) is a pure unit word."""
    key = normalize_key(item)
    if not key:
        return False
    return key in UNIT_WORDS or normalize_item_name(item) in UNIT_WORDS


def has_exact_stocked_item(item: str, stocked_items: list[str]) -> bool:
    """Return True if the business already has a stocked item matching this name."""
    target_key = normalize_key(item)
    target_norm = normalize_item_name(item)
    for stocked in stocked_items:
        if normalize_key(stocked) == target_key or normalize_item_name(stocked) == target_norm:
            return True
    return False


def unit_item_clarification_message(event_type: str, stocked_items: list[str]) -> str:
    candidates = stocked_items[:5]
    if event_type == "inventory_adjustment":
        if candidates:
            return f"Which item should be adjusted? You have {', '.join(candidates)} in stock."
        return "Which item should be adjusted? Please specify the item name instead of a unit."
    if candidates:
        return f"Which item did you sell? You have {', '.join(candidates)} in stock."
    return "Which item did you sell? Please specify the item name instead of a unit."


def get_stocked_item_names(
    db: Session,
    business_id: str,
    *,
    exclude_event_id: str | None = None,
) -> list[str]:
    """Return display names of items with on-hand quantity > 0 for this business."""
    stmt = active_events_query(business_id).where(
        Event.event_type.in_(("purchase", "sale", "inventory_adjustment")),
    )
    if exclude_event_id is not None:
        stmt = stmt.where(Event.id != exclude_event_id)
    events = list(db.scalars(stmt).all())
    tracked: dict[str, dict[str, Any]] = {}
    for event in events:
        if not isinstance(event.data, dict):
            continue
        raw_item = event.data.get("item")
        if not isinstance(raw_item, str) or not raw_item.strip():
            continue
        name = raw_item.strip()
        norm_key = normalize_item_name(name)
        entry = tracked.setdefault(
            norm_key,
            {"name": name, "from_purchase": False, "quantity": Decimal("0")},
        )
        if event.event_type == "purchase" and not entry["from_purchase"]:
            entry["name"] = name
            entry["from_purchase"] = True
        qty = decimal_from_value(event.data.get("quantity"))
        if event.event_type == "purchase":
            entry["quantity"] += qty
        elif event.event_type == "sale":
            entry["quantity"] -= qty
        elif event.event_type == "inventory_adjustment":
            entry["quantity"] += qty

    in_stock = [entry["name"] for entry in tracked.values() if entry["quantity"] > 0]
    in_stock.sort(key=lambda s: (s.lower(), s))
    return in_stock

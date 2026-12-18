from __future__ import annotations

from sqlalchemy.orm import Session

from app.services.inventory import load_inventory_state
from app.services.normalization import (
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
        "crate",
        "crates",
        "sack",
        "sacks",
        "tray",
        "trays",
        "case",
        "cases",
        "bale",
        "bales",
        "gross",
        "ደርዘን",
        "ካርቶን",
        "ሳጥን",
        "ጆንያ",
        "እሽግ",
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
    inventory = load_inventory_state(db, business_id, exclude_event_id=exclude_event_id)
    in_stock = [str(entry["item"]) for entry in inventory.values() if entry["quantity"] > 0]
    in_stock.sort(key=lambda s: (s.lower(), s))
    return in_stock

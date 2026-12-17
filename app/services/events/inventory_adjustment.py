from typing import Any

from app.errors import NeedsClarification
from app.services.events.base import reject_if, require_fields
from app.services.normalization import (
    as_non_empty_string,
    format_number,
    normalize_date,
    quantity_to_json,
    to_decimal,
)
from app.services.units import (
    has_exact_stocked_item,
    is_unit_word,
    unit_item_clarification_message,
)


class InventoryAdjustmentHandler:
    event_type = "inventory_adjustment"

    def validate(
        self,
        data: dict[str, Any],
        *,
        stocked_items: list[str] | None = None,
    ) -> dict[str, Any]:
        require_fields(
            data,
            ["item", "quantity", "reason"],
            {
                "item": "Which item should be adjusted?",
                "quantity": "By how much should inventory change?",
                "reason": "Why is inventory being adjusted?",
            },
        )
        item = as_non_empty_string(data.get("item"), "item")
        quantity_dec = to_decimal(data.get("quantity"), "quantity")
        reason = as_non_empty_string(data.get("reason"), "reason")
        reject_if(quantity_dec == 0, "Quantity must not be zero.")
        quantity = quantity_to_json(quantity_dec)

        if is_unit_word(item) and not has_exact_stocked_item(item, stocked_items or []):
            raise NeedsClarification(
                unit_item_clarification_message(self.event_type, stocked_items or []),
                ["item"],
            )

        normalized = dict(data)
        normalized.update(
            {
                "item": item,
                "quantity": quantity,
                "reason": reason,
                "date": normalize_date(data.get("date")),
            }
        )
        return normalized

    def success_message(self, data: dict[str, Any]) -> str:
        quantity = data["quantity"]
        direction = "increased" if quantity > 0 else "decreased"
        return (
            f"Inventory adjustment recorded: {data['item']} {direction} by "
            f"{format_number(abs(quantity))}."
        )

    def update_message(self, data: dict[str, Any]) -> str:
        quantity = data["quantity"]
        direction = "increased" if quantity > 0 else "decreased"
        return (
            f"Inventory adjustment updated: {data['item']} {direction} by "
            f"{format_number(abs(quantity))}."
        )

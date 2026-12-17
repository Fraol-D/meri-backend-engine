from typing import Any

from app.errors import NeedsClarification
from app.services.events.base import reject_if, require_fields
from app.services.normalization import (
    as_number,
    as_non_empty_string,
    format_number,
    normalize_currency,
    normalize_date,
    optional_string,
)
from app.services.units import (
    has_exact_stocked_item,
    is_unit_word,
    unit_item_clarification_message,
)


class SaleHandler:
    event_type = "sale"

    def validate(
        self,
        data: dict[str, Any],
        *,
        stocked_items: list[str] | None = None,
    ) -> dict[str, Any]:
        require_fields(
            data,
            ["item", "quantity", "amount"],
            {
                "item": "Which item was sold?",
                "quantity": "How many were sold?",
                "amount": "What amount was the sale?",
            },
        )
        item = as_non_empty_string(data.get("item"), "item")
        quantity = as_number(data.get("quantity"), "quantity")
        amount = as_number(data.get("amount"), "amount")
        reject_if(quantity <= 0, "Quantity must be greater than zero.")
        reject_if(amount <= 0, "Amount must be greater than zero.")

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
                "amount": amount,
                "currency": normalize_currency(data.get("currency")),
                "customer": optional_string(data.get("customer"), "customer"),
                "date": normalize_date(data.get("date")),
            }
        )
        if "unit" in data:
            normalized["unit"] = optional_string(data.get("unit"), "unit")
        return normalized

    def success_message(self, data: dict[str, Any]) -> str:
        return (
            f"Sale recorded successfully: {format_number(data['quantity'])} {data['item']} "
            f"for {format_number(data['amount'])} {data['currency']}."
        )

    def update_message(self, data: dict[str, Any]) -> str:
        return (
            f"Sale updated: {format_number(data['quantity'])} {data['item']} "
            f"for {format_number(data['amount'])} {data['currency']}."
        )

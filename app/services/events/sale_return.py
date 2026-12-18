from typing import Any

from app.services.events.base import reject_if, require_fields
from app.services.normalization import (
    apply_currency_conversion,
    as_non_empty_string,
    format_number,
    normalize_currency,
    normalize_date,
    optional_string,
    quantity_to_json,
    to_decimal,
)


class SaleReturnHandler:
    event_type = "sale_return"

    def validate(self, data: dict[str, Any]) -> dict[str, Any]:
        require_fields(
            data,
            ["item", "quantity", "amount"],
            {
                "item": "Which item was returned?",
                "quantity": "How many were returned?",
                "amount": "What amount was refunded?",
            },
        )
        item = as_non_empty_string(data.get("item"), "item")
        quantity_dec = to_decimal(data.get("quantity"), "quantity")
        amount_dec = to_decimal(data.get("amount"), "amount")
        reject_if(quantity_dec <= 0, "Quantity must be greater than zero.")
        reject_if(amount_dec <= 0, "Amount must be greater than zero.")

        quantity = quantity_to_json(quantity_dec)
        amount = quantity_to_json(amount_dec)
        currency = normalize_currency(data.get("currency"))
        customer = optional_string(data.get("customer"), "customer")
        unit = optional_string(data.get("unit"), "unit")

        normalized = dict(data)
        normalized.update(
            {
                "item": item,
                "quantity": quantity,
                "amount": amount,
                "currency": currency,
                "customer": customer,
                "unit": unit,
                "date": normalize_date(data.get("date")),
            }
        )
        return apply_currency_conversion(normalized)

    def success_message(self, data: dict[str, Any]) -> str:
        return (
            f"Return recorded successfully: {format_number(data['quantity'])} {data['item']} "
            f"refunded {format_number(data['amount'])} {data['currency']}."
        )

    def update_message(self, data: dict[str, Any]) -> str:
        return (
            f"Return updated: {format_number(data['quantity'])} {data['item']} "
            f"refunded {format_number(data['amount'])} {data['currency']}."
        )

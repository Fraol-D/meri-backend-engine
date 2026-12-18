from decimal import Decimal
from typing import Any

from app.errors import NeedsClarification
from app.services.balances import sale_unpaid_amount
from app.services.events.base import reject_if, require_fields
from app.services.normalization import (
    apply_currency_conversion,
    as_non_empty_string,
    decimal_from_value,
    format_number,
    normalize_currency,
    normalize_date,
    optional_string,
    quantity_to_json,
    to_decimal,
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
        quantity_dec = to_decimal(data.get("quantity"), "quantity")
        amount_dec = to_decimal(data.get("amount"), "amount")
        reject_if(quantity_dec <= 0, "Quantity must be greater than zero.")
        reject_if(amount_dec <= 0, "Amount must be greater than zero.")
        quantity = quantity_to_json(quantity_dec)
        amount = quantity_to_json(amount_dec)

        if is_unit_word(item) and not has_exact_stocked_item(item, stocked_items or []):
            raise NeedsClarification(
                unit_item_clarification_message(self.event_type, stocked_items or []),
                ["item"],
            )

        currency = normalize_currency(data.get("currency"))
        customer = optional_string(data.get("customer"), "customer")

        paid_dec: Decimal | None = None
        if "paid_amount" in data and data["paid_amount"] is not None:
            paid_dec = to_decimal(data["paid_amount"], "paid_amount")
            reject_if(paid_dec < 0, "Paid amount must be zero or greater.")
            reject_if(paid_dec > amount_dec, "Paid amount cannot exceed sale amount.")

        normalized = dict(data)
        normalized.update(
            {
                "item": item,
                "quantity": quantity,
                "amount": amount,
                "currency": currency,
                "customer": customer,
                "date": normalize_date(data.get("date")),
            }
        )
        if "unit" in data:
            normalized["unit"] = optional_string(data.get("unit"), "unit")
        if "paid_amount" in data:
            normalized["paid_amount"] = (
                quantity_to_json(paid_dec) if paid_dec is not None else None
            )

        normalized = apply_currency_conversion(normalized)

        if normalized.get("paid_amount") is not None:
            unpaid = decimal_from_value(normalized["amount"]) - decimal_from_value(
                normalized["paid_amount"]
            )
            if unpaid > 0 and customer is None:
                raise NeedsClarification(
                    f"Who owes the remaining {format_number(unpaid)} {normalized['currency']}?",
                    ["customer"],
                )

        return normalized

    def success_message(self, data: dict[str, Any]) -> str:
        base = (
            f"Sale recorded successfully: {format_number(data['quantity'])} {data['item']} "
            f"for {format_number(data['amount'])} {data['currency']}."
        )
        unpaid = sale_unpaid_amount(data)
        if unpaid > 0 and data.get("customer"):
            return f"{base} {data['customer']} owes {format_number(unpaid)} {data['currency']}."
        return base

    def update_message(self, data: dict[str, Any]) -> str:
        base = (
            f"Sale updated: {format_number(data['quantity'])} {data['item']} "
            f"for {format_number(data['amount'])} {data['currency']}."
        )
        unpaid = sale_unpaid_amount(data)
        if unpaid > 0 and data.get("customer"):
            return f"{base} {data['customer']} owes {format_number(unpaid)} {data['currency']}."
        return base

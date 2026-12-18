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


class DebtPaymentHandler:
    event_type = "debt_payment"

    def validate(self, data: dict[str, Any]) -> dict[str, Any]:
        require_fields(
            data,
            ["customer", "amount"],
            {
                "customer": "Which customer made this payment?",
                "amount": "What amount did the customer pay?",
            },
        )
        customer = as_non_empty_string(data.get("customer"), "customer")
        amount_dec = to_decimal(data.get("amount"), "amount")
        reject_if(amount_dec <= 0, "Amount must be greater than zero.")
        amount = quantity_to_json(amount_dec)

        normalized = dict(data)
        normalized.update(
            {
                "customer": customer,
                "amount": amount,
                "currency": normalize_currency(data.get("currency")),
                "date": normalize_date(data.get("date")),
            }
        )
        if "note" in data:
            normalized["note"] = optional_string(data.get("note"), "note")
        return apply_currency_conversion(normalized)

    def success_message(self, data: dict[str, Any]) -> str:
        return (
            f"Debt payment recorded: {data['customer']} paid "
            f"{format_number(data['amount'])} {data['currency']}."
        )

    def update_message(self, data: dict[str, Any]) -> str:
        return (
            f"Debt payment updated: {data['customer']} paid "
            f"{format_number(data['amount'])} {data['currency']}."
        )

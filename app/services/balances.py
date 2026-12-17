from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any

from app.models import Event
from app.services.normalization import (
    DEFAULT_CURRENCY,
    decimal_from_value,
    normalize_key,
)

_MIN_UTC = datetime.min.replace(tzinfo=timezone.utc)


def _event_created_at_utc(event: Event) -> datetime:
    if event.created_at is None:
        return _MIN_UTC
    if event.created_at.tzinfo is None:
        return event.created_at.replace(tzinfo=timezone.utc)
    return event.created_at.astimezone(timezone.utc)


def _event_currency(event: Event) -> str:
    if isinstance(event.data, dict) and event.data.get("currency"):
        return str(event.data["currency"]).strip().upper() or DEFAULT_CURRENCY
    return DEFAULT_CURRENCY


def sale_unpaid_amount(data: dict[str, Any] | None) -> Decimal:
    """Return the unpaid portion of a sale event (0 if paid_amount is absent or null)."""
    if not isinstance(data, dict):
        return Decimal("0")
    raw_paid = data.get("paid_amount")
    if raw_paid is None:
        return Decimal("0")
    amount = decimal_from_value(data.get("amount"))
    paid = decimal_from_value(raw_paid)
    unpaid = amount - paid
    return unpaid if unpaid > 0 else Decimal("0")


def compute_customer_debt_balances(
    events: Iterable[Event],
) -> dict[tuple[str, str], dict[str, Any]]:
    """Compute net customer debt per (normalized_customer, currency) over active events.

    Formula per (customer_key, currency):
      sum(customer_debt owed_to_business)
      - sum(customer_debt owed_by_business)
      + sum(sale unpaid portions)
      - sum(debt_payment amounts)
    """
    active = [
        e
        for e in events
        if e.deleted_at is None
        and e.event_type in {"customer_debt", "sale", "debt_payment"}
        and isinstance(e.data, dict)
    ]
    # Process chronologically ascending so display name reflects the latest spelling.
    active.sort(key=lambda e: (_event_created_at_utc(e), e.id))

    balances: dict[tuple[str, str], dict[str, Any]] = {}
    for event in active:
        data = event.data
        raw_name = data.get("customer")
        if not isinstance(raw_name, str) or not raw_name.strip():
            continue

        if event.event_type == "customer_debt":
            amt = decimal_from_value(data.get("amount"))
            direction = data.get("direction")
            if direction == "owed_to_business":
                delta = amt
            elif direction == "owed_by_business":
                delta = -amt
            else:
                continue
        elif event.event_type == "sale":
            unpaid = sale_unpaid_amount(data)
            if unpaid <= 0:
                continue
            delta = unpaid
        elif event.event_type == "debt_payment":
            amt = decimal_from_value(data.get("amount"))
            if amt <= 0:
                continue
            delta = -amt
        else:
            continue

        cust_key = normalize_key(raw_name)
        curr = _event_currency(event)
        row = balances.setdefault(
            (cust_key, curr),
            {
                "customer": raw_name.strip(),
                "currency": curr,
                "amount": Decimal("0"),
                "event_count": 0,
            },
        )
        row["amount"] += delta
        row["customer"] = raw_name.strip()
        row["event_count"] += 1

    return balances

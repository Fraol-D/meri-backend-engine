from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.business_time import BUSINESS_ZONE, business_today
from app.models import Event
from app.schemas import (
    CustomerDebtBreakdown,
    CustomerDebtMetric,
    DashboardResponse,
    ExpensesTodayMetric,
    InventoryMetric,
    LowStockItem,
    RecentActivityItem,
    SalesTodayMetric,
)
from app.services.normalization import (
    DEFAULT_CURRENCY,
    decimal_from_value,
    money_to_json,
    normalize_item_name,
    normalize_key,
    quantity_to_json,
)

DEFAULT_LOW_STOCK_THRESHOLD = 10
DEFAULT_RECENT_ACTIVITY_LIMIT = 10
DEFAULT_TOP_DEBTOR_LIMIT = 5


def _event_currency(event: Event) -> str:
    if isinstance(event.data, dict) and event.data.get("currency"):
        return str(event.data["currency"]).strip().upper() or DEFAULT_CURRENCY
    return DEFAULT_CURRENCY


def _pick_primary_currency(currency_counts: dict[str, int]) -> str:
    """Return ETB if present, otherwise the most used currency (deterministic tie-break)."""
    if not currency_counts:
        return DEFAULT_CURRENCY
    if DEFAULT_CURRENCY in currency_counts:
        return DEFAULT_CURRENCY
    return min(currency_counts.items(), key=lambda kv: (-kv[1], kv[0]))[0]


def _is_event_today(event: Event, today_date: date) -> bool:
    """Determine whether an event occurred on today_date using server calendar."""
    today_iso = today_date.isoformat()
    if isinstance(event.data, dict) and event.data.get("date"):
        try:
            return str(event.data["date"]).strip() == today_iso
        except Exception:
            pass
    if event.created_at:
        try:
            return event.created_at.astimezone(BUSINESS_ZONE).date() == today_date
        except Exception:
            return event.created_at.date() == today_date
    return False


def _event_description(event: Event) -> str:
    """Generate a clean, human-readable description for an event record."""
    data = event.data if isinstance(event.data, dict) else {}
    if data.get("description") and isinstance(data["description"], str) and data["description"].strip():
        return data["description"].strip()

    event_type = event.event_type
    if event_type == "sale":
        qty = data.get("quantity", "")
        item = data.get("item", "item")
        cust = data.get("customer")
        if cust:
            return f"Sale: {qty} {item} to {cust}".strip()
        return f"Sale: {qty} {item}".strip()

    if event_type == "expense":
        return str(data.get("description") or "Expense")

    if event_type == "purchase":
        qty = data.get("quantity", "")
        item = data.get("item", "item")
        sup = data.get("supplier")
        if sup:
            return f"Purchase: {qty} {item} from {sup}".strip()
        return f"Purchase: {qty} {item}".strip()

    if event_type == "customer_debt":
        cust = data.get("customer", "Customer")
        direction = data.get("direction")
        if direction == "owed_to_business":
            return f"Debt: {cust} owes business"
        return f"Debt: business owes {cust}"

    if event_type == "inventory_adjustment":
        item = data.get("item", "item")
        reason = data.get("reason")
        if reason:
            return f"Inventory adjustment: {item} ({reason})"
        return f"Inventory adjustment: {item}"

    return f"{event_type.replace('_', ' ').capitalize()}"


def compute_dashboard_metrics(
    db: Session,
    business_id: str,
    *,
    low_stock_threshold: int | float | Decimal = DEFAULT_LOW_STOCK_THRESHOLD,
    recent_activity_limit: int = DEFAULT_RECENT_ACTIVITY_LIMIT,
    top_debtor_limit: int = DEFAULT_TOP_DEBTOR_LIMIT,
) -> DashboardResponse:
    """Compute aggregate dashboard metrics strictly scoped to business_id."""
    clean_biz_id = business_id.strip()

    # Load all events for this business ordered chronologically descending
    events = list(
        db.scalars(
            select(Event)
            .where(Event.business_id == clean_biz_id)
            .order_by(Event.created_at.desc(), Event.id.desc())
        ).all()
    )

    today = business_today()
    default_threshold = decimal_from_value(low_stock_threshold, Decimal(str(DEFAULT_LOW_STOCK_THRESHOLD)))

    # 1. Today's Sales (grouped by currency)
    sales_today_events = [
        e for e in events
        if e.event_type == "sale" and _is_event_today(e, today)
    ]
    sales_by_currency: dict[str, Decimal] = {}
    sales_counts: dict[str, int] = {}
    for e in sales_today_events:
        curr = _event_currency(e)
        amt = decimal_from_value(e.data.get("amount")) if isinstance(e.data, dict) else Decimal("0")
        sales_by_currency[curr] = sales_by_currency.get(curr, Decimal("0")) + amt
        sales_counts[curr] = sales_counts.get(curr, 0) + 1

    sales_currency = _pick_primary_currency(sales_counts)
    sales_amount = sales_by_currency.get(sales_currency, Decimal("0"))
    sales_today = SalesTodayMetric(
        amount=money_to_json(sales_amount),
        currency=sales_currency,
        count=sales_counts.get(sales_currency, 0),
    )

    # 2. Today's Expenses (grouped by currency)
    expenses_today_events = [
        e for e in events
        if e.event_type == "expense" and _is_event_today(e, today)
    ]
    expenses_by_currency: dict[str, Decimal] = {}
    expenses_counts: dict[str, int] = {}
    for e in expenses_today_events:
        curr = _event_currency(e)
        amt = decimal_from_value(e.data.get("amount")) if isinstance(e.data, dict) else Decimal("0")
        expenses_by_currency[curr] = expenses_by_currency.get(curr, Decimal("0")) + amt
        expenses_counts[curr] = expenses_counts.get(curr, 0) + 1

    expenses_currency = _pick_primary_currency(expenses_counts)
    expenses_amount = expenses_by_currency.get(expenses_currency, Decimal("0"))
    expenses_today = ExpensesTodayMetric(
        amount=money_to_json(expenses_amount),
        currency=expenses_currency,
        count=expenses_counts.get(expenses_currency, 0),
    )

    # 3. Outstanding Customer Debt (netted per customer and currency)
    debt_balances: dict[tuple[str, str], dict[str, Any]] = {}
    for e in reversed(events):
        if e.event_type != "customer_debt" or not isinstance(e.data, dict):
            continue
        raw_name = e.data.get("customer")
        if not isinstance(raw_name, str) or not raw_name.strip():
            continue
        cust_key = normalize_key(raw_name)
        curr = _event_currency(e)
        row = debt_balances.setdefault(
            (cust_key, curr),
            {
                "customer": raw_name.strip(),
                "currency": curr,
                "amount": Decimal("0"),
                "event_count": 0,
            },
        )
        amt = decimal_from_value(e.data.get("amount"))
        direction = e.data.get("direction")
        if direction == "owed_to_business":
            row["amount"] += amt
        elif direction == "owed_by_business":
            row["amount"] -= amt
        row["customer"] = raw_name.strip()
        row["event_count"] += 1

    positive_debt_rows = [r for r in debt_balances.values() if r["amount"] > 0]
    debt_by_currency: dict[str, Decimal] = {}
    debt_currency_counts: dict[str, int] = {}
    for r in positive_debt_rows:
        curr = r["currency"]
        debt_by_currency[curr] = debt_by_currency.get(curr, Decimal("0")) + r["amount"]
        debt_currency_counts[curr] = debt_currency_counts.get(curr, 0) + r["event_count"]

    debt_currency = _pick_primary_currency(debt_currency_counts)
    total_debt = debt_by_currency.get(debt_currency, Decimal("0"))
    primary_debtors = [r for r in positive_debt_rows if r["currency"] == debt_currency]
    primary_debtors.sort(key=lambda r: r["amount"], reverse=True)
    top_debtors = [
        CustomerDebtBreakdown(
            customer=r["customer"],
            amount=money_to_json(r["amount"]),
            currency=debt_currency,
        )
        for r in primary_debtors[:top_debtor_limit]
    ]
    customer_debt = CustomerDebtMetric(
        total=money_to_json(total_debt),
        currency=debt_currency,
        customers=top_debtors,
    )

    # Multi-currency breakdown (present only when >1 currency occurs across money metrics)
    all_currencies = set(sales_by_currency) | set(expenses_by_currency) | set(debt_by_currency)
    currency_breakdown: dict[str, dict[str, int | float]] | None = None
    if len(all_currencies) > 1:
        currency_breakdown = {
            "sales_today": {
                curr: money_to_json(val) for curr, val in sorted(sales_by_currency.items())
            },
            "expenses_today": {
                curr: money_to_json(val) for curr, val in sorted(expenses_by_currency.items())
            },
            "customer_debt": {
                curr: money_to_json(val) for curr, val in sorted(debt_by_currency.items())
            },
        }

    # 4. Inventory Metric
    tracked_items: dict[str, dict[str, Any]] = {}
    for e in events:
        if e.event_type not in {"purchase", "sale", "inventory_adjustment"}:
            continue
        if not isinstance(e.data, dict):
            continue
        raw_item = e.data.get("item")
        if not isinstance(raw_item, str) or not raw_item.strip():
            continue
        item_name = raw_item.strip()
        norm_key = normalize_item_name(item_name)

        if norm_key not in tracked_items:
            raw_threshold = e.data.get("low_stock_threshold")
            if raw_threshold is None:
                raw_threshold = e.data.get("threshold")
            tracked_items[norm_key] = {
                "item": item_name,
                "quantity": Decimal("0"),
                "unit": e.data.get("unit") or "units",
                "threshold": decimal_from_value(raw_threshold) if raw_threshold is not None else None,
            }

        qty = decimal_from_value(e.data.get("quantity"))
        if e.event_type == "purchase":
            tracked_items[norm_key]["quantity"] += qty
        elif e.event_type == "sale":
            tracked_items[norm_key]["quantity"] -= qty
        elif e.event_type == "inventory_adjustment":
            tracked_items[norm_key]["quantity"] += qty

        if e.data.get("unit") and tracked_items[norm_key]["unit"] == "units":
            tracked_items[norm_key]["unit"] = str(e.data["unit"])
        raw_threshold = e.data.get("low_stock_threshold")
        if raw_threshold is None:
            raw_threshold = e.data.get("threshold")
        if raw_threshold is not None and tracked_items[norm_key]["threshold"] is None:
            tracked_items[norm_key]["threshold"] = decimal_from_value(raw_threshold)

    all_items: list[LowStockItem] = []
    low_stock_items: list[LowStockItem] = []
    for _key, item_info in tracked_items.items():
        qty = item_info["quantity"]
        thresh = (
            item_info["threshold"]
            if item_info["threshold"] is not None
            else default_threshold
        )
        item_entry = LowStockItem(
            item=item_info["item"],
            quantity=quantity_to_json(qty),
            unit=str(item_info["unit"]),
        )
        all_items.append(item_entry)
        if qty <= thresh:
            low_stock_items.append(item_entry)

    low_stock_items.sort(key=lambda x: x.quantity)
    all_items.sort(key=lambda x: (x.item.lower(), x.item))
    inventory = InventoryMetric(
        total_items=len(tracked_items),
        low_stock_count=len(low_stock_items),
        items=low_stock_items,
        all_items=all_items,
    )

    # 5. Recent Activity (chronologically descending, up to recent_activity_limit)
    recent_activity_events = events[:recent_activity_limit]
    recent_activity = [
        RecentActivityItem(
            id=e.id,
            type=e.event_type,
            description=_event_description(e),
            amount=(
                money_to_json(decimal_from_value(e.data["amount"]))
                if isinstance(e.data, dict) and e.data.get("amount") is not None
                else None
            ),
            currency=(
                str(e.data.get("currency"))
                if isinstance(e.data, dict) and e.data.get("currency")
                else (
                    DEFAULT_CURRENCY
                    if isinstance(e.data, dict) and e.data.get("amount") is not None
                    else None
                )
            ),
            timestamp=e.created_at.isoformat() if e.created_at else "",
        )
        for e in recent_activity_events
    ]

    return DashboardResponse(
        sales_today=sales_today,
        expenses_today=expenses_today,
        customer_debt=customer_debt,
        inventory=inventory,
        recent_activity=recent_activity,
        currency_breakdown=currency_breakdown,
    )

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Literal

from sqlalchemy.orm import Session

from app.business_time import business_today, to_business_date
from app.errors import NeedsClarification
from app.models import Event, active_events_query
from app.services.balances import compute_customer_debt_balances
from app.services.inventory import compute_inventory_state
from app.services.normalization import (
    DEFAULT_CURRENCY,
    decimal_from_value,
    find_close_item_matches,
    format_money,
    format_number,
    money_to_json,
    normalize_item_name,
    normalize_key,
    plural_token,
    quantity_to_json,
    singular_token,
)

PeriodKind = Literal[
    "today",
    "yesterday",
    "week",
    "last_week",
    "month",
    "last_month",
    "all",
]

UNCLEAR_QUERY_MESSAGE = (
    "I could not tell what you want to know. Try asking about sales, expenses, "
    "inventory, or money a customer owes you."
)

ENGLISH_ONLY_QUERY_MESSAGE = (
    "Query interpretation currently supports English only. Please ask in English."
)

UNSUPPORTED_PERIOD_MESSAGE = (
    "I can answer for today, yesterday, this week, last week, this month, last month, "
    "or everything recorded so far. I couldn't use that time range."
)

MIXED_CURRENCY_MESSAGE = (
    "Those records use more than one currency, so I can't add them into one total."
)

# Item names that collide with parser keywords are ignored as item matches.
RESERVED_ITEM_WORDS = {
    "today",
    "yesterday",
    "tonight",
    "week",
    "month",
    "left",
    "cost",
    "costs",
    "value",
    "worth",
    "valued",
    "owe",
    "owes",
    "owed",
    "debt",
    "sales",
    "sale",
    "sell",
    "sold",
    "revenue",
    "profit",
    "profits",
    "return",
    "returns",
    "refund",
    "refunds",
    "expense",
    "expenses",
    "purchase",
    "purchases",
    "buy",
    "bought",
    "buying",
    "stock",
    "inventory",
    "goods",
    "items",
    "money",
    "amount",
    "how",
    "many",
    "much",
    "who",
    "what",
    "record",
    "business",
    "supplier",
    "suppliers",
    "vendor",
    "vendors",
    "me",
    "my",
    "i",
    "the",
    "a",
    "an",
    "all",
    "total",
    "current",
    "remaining",
    "our",
    "summary",
    "overview",
    "report",
    "spending",
    "time",
    "overall",
    "lifetime",
    "ever",
}

CUSTOMER_STOPWORDS = {
    "the",
    "a",
    "an",
    "my",
    "our",
    "this",
    "that",
    "business",
    "shop",
    "i",
    "we",
}

_UNSUPPORTED_PERIOD_RE = re.compile(
    r"("
    r"\btomorrow\b|"
    r"\blast\s+year\b|"
    r"\bnext\s+week\b|"
    r"\bnext\s+month\b|"
    r"\bnext\s+year\b|"
    r"\bpast\s+week\b|"
    r"\bpast\s+month\b|"
    r"\bthis\s+year\b|"
    r"\b(?:last|past)\s+\d+\s+days?\b|"
    r"\b(?:last|past)\s+seven\s+days\b|"
    r"\bon\s+\d{4}-\d{2}-\d{2}\b|"
    r"\b\d{4}-\d{2}-\d{2}\b|"
    r"\b\d{1,2}/\d{1,2}/\d{2,4}\b"
    r")",
    re.IGNORECASE,
)

# Backwards-compatible alias
_normalize_item_name = normalize_item_name


@dataclass(frozen=True)
class QueryIntent:
    query_type: str
    period_kind: PeriodKind = "all"
    item: str | None = None
    customer: str | None = None


def period_bounds(kind: PeriodKind, today: date | None = None) -> tuple[date | None, date | None]:
    today = today if today is not None else business_today()
    if kind == "today":
        return today, today
    if kind == "yesterday":
        yesterday = today - timedelta(days=1)
        return yesterday, yesterday
    if kind == "week":
        return today - timedelta(days=today.weekday()), today
    if kind == "last_week":
        this_week_start = today - timedelta(days=today.weekday())
        return this_week_start - timedelta(days=7), this_week_start - timedelta(days=1)
    if kind == "month":
        return today.replace(day=1), today
    if kind == "last_month":
        last_month_end = today.replace(day=1) - timedelta(days=1)
        return last_month_end.replace(day=1), last_month_end
    return None, None


def _detect_period(text: str) -> PeriodKind:
    if re.search(r"\byesterday\b", text, flags=re.IGNORECASE):
        return "yesterday"
    if re.search(r"\btoday\b|\btonight\b", text, flags=re.IGNORECASE):
        return "today"
    if re.search(r"\blast\s+week\b", text, flags=re.IGNORECASE):
        return "last_week"
    if re.search(r"\bthis\s+week\b|\bthe\s+week\b", text, flags=re.IGNORECASE):
        return "week"
    if re.search(r"\blast\s+month\b", text, flags=re.IGNORECASE):
        return "last_month"
    if re.search(r"\bthis\s+month\b|\bthe\s+month\b", text, flags=re.IGNORECASE):
        return "month"
    if re.search(
        r"\ball[\s-]+time\b|\boverall\b|\bso\s+far\b|\bever\b|\blifetime\b",
        text,
        flags=re.IGNORECASE,
    ):
        return "all"
    return "all"


def _is_english(language: str) -> bool:
    code = language.strip().lower().replace("_", "-")
    primary = code.split("-")[0]
    return primary in {"en", "eng", "english"}


def _unclear(message: str = UNCLEAR_QUERY_MESSAGE) -> NeedsClarification:
    return NeedsClarification(message, ["query"])


def _unsupported_period(text: str) -> bool:
    return _UNSUPPORTED_PERIOD_RE.search(text) is not None


def _detect_customer(original: str) -> str | None:
    match = re.search(
        r"(?:how much does|does)\s+"
        r"([A-Za-z][A-Za-z'-]*(?:\s+[A-Za-z][A-Za-z'-]*){0,3})"
        r"\s+owe\b",
        original,
        flags=re.IGNORECASE,
    )
    if not match:
        return None
    name = " ".join(match.group(1).split())
    tokens = name.lower().split()
    if any(token in CUSTOMER_STOPWORDS for token in tokens):
        return None
    return name


def _item_mentions(item_key: str) -> list[str]:
    parts = item_key.split(" ")
    if not parts or not parts[-1]:
        return []
    mentions = [item_key]
    last = parts[-1]
    for variant in (plural_token(last), singular_token(last)):
        if variant:
            mentions.append(" ".join([*parts[:-1], variant]))
    return mentions


def _detect_item(text: str, known_items: list[str]) -> str | None:
    """Match items case-insensitively after collapsing whitespace.

    Known item names that are parser keywords (today, left, cost, owe, ...)
    are ignored so they cannot steal the query type or filter totals.
    A regular plural (`shirts`) matches a stored singular, and the reverse.
    The returned text is the wording used in the question.
    """
    mentions: list[str] = []
    for item in known_items:
        key = normalize_key(item)
        if not key or key in RESERVED_ITEM_WORDS:
            continue
        for pattern in _item_mentions(key):
            match = re.search(rf"\b({re.escape(pattern)})\b", text, flags=re.IGNORECASE)
            if match:
                mentions.append(match.group(1))
    if mentions:
        return max(mentions, key=len)
    match = re.search(
        r"how many\s+([a-z0-9][a-z0-9\s-]{0,40}?)(?:\s+did|\s+do|\s+are|\s+is|\s+have|\s+left|\s+in|\?|$)",
        text,
    )
    if match:
        item = match.group(1).strip()
        item = " ".join(re.sub(r"\b(did|do|are|is|have|left|in|stock|i)\b", "", item).split())
        if item and normalize_key(item) not in RESERVED_ITEM_WORDS:
            return item
    val_match = re.search(
        r"\b(?:my|the|our)\s+([a-z0-9][a-z0-9\s-]{0,30}?)\s+(?:stock|inventory)\b",
        text,
    )
    if val_match:
        candidate = val_match.group(1).strip()
        tokens = normalize_key(candidate).split()
        if tokens and all(tok not in RESERVED_ITEM_WORDS for tok in tokens):
            return candidate
    of_match = re.search(
        r"\b(?:sales|purchases)\s+of\s+([a-z0-9][a-z0-9\s-]{0,30}?)(?:\s+(?:today|yesterday|this|last|all|overall|so|ever|lifetime|in|on)\b|\?|$)",
        text,
    )
    if of_match:
        candidate = of_match.group(1).strip()
        tokens = normalize_key(candidate).split()
        if tokens and all(tok not in RESERVED_ITEM_WORDS for tok in tokens):
            return candidate
    return None


def parse_query(
    query: str,
    known_items: list[str] | None = None,
    language: str = "en",
) -> QueryIntent:
    """Map English text to a single QueryIntent, or ask for clarification.

    This function must not compute business totals. Calculations happen only
    after a confident intent is returned.
    """
    original = query.strip()
    if not original:
        raise NeedsClarification("What would you like to know?", ["query"])
    if _unsupported_period(original):
        raise NeedsClarification(UNSUPPORTED_PERIOD_MESSAGE, ["period"])

    text = original.lower()
    period = _detect_period(text)
    item = _detect_item(text, known_items or [])
    customer = _detect_customer(original)

    sales = bool(re.search(r"\b(sold|sell|selling|sales|revenue)\b", text))
    profit = bool(re.search(r"\b(profit|profits|net\s+income)\b", text))
    purchase = bool(re.search(r"\b(bought|buy|buying|purchase|purchases|purchased)\b", text))
    expense_core = bool(re.search(r"\b(spent|spend|spending|expense|expenses)\b", text))
    cost_word = bool(re.search(r"\bcosts?\b", text))
    inventory_value_subject = bool(
        re.search(r"\b(inventory|stock|on hand|goods|items left)\b", text)
    )
    value_word = bool(re.search(r"\b(cost|costs|value|worth|valued)\b", text))
    inventory_value = (
        inventory_value_subject
        and value_word
        and not purchase
        and not expense_core
    )
    # "cost of my purchases" is a purchase question; "inventory cost" is inventory_value.
    expense = expense_core or (cost_word and not purchase and not inventory_value)
    inventory = bool(
        re.search(r"\b(in stock|on hand|inventory)\b", text)
        or re.search(r"\bhave left\b", text)
        or re.search(r"\bhow many\b.*\bleft\b", text)
        or (re.search(r"\bhow many\b", text) and not sales and not purchase)
    )
    leftover_sales = bool(
        sales
        and re.search(r"\bleft\b", text)
        and not re.search(r"\b(have left|in stock|on hand|how many)\b", text)
    )
    i_owe = bool(re.search(r"\b((who )?do i owe|i owe)\b", text))
    they_owe_me = bool(
        re.search(r"\b(owe me|owes me|who owes)\b", text) or customer is not None
    )
    supplier_side = bool(re.search(r"\b(supplier|suppliers|vendor|vendors)\b", text))
    debt_word = bool(re.search(r"\b(owe|owes|owed|debt|receivable)\b", text))
    top = bool(re.search(r"\b(biggest|largest|top)\b", text))
    summary = bool(re.search(r"\b(?:summary|overview|report)\b", text))

    if leftover_sales:
        raise _unclear(
            "I could not tell whether you are asking about sales totals or remaining inventory."
        )
    if i_owe or (debt_word and supplier_side):
        raise _unclear(
            "I could not tell who owes whom. Try asking who owes you, or how much a named customer owes you."
        )
    if purchase and expense_core and not summary:
        raise _unclear(
            "I could not tell whether you are asking about expenses or purchases."
        )
    if debt_word and not they_owe_me:
        raise _unclear(
            "I could not tell who owes whom. Try asking who owes you, or how much a named customer owes you."
        )

    signals: list[str] = []
    if they_owe_me and debt_word:
        signals.append("customer_debt")
    if inventory_value:
        signals.append("inventory_value")
    elif inventory and not leftover_sales:
        signals.append("inventory_quantity")
    if sales:
        signals.append("sales_total")
    if profit:
        signals.append("profit")
    if expense:
        signals.append("expenses_total")
    if purchase:
        signals.append("purchases_total")
    if top and (expense or expense_core or (cost_word and not inventory_value)):
        signals.append("expenses_top")

    # "how many X did I sell" is a sales question, not on-hand inventory.
    if "inventory_quantity" in signals and "sales_total" in signals:
        signals = [name for name in signals if name != "inventory_quantity"]
    # "biggest expenses" is more specific than a plain expense total.
    if "expenses_top" in signals and "expenses_total" in signals:
        signals = [name for name in signals if name != "expenses_total"]

    unique = list(dict.fromkeys(signals))
    if summary and len(unique) != 1:
        unique = ["business_summary"]
    if len(unique) != 1:
        if not _is_english(language):
            raise _unclear(ENGLISH_ONLY_QUERY_MESSAGE)
        raise _unclear()

    query_type = unique[0]
    if query_type == "inventory_quantity" and not item:
        raise NeedsClarification("Which item do you want the quantity for?", ["item"])
    if query_type == "inventory_value":
        return QueryIntent(query_type=query_type, item=item)
    if query_type == "customer_debt":
        return QueryIntent(query_type=query_type, customer=customer)
    if query_type in {"sales_total", "purchases_total"}:
        return QueryIntent(query_type=query_type, period_kind=period, item=item)
    if query_type in {"expenses_total", "expenses_top", "profit", "business_summary"}:
        return QueryIntent(query_type=query_type, period_kind=period)
    return QueryIntent(query_type=query_type, period_kind=period, item=item)


def _event_date(event: Event) -> str | None:
    if isinstance(event.data, dict):
        value = event.data.get("date")
        if isinstance(value, str) and value.strip():
            return value.strip()
    if event.created_at is not None:
        return to_business_date(event.created_at).isoformat()
    return None


def _in_period(event: Event, start: date | None, end: date | None) -> bool:
    if start is None and end is None:
        return True
    event_day = _event_date(event)
    if not event_day:
        return False
    if start and event_day < start.isoformat():
        return False
    if end and event_day > end.isoformat():
        return False
    return True


def _as_amount(value: Any) -> Decimal:
    return decimal_from_value(value)


def _require_single_currency(currencies: set[str]) -> str:
    if len(currencies) > 1:
        raise NeedsClarification(MIXED_CURRENCY_MESSAGE, ["currency"])
    if len(currencies) == 1:
        return next(iter(currencies))
    return DEFAULT_CURRENCY


def _event_currency(event: Event) -> str:
    if isinstance(event.data, dict) and event.data.get("currency"):
        return str(event.data["currency"]).strip().upper() or DEFAULT_CURRENCY
    return DEFAULT_CURRENCY


def _pick_currency(events: list[Event]) -> str:
    if not events:
        return DEFAULT_CURRENCY
    return _require_single_currency({_event_currency(event) for event in events})


def _period_result(start: date | None, end: date | None) -> dict[str, str] | None:
    if start is None or end is None:
        return None
    return {"start": start.isoformat(), "end": end.isoformat()}


def _period_phrase(kind: PeriodKind) -> str:
    if kind == "today":
        return " today"
    if kind == "yesterday":
        return " yesterday"
    if kind == "week":
        return " this week"
    if kind == "last_week":
        return " last week"
    if kind == "month":
        return " this month"
    if kind == "last_month":
        return " last month"
    return ""


def _load_events(db: Session, business_id: str) -> list[Event]:
    return list(db.scalars(active_events_query(business_id)).all())


def _known_items(events: list[Event]) -> list[str]:
    items: list[str] = []
    seen: set[str] = set()
    for event in events:
        name = event.data.get("item") if isinstance(event.data, dict) else None
        if not isinstance(name, str) or not name.strip():
            continue
        key = normalize_key(name)
        if key not in seen:
            seen.add(key)
            items.append(name.strip())
    return items


def _sum_amounts(
    events: list[Event],
    event_type: str,
    start: date | None,
    end: date | None,
    item: str | None = None,
) -> tuple[Decimal, list[Event]]:
    matched: list[Event] = []
    total = Decimal("0")
    item_key = normalize_item_name(item) if item else None
    for event in events:
        if event.event_type != event_type or not _in_period(event, start, end):
            continue
        if item_key:
            event_item = event.data.get("item") if isinstance(event.data, dict) else None
            if not isinstance(event_item, str) or normalize_item_name(event_item) != item_key:
                continue
        matched.append(event)
        total += _as_amount(event.data.get("amount"))
    return total, matched


def _inventory_quantity_state(events: list[Event], item: str) -> tuple[Decimal, bool]:
    """Return (on_hand_quantity, in_inventory) for one item using inventory normalization.

    in_inventory is True iff at least one active purchase, inventory_adjustment,
    or sale event matches the normalized item name.
    purchase +quantity, sale -quantity, inventory_adjustment +signed quantity.
    """
    item_key = normalize_item_name(item)
    entry = compute_inventory_state(events).get(item_key)
    if entry is None:
        return Decimal("0"), False
    return entry["quantity"], True


def _inventory_quantity(events: list[Event], item: str) -> Decimal:
    """On-hand quantity for one item, matched by conservative item normalization."""
    quantity, _in_inventory = _inventory_quantity_state(events, item)
    return quantity


def _compute_inventory_value(events: list[Event], item_filter: str | None = None) -> dict[str, Any]:
    """Compute inventory value at weighted-average purchase cost per item."""
    filter_key = normalize_item_name(item_filter) if item_filter else None
    tracked: dict[str, dict[str, Any]] = {}

    for event in events:
        if event.event_type not in {"purchase", "sale", "sale_return", "inventory_adjustment"}:
            continue
        if not isinstance(event.data, dict):
            continue
        raw_item = event.data.get("item")
        if not isinstance(raw_item, str) or not raw_item.strip():
            continue
        name = raw_item.strip()
        norm_key = normalize_item_name(name)
        if filter_key and norm_key != filter_key:
            continue

        entry = tracked.setdefault(
            norm_key,
            {
                "item": name,
                "from_purchase": False,
                "on_hand": Decimal("0"),
                "purchase_amount": {},
                "purchase_qty": {},
            },
        )
        if event.event_type == "purchase" and not entry["from_purchase"]:
            entry["item"] = name
            entry["from_purchase"] = True

        qty = _as_amount(event.data.get("quantity"))
        if event.event_type == "purchase":
            entry["on_hand"] += qty
            if qty > 0:
                curr = _event_currency(event)
                amt = _as_amount(event.data.get("amount"))
                entry["purchase_amount"][curr] = entry["purchase_amount"].get(curr, Decimal("0")) + amt
                entry["purchase_qty"][curr] = entry["purchase_qty"].get(curr, Decimal("0")) + qty
        elif event.event_type == "sale":
            entry["on_hand"] -= qty
        elif event.event_type == "sale_return":
            entry["on_hand"] += qty
        elif event.event_type == "inventory_adjustment":
            entry["on_hand"] += qty

    valued_items: list[dict[str, Any]] = []
    unknown_cost_items: list[dict[str, Any]] = []
    totals_by_currency: dict[str, Decimal] = {}
    currency_item_counts: dict[str, int] = {}

    sorted_entries = sorted(tracked.values(), key=lambda e: (e["item"].lower(), e["item"]))
    for entry in sorted_entries:
        on_hand: Decimal = entry["on_hand"]
        if on_hand <= 0:
            continue
        purchase_qty_map: dict[str, Decimal] = {
            c: q for c, q in entry["purchase_qty"].items() if q > 0
        }
        if not purchase_qty_map:
            unknown_cost_items.append(
                {
                    "item": entry["item"],
                    "quantity": quantity_to_json(on_hand),
                    "unit_cost": None,
                    "total_cost": None,
                    "currency": None,
                    "cost_known": False,
                }
            )
            continue

        if DEFAULT_CURRENCY in purchase_qty_map:
            item_curr = DEFAULT_CURRENCY
        else:
            item_curr = min(purchase_qty_map.items(), key=lambda kv: (-kv[1], kv[0]))[0]

        total_purchase_amt = entry["purchase_amount"][item_curr]
        total_purchase_qty = purchase_qty_map[item_curr]
        unit_cost = total_purchase_amt / total_purchase_qty
        item_value = (on_hand * total_purchase_amt) / total_purchase_qty

        totals_by_currency[item_curr] = totals_by_currency.get(item_curr, Decimal("0")) + item_value
        currency_item_counts[item_curr] = currency_item_counts.get(item_curr, 0) + 1

        valued_items.append(
            {
                "item": entry["item"],
                "quantity": quantity_to_json(on_hand),
                "unit_cost": money_to_json(unit_cost),
                "total_cost": money_to_json(item_value),
                "currency": item_curr,
                "cost_known": True,
            }
        )

    if not totals_by_currency:
        primary_currency = DEFAULT_CURRENCY
        total_value = Decimal("0")
    elif DEFAULT_CURRENCY in totals_by_currency:
        primary_currency = DEFAULT_CURRENCY
        total_value = totals_by_currency[DEFAULT_CURRENCY]
    else:
        primary_currency = min(currency_item_counts.items(), key=lambda kv: (-kv[1], kv[0]))[0]
        total_value = totals_by_currency[primary_currency]

    breakdown = [*valued_items, *unknown_cost_items]
    result: dict[str, Any] = {
        "total": money_to_json(total_value),
        "currency": primary_currency,
        "items": breakdown,
        "unknown_cost_items": unknown_cost_items,
    }
    if item_filter:
        result["item"] = item_filter
    if len(totals_by_currency) > 1:
        result["currency_totals"] = {
            curr: money_to_json(val) for curr, val in sorted(totals_by_currency.items())
        }

    primary_valued = [x for x in valued_items if x["currency"] == primary_currency]
    if primary_valued:
        summary = ", ".join(f"{format_number(x['quantity'])} {x['item']}" for x in primary_valued)
        message = f"Your inventory is worth {format_money(total_value, primary_currency)} at cost ({summary})."
        if unknown_cost_items:
            unk = ", ".join(f"{format_number(x['quantity'])} {x['item']}" for x in unknown_cost_items)
            message += f" Excluded (unknown cost): {unk}."
    elif unknown_cost_items:
        unk = ", ".join(f"{format_number(x['quantity'])} {x['item']}" for x in unknown_cost_items)
        message = (
            f"Your inventory cost is unknown because no purchase cost was recorded for {unk}."
        )
    else:
        if item_filter:
            message = f"You have no {item_filter} in stock ({format_money(Decimal('0'), primary_currency)})."
        else:
            message = f"Your inventory is worth {format_money(Decimal('0'), primary_currency)} at cost."

    return {"query_type": "inventory_value", "result": result, "message": message}


def _format_item_choices(items: list[str]) -> str:
    if len(items) == 1:
        return items[0]
    if len(items) == 2:
        return f"{items[0]} or {items[1]}"
    return ", ".join(items[:-1]) + f", or {items[-1]}"


def _canonical_item_names(events: list[Event], *, inventory_only: bool = False) -> list[str]:
    inv_state = compute_inventory_state(events)
    items = [str(entry["item"]) for entry in inv_state.values()]
    if inventory_only:
        return items
    seen = {normalize_item_name(name) for name in items}
    for name in _known_items(events):
        norm = normalize_item_name(name)
        if norm not in seen:
            seen.add(norm)
            items.append(name)
    return items


def answer_query(
    db: Session,
    business_id: str,
    query: str,
    language: str = "en",
) -> dict[str, Any]:
    events = _load_events(db, business_id.strip())
    known_items = _known_items(events)
    intent = parse_query(query, known_items=known_items, language=language)
    start, end = period_bounds(intent.period_kind)
    period = _period_result(start, end)

    if intent.query_type == "business_summary":
        gross_sales, sale_events = _sum_amounts(events, "sale", start, end)
        returns_total, return_events = _sum_amounts(events, "sale_return", start, end)
        expenses_total, expense_events = _sum_amounts(events, "expense", start, end)
        purchases_total, purchase_events = _sum_amounts(events, "purchase", start, end)
        currency = _pick_currency(
            [*sale_events, *return_events, *expense_events, *purchase_events]
        )
        net_sales = gross_sales - returns_total
        result = {
            "sales": money_to_json(net_sales),
            "expenses": money_to_json(expenses_total),
            "purchases": money_to_json(purchases_total),
            "currency": currency,
            "sales_count": len(sale_events),
            "expenses_count": len(expense_events),
            "purchases_count": len(purchase_events),
        }
        if period:
            result["period"] = period
        summary_body = (
            f"sales {format_money(net_sales, currency)}, "
            f"expenses {format_money(expenses_total, currency)}, "
            f"purchases {format_money(purchases_total, currency)}."
        )
        period_label = _period_phrase(intent.period_kind).strip()
        if period_label:
            message = f"Summary for {period_label}: {summary_body}"
        else:
            message = f"All-time summary: {summary_body}"
        return {"query_type": "business_summary", "result": result, "message": message}

    if intent.query_type == "sales_total":
        resolved_item = intent.item
        matched_from: str | None = None
        gross_total, matched_sales = _sum_amounts(events, "sale", start, end, resolved_item)
        returns_total, matched_returns = _sum_amounts(events, "sale_return", start, end, resolved_item)
        if resolved_item and not matched_sales and not matched_returns:
            known_keys = {normalize_item_name(name) for name in known_items}
            if normalize_item_name(resolved_item) not in known_keys:
                matches = find_close_item_matches(
                    resolved_item, _canonical_item_names(events, inventory_only=False)
                )
                if len(matches) == 1:
                    matched_from = resolved_item
                    resolved_item = matches[0]
                    gross_total, matched_sales = _sum_amounts(events, "sale", start, end, resolved_item)
                    returns_total, matched_returns = _sum_amounts(
                        events, "sale_return", start, end, resolved_item
                    )
                elif len(matches) > 1:
                    choices = _format_item_choices(matches)
                    raise NeedsClarification(
                        f'I don\'t see "{resolved_item}" in your records. Did you mean {choices}?',
                        ["item"],
                    )
        currency = _pick_currency([*matched_sales, *matched_returns])
        net_total = gross_total - returns_total
        sold_quantity = sum(
            (_as_amount(event.data.get("quantity")) for event in matched_sales),
            Decimal("0"),
        )
        returned_quantity = sum(
            (_as_amount(event.data.get("quantity")) for event in matched_returns),
            Decimal("0"),
        )
        net_quantity = sold_quantity - returned_quantity
        result: dict[str, Any] = {
            "amount": money_to_json(net_total),
            "currency": currency,
            "count": len(matched_sales),
        }
        if matched_returns:
            result["gross_amount"] = money_to_json(gross_total)
            result["returns_amount"] = money_to_json(returns_total)
            result["returns_count"] = len(matched_returns)
        if period:
            result["period"] = period
        if resolved_item:
            result["item"] = resolved_item
            result["quantity"] = quantity_to_json(net_quantity)
            if matched_from is not None:
                result["matched_from"] = matched_from
        item_bit = f" of {resolved_item}" if resolved_item else ""
        if matched_returns:
            message = (
                f"You sold {format_money(net_total, currency)}{item_bit}{_period_phrase(intent.period_kind)} "
                f"(after {format_money(returns_total, currency)} in returns)."
            )
        else:
            message = f"You sold {format_money(net_total, currency)}{item_bit}{_period_phrase(intent.period_kind)}."
        return {"query_type": "sales_total", "result": result, "message": message}

    if intent.query_type == "profit":
        gross_sales, matched_sales = _sum_amounts(events, "sale", start, end)
        returns_total, matched_returns = _sum_amounts(events, "sale_return", start, end)
        expenses_total, matched_expenses = _sum_amounts(events, "expense", start, end)
        currency = _pick_currency([*matched_sales, *matched_returns, *matched_expenses])
        net_sales = gross_sales - returns_total
        net_profit = net_sales - expenses_total
        result = {
            "amount": money_to_json(net_profit),
            "sales": money_to_json(net_sales),
            "gross_sales": money_to_json(gross_sales),
            "returns": money_to_json(returns_total),
            "expenses": money_to_json(expenses_total),
            "currency": currency,
        }
        if period:
            result["period"] = period
        message = (
            f"Your profit{_period_phrase(intent.period_kind)} is "
            f"{format_money(net_profit, currency)} "
            f"(net sales {format_money(net_sales, currency)} minus expenses {format_money(expenses_total, currency)})."
        )
        return {"query_type": "profit", "result": result, "message": message}

    if intent.query_type == "expenses_total":
        total, matched = _sum_amounts(events, "expense", start, end)
        currency = _pick_currency(matched)
        result = {
            "amount": money_to_json(total),
            "currency": currency,
            "count": len(matched),
        }
        if period:
            result["period"] = period
        message = f"You spent {format_money(total, currency)}{_period_phrase(intent.period_kind)}."
        return {"query_type": "expenses_total", "result": result, "message": message}

    if intent.query_type == "purchases_total":
        resolved_item = intent.item
        matched_from = None
        total, matched = _sum_amounts(events, "purchase", start, end, resolved_item)
        if resolved_item and not matched:
            known_keys = {normalize_item_name(name) for name in known_items}
            if normalize_item_name(resolved_item) not in known_keys:
                matches = find_close_item_matches(
                    resolved_item, _canonical_item_names(events, inventory_only=False)
                )
                if len(matches) == 1:
                    matched_from = resolved_item
                    resolved_item = matches[0]
                    total, matched = _sum_amounts(events, "purchase", start, end, resolved_item)
                elif len(matches) > 1:
                    choices = _format_item_choices(matches)
                    raise NeedsClarification(
                        f'I don\'t see "{resolved_item}" in your records. Did you mean {choices}?',
                        ["item"],
                    )
        currency = _pick_currency(matched)
        result = {
            "amount": money_to_json(total),
            "currency": currency,
            "count": len(matched),
        }
        if period:
            result["period"] = period
        if resolved_item:
            result["item"] = resolved_item
            if matched_from is not None:
                result["matched_from"] = matched_from
        item_bit = f" of {resolved_item}" if resolved_item else ""
        message = f"You spent {format_money(total, currency)} on purchases{item_bit}{_period_phrase(intent.period_kind)}."
        return {"query_type": "purchases_total", "result": result, "message": message}

    if intent.query_type == "expenses_top":
        matched = [
            event
            for event in events
            if event.event_type == "expense" and _in_period(event, start, end)
        ]
        ranked = sorted(matched, key=lambda event: _as_amount(event.data.get("amount")), reverse=True)
        expenses = [
            {
                "description": event.data.get("description"),
                "amount": money_to_json(_as_amount(event.data.get("amount"))),
                "currency": _event_currency(event),
                "date": _event_date(event),
            }
            for event in ranked[:5]
        ]
        result = {"expenses": expenses}
        if period:
            result["period"] = period
        if expenses:
            top = expenses[0]
            message = (
                f"Your biggest expense{_period_phrase(intent.period_kind)} was "
                f"{top['description']} at {format_money(_as_amount(top['amount']), str(top['currency']))}."
            )
        else:
            message = f"No expenses were recorded{_period_phrase(intent.period_kind)}."
        return {"query_type": "expenses_top", "result": result, "message": message}

    if intent.query_type == "inventory_quantity":
        assert intent.item is not None
        quantity, in_inventory = _inventory_quantity_state(events, intent.item)
        if not in_inventory:
            matches = find_close_item_matches(
                intent.item, _canonical_item_names(events, inventory_only=True)
            )
            if len(matches) == 1:
                canonical_item = matches[0]
                resolved_quantity, _ = _inventory_quantity_state(events, canonical_item)
                qty = quantity_to_json(resolved_quantity)
                result = {
                    "item": canonical_item,
                    "quantity": qty,
                    "in_inventory": True,
                    "matched_from": intent.item,
                }
                message = (
                    f"Showing stock for {canonical_item}: you have "
                    f"{format_number(qty)} {canonical_item} left."
                )
                return {"query_type": "inventory_quantity", "result": result, "message": message}
            if len(matches) > 1:
                choices = _format_item_choices(matches)
                raise NeedsClarification(
                    f'I don\'t see "{intent.item}" in your stock. Did you mean {choices}?',
                    ["item"],
                )
            result = {"item": intent.item, "quantity": 0, "in_inventory": False}
            message = f"You haven't added {intent.item} to your stock yet."
            return {"query_type": "inventory_quantity", "result": result, "message": message}
        qty = quantity_to_json(quantity)
        result = {"item": intent.item, "quantity": qty, "in_inventory": True}
        message = f"You have {format_number(qty)} {intent.item} left."
        return {"query_type": "inventory_quantity", "result": result, "message": message}

    if intent.query_type == "inventory_value":
        if intent.item is not None:
            _qty, in_inventory = _inventory_quantity_state(events, intent.item)
            if not in_inventory:
                matches = find_close_item_matches(
                    intent.item, _canonical_item_names(events, inventory_only=True)
                )
                if len(matches) == 1:
                    canonical_item = matches[0]
                    answered = _compute_inventory_value(events, item_filter=canonical_item)
                    answered["result"]["matched_from"] = intent.item
                    return answered
                if len(matches) > 1:
                    choices = _format_item_choices(matches)
                    raise NeedsClarification(
                        f'I don\'t see "{intent.item}" in your stock. Did you mean {choices}?',
                        ["item"],
                    )
        return _compute_inventory_value(events, item_filter=intent.item)

    if intent.query_type == "customer_debt":
        balances = compute_customer_debt_balances(events)
        if intent.customer:
            key = normalize_key(intent.customer)
            matching = [
                row for (cust_key, _curr), row in balances.items() if cust_key == key
            ]
            if not matching:
                customer_name = intent.customer
                amount = Decimal("0")
                currency = DEFAULT_CURRENCY
            else:
                currency = _require_single_currency({row["currency"] for row in matching})
                row = matching[0]
                customer_name = row["customer"]
                amount = row["amount"]
            amount_out = money_to_json(amount)
            result = {
                "customer": customer_name,
                "amount": amount_out,
                "currency": currency,
                "direction": "owed_to_business" if amount >= 0 else "owed_by_business",
            }
            if amount > 0:
                message = f"{customer_name} owes you {format_money(amount, currency)}."
            elif amount < 0:
                message = f"You owe {customer_name} {format_money(abs(amount), currency)}."
            else:
                message = f"{customer_name} does not currently owe you money."
            return {"query_type": "customer_debt", "result": result, "message": message}

        positive = [row for row in balances.values() if row["amount"] > 0]
        list_currency = _require_single_currency({row["currency"] for row in positive})
        positive.sort(key=lambda row: row["amount"], reverse=True)
        outstanding = [
            {
                "customer": row["customer"],
                "amount": money_to_json(row["amount"]),
                "currency": list_currency,
            }
            for row in positive
        ]
        total = sum((row["amount"] for row in positive), Decimal("0"))
        currency = list_currency if outstanding else DEFAULT_CURRENCY
        result = {
            "customers": outstanding,
            "total": money_to_json(total),
            "currency": currency,
        }
        if outstanding:
            names = ", ".join(
                f"{row['customer']} ({format_money(row['amount'], str(row['currency']))})"
                for row in outstanding
            )
            message = f"These customers owe you money: {names}."
        else:
            message = "Nobody currently owes you money."
        return {"query_type": "customer_debt", "result": result, "message": message}

    raise NeedsClarification("I could not tell what you want to know.", ["query"])

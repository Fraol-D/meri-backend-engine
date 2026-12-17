from datetime import date, datetime
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import re
from typing import Any

from app import business_time
from app.errors import NeedsClarification

DEFAULT_CURRENCY = "ETB"
MAX_AMOUNT = Decimal("1000000000000")
MAX_QUANTITY = Decimal("1000000000")
_TWO_PLACES = Decimal("0.01")
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

INVALID_EVENT_DATE_MESSAGE = (
    "That date isn't a real calendar date. Use YYYY-MM-DD, for example 2026-12-17."
)
FUTURE_EVENT_DATE_MESSAGE = (
    "This date is in the future. Records can only be saved for today or earlier."
)

_SINGULAR_WORD_ENDINGS = ("ss", "us", "is", "ws")
_ES_PLURAL_ENDINGS = ("sses", "shes", "ches", "xes", "zes")

# Whole words that only look like regular plurals. Do not stem these.
DO_NOT_SINGULARIZE = frozenset(
    {
        "shorts",
        "glasses",
        "jeans",
        "goods",
        "pants",
        "trousers",
        "scissors",
        "clothes",
        "series",
        "species",
        "news",
    }
)


def normalize_key(value: str) -> str:
    return " ".join(value.strip().lower().split())


def singular_token(token: str) -> str | None:
    if token in DO_NOT_SINGULARIZE:
        return None
    if len(token) <= 3 or not token.endswith("s") or token.endswith(_SINGULAR_WORD_ENDINGS):
        return None
    if len(token) > 4 and token.endswith(_ES_PLURAL_ENDINGS):
        return token[:-2]
    return token[:-1]


def plural_token(token: str) -> str | None:
    if len(token) <= 3:
        return None
    if token.endswith(("s", "sh", "ch", "x", "z")):
        if token.endswith("s") and not token.endswith("ss"):
            return None
        plural = token + "es"
    else:
        plural = token + "s"
    if plural in DO_NOT_SINGULARIZE:
        return None
    return plural


def normalize_item_name(name: str) -> str:
    """Fold a regular trailing plural on the last word.

    `shirts` matches `shirt` and `Shoes` matches `shoe`. Words that are not
    regular plurals, including `shorts`, stay unchanged.
    """
    key = normalize_key(name)
    parts = key.split(" ")
    if not parts:
        return key
    singular = singular_token(parts[-1])
    if singular is None:
        return key
    parts[-1] = singular
    return " ".join(parts)


def is_blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def to_decimal(value: Any, field: str, *, max_abs: Decimal | None = None) -> Decimal:
    if isinstance(value, bool) or value is None:
        raise ValueError(f"{field} must be a number.")
    if isinstance(value, str):
        cleaned = value.replace(",", "").strip()
        if not cleaned:
            raise ValueError(f"{field} must be a number.")
        raw = cleaned
    elif isinstance(value, (int, float, Decimal)):
        raw = str(value)
    else:
        raise ValueError(f"{field} must be a number.")

    try:
        dec = Decimal(raw)
    except (InvalidOperation, ValueError) as exc:
        raise ValueError(f"{field} must be a number.") from exc

    if not dec.is_finite():
        raise ValueError(f"{field} must be a finite number.")

    limit = max_abs if max_abs is not None else (
        MAX_QUANTITY if field == "quantity" else MAX_AMOUNT
    )
    if abs(dec) > limit:
        raise ValueError(f"{field} exceeds the maximum allowed value.")

    return dec


def decimal_from_value(value: Any, default: Decimal = Decimal("0")) -> Decimal:
    if isinstance(value, bool) or value is None:
        return default
    if isinstance(value, Decimal):
        return value if value.is_finite() else default
    if isinstance(value, str):
        cleaned = value.replace(",", "").strip()
        if not cleaned:
            return default
        raw = cleaned
    elif isinstance(value, (int, float)):
        raw = str(value)
    else:
        return default
    try:
        dec = Decimal(raw)
    except (InvalidOperation, ValueError):
        return default
    if not dec.is_finite():
        return default
    return dec


def round_money(value: Decimal) -> Decimal:
    rounded = value.quantize(_TWO_PLACES, rounding=ROUND_HALF_UP)
    if rounded == 0:
        return Decimal("0")
    return rounded


def money_to_json(value: Decimal) -> int | float:
    rounded = round_money(value)
    if rounded == 0:
        return 0
    if rounded == rounded.to_integral_value():
        return int(rounded)
    return float(rounded)


def quantity_to_json(value: Decimal) -> int | float:
    if value == 0:
        return 0
    if value == value.to_integral_value():
        return int(value)
    return float(value.normalize())


def as_number(value: Any, field: str) -> int | float:
    dec = to_decimal(value, field)
    return quantity_to_json(dec)


def as_non_empty_string(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} is required.")
    return value.strip()


def optional_string(value: Any, field: str) -> str | None:
    if is_blank(value):
        return None
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string or null.")
    return value.strip()


def normalize_date(value: Any, *, today: date | None = None) -> str:
    today_date = today if today is not None else business_time.business_today()
    if is_blank(value):
        return today_date.isoformat()
    if isinstance(value, datetime):
        parsed = value.date()
    elif isinstance(value, date):
        parsed = value
    elif isinstance(value, str):
        text = value.strip()
        if not _ISO_DATE_RE.match(text):
            raise NeedsClarification(INVALID_EVENT_DATE_MESSAGE, ["date"])
        try:
            parsed = date.fromisoformat(text)
        except ValueError as exc:
            raise NeedsClarification(INVALID_EVENT_DATE_MESSAGE, ["date"]) from exc
    else:
        raise NeedsClarification(INVALID_EVENT_DATE_MESSAGE, ["date"])

    if parsed > today_date:
        raise NeedsClarification(FUTURE_EVENT_DATE_MESSAGE, ["date"])
    return parsed.isoformat()


def normalize_currency(value: Any) -> str:
    if is_blank(value):
        return DEFAULT_CURRENCY
    if not isinstance(value, str):
        raise ValueError("currency must be a string.")
    currency = value.strip().upper()
    if not currency:
        return DEFAULT_CURRENCY
    return currency


def format_number(value: int | float | Decimal) -> str:
    dec = decimal_from_value(value)
    if dec == 0:
        return "0"
    if dec == dec.to_integral_value():
        return str(int(dec))
    return format(dec.normalize(), "f")


def format_money(amount: int | float | Decimal, currency: str) -> str:
    dec = round_money(decimal_from_value(amount))
    if dec == dec.to_integral_value():
        return f"{int(dec):,} {currency}"
    return f"{dec:,.2f} {currency}"

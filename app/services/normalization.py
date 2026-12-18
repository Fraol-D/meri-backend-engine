from collections.abc import Iterable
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


_CURRENCY_ALIASES: dict[str, str] = {
    "$": "USD",
    "US$": "USD",
    "USD": "USD",
    "DOLLAR": "USD",
    "DOLLARS": "USD",
    "US DOLLAR": "USD",
    "US DOLLARS": "USD",
    "€": "EUR",
    "EUR": "EUR",
    "EURO": "EUR",
    "EUROS": "EUR",
    "£": "GBP",
    "GBP": "GBP",
    "POUND": "GBP",
    "POUNDS": "GBP",
    "BIRR": "ETB",
    "BR": "ETB",
    "ETB": "ETB",
    "ETHIOPIAN BIRR": "ETB",
    "ብር": "ETB",
}


def normalize_currency(value: Any) -> str:
    if is_blank(value):
        return DEFAULT_CURRENCY
    if not isinstance(value, str):
        raise ValueError("currency must be a string.")
    cleaned = " ".join(value.strip().split())
    if not cleaned:
        return DEFAULT_CURRENCY
    upper = cleaned.upper()
    if upper in _CURRENCY_ALIASES:
        return _CURRENCY_ALIASES[upper]
    if cleaned in _CURRENCY_ALIASES:
        return _CURRENCY_ALIASES[cleaned]
    if len(upper) == 3 and upper.isascii() and upper.isalpha():
        return upper
    return upper


def apply_currency_conversion(data: dict[str, Any]) -> dict[str, Any]:
    """Normalize currency metadata and convert foreign amounts to ETB when exchange_rate is given.

    Never fabricates live FX rates.
    """
    result = dict(data)
    currency = normalize_currency(result.get("currency"))
    result["currency"] = currency

    rate_dec: Decimal | None = None
    if "exchange_rate" in result and result["exchange_rate"] is not None:
        try:
            rate_dec = to_decimal(result["exchange_rate"], "exchange_rate")
        except ValueError as exc:
            raise ValueError("exchange_rate must be a positive number.") from exc
        if rate_dec <= 0:
            raise ValueError("exchange_rate must be a positive number.")

    orig_amount_dec: Decimal | None = None
    if "original_amount" in result and result["original_amount"] is not None:
        try:
            orig_amount_dec = to_decimal(result["original_amount"], "original_amount")
        except ValueError as exc:
            raise ValueError("original_amount must be a positive number.") from exc
        if orig_amount_dec <= 0:
            raise ValueError("original_amount must be a positive number.")

    orig_currency: str | None = None
    if "original_currency" in result and not is_blank(result["original_currency"]):
        orig_currency = normalize_currency(result["original_currency"])

    if rate_dec is not None and currency != DEFAULT_CURRENCY:
        amount_dec = to_decimal(result.get("amount"), "amount")
        converted_dec = round_money(amount_dec * rate_dec)
        if converted_dec <= 0:
            raise ValueError("Amount must be greater than zero.")
        if converted_dec > MAX_AMOUNT:
            raise ValueError("amount exceeds the maximum allowed value.")

        result["original_amount"] = quantity_to_json(amount_dec)
        result["original_currency"] = currency
        result["exchange_rate"] = quantity_to_json(rate_dec)
        result["amount"] = money_to_json(converted_dec)
        result["currency"] = DEFAULT_CURRENCY

        if "paid_amount" in result and result["paid_amount"] is not None:
            paid_dec = to_decimal(result["paid_amount"], "paid_amount")
            converted_paid = round_money(paid_dec * rate_dec)
            result["paid_amount"] = money_to_json(converted_paid)
        return result

    if rate_dec is not None:
        result["exchange_rate"] = quantity_to_json(rate_dec)
    if orig_amount_dec is not None:
        result["original_amount"] = quantity_to_json(orig_amount_dec)
    if orig_currency is not None:
        result["original_currency"] = orig_currency

    return result


def damerau_levenshtein_distance(a: str, b: str) -> int:
    """Compute Optimal String Alignment (Damerau-Levenshtein) edit distance."""
    if a == b:
        return 0
    len_a, len_b = len(a), len(b)
    if len_a == 0:
        return len_b
    if len_b == 0:
        return len_a

    d = [[0] * (len_b + 1) for _ in range(len_a + 1)]
    for i in range(len_a + 1):
        d[i][0] = i
    for j in range(len_b + 1):
        d[0][j] = j

    for i in range(1, len_a + 1):
        for j in range(1, len_b + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            val = min(
                d[i - 1][j] + 1,
                d[i][j - 1] + 1,
                d[i - 1][j - 1] + cost,
            )
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                val = min(val, d[i - 2][j - 2] + 1)
            d[i][j] = val
    return d[len_a][len_b]


def _token_base(token: str) -> str:
    compact = token.replace("-", "")
    singular = singular_token(compact)
    return singular if singular is not None else compact


def _token_typo_distance(q_tok: str, c_tok: str) -> int | None:
    q_raw = q_tok.replace("-", "")
    c_raw = c_tok.replace("-", "")
    if not q_raw or not c_raw:
        return None
    q_base = _token_base(q_tok)
    c_base = _token_base(c_tok)

    if q_raw == c_raw or q_base == c_base:
        return 0

    # Do not treat exact known pluralia-tantum words (e.g. "shorts", "pants") as typos of other words.
    if q_raw in DO_NOT_SINGULARIZE:
        return None

    dist = min(
        damerau_levenshtein_distance(q_base, c_base),
        damerau_levenshtein_distance(q_raw, c_raw),
    )
    if dist != 1:
        return None

    min_len = min(len(q_base), len(c_base))
    max_len = max(len(q_base), len(c_base))

    if min_len < 3:
        return None

    # Short 3-char base words (e.g. hat/cat, pen/pan): only allow adjacent transposition with same first char.
    if max_len <= 3:
        if sorted(q_base) == sorted(c_base) and q_base[0] == c_base[0]:
            return 1
        return None

    # 3-vs-4 char words (e.g. blu -> blue): require same first char.
    if min_len == 3 and max_len == 4:
        if q_base[0] == c_base[0]:
            return 1
        return None

    # 4-vs-4 char words (e.g. coat vs boat): require same first char or pure transposition.
    if min_len == 4 and max_len == 4:
        if q_base[0] == c_base[0] or sorted(q_base) == sorted(c_base):
            return 1
        return None

    return 1


def find_close_item_matches(query_item: str, candidates: Iterable[str]) -> list[str]:
    """Find conservative near-miss typo matches among known item names.

    Priority:
    1. Exact or singular/plural match (always wins first).
    2. Full-item near-miss match (same token count, every token close; or hyphen/compound match).
    3. For single-word queries only, close match against the head noun (last token) of multi-word items.
    """
    q_key = normalize_key(query_item)
    if not q_key:
        return []
    q_norm = normalize_item_name(query_item)

    deduped: list[tuple[str, str, str]] = []
    seen_norms: set[str] = set()
    for raw in candidates:
        if not isinstance(raw, str) or not raw.strip():
            continue
        display = raw.strip()
        c_key = normalize_key(display)
        c_norm = normalize_item_name(display)
        if not c_key or c_norm in seen_norms:
            continue
        seen_norms.add(c_norm)
        deduped.append((display, c_key, c_norm))

    if not deduped:
        return []

    # Tier 0: exact / singular-plural match
    exact = [name for name, c_key, c_norm in deduped if c_key == q_key or c_norm == q_norm]
    if exact:
        return sorted(exact, key=lambda s: (s.lower(), s))

    q_tokens = q_key.split(" ")

    # Tier 1: full-item match (same token count, or hyphen/compound collapse)
    full_matches: list[tuple[int, str]] = []
    for name, c_key, _c_norm in deduped:
        c_tokens = c_key.split(" ")
        if len(q_tokens) == len(c_tokens):
            dists = [_token_typo_distance(qt, ct) for qt, ct in zip(q_tokens, c_tokens)]
            if all(d is not None for d in dists):
                full_matches.append((sum(d for d in dists if d is not None), name))
        elif "-" in q_key or "-" in c_key or min(len(q_tokens), len(c_tokens)) == 1:
            q_joined = q_key.replace(" ", "")
            c_joined = c_key.replace(" ", "")
            d = _token_typo_distance(q_joined, c_joined)
            if d is not None:
                full_matches.append((d, name))

    if full_matches:
        best_dist = min(d for d, _ in full_matches)
        return sorted(
            [name for d, name in full_matches if d == best_dist],
            key=lambda s: (s.lower(), s),
        )

    # Tier 2: single-word query matching the head noun (last token) of multi-word items
    if len(q_tokens) == 1:
        head_matches: list[tuple[int, str]] = []
        for name, c_key, _c_norm in deduped:
            c_tokens = c_key.split(" ")
            if len(c_tokens) >= 2:
                d = _token_typo_distance(q_tokens[0], c_tokens[-1])
                if d is not None:
                    head_matches.append((d, name))
        if head_matches:
            best_dist = min(d for d, _ in head_matches)
            return sorted(
                [name for d, name in head_matches if d == best_dist],
                key=lambda s: (s.lower(), s),
            )

    return []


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

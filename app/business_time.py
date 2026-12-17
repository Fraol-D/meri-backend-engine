"""Business calendar for Meri. Implicit dates follow Ethiopia, not the server clock."""

from datetime import date, datetime, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def _load_business_zone() -> tzinfo:
    try:
        return ZoneInfo("Africa/Addis_Ababa")
    except (ZoneInfoNotFoundError, KeyError):
        return timezone(timedelta(hours=3))


BUSINESS_ZONE: tzinfo = _load_business_zone()


def business_now() -> datetime:
    return datetime.now(BUSINESS_ZONE)


def business_today() -> date:
    return business_now().date()


def to_business_date(value: datetime) -> date:
    """Convert a datetime (treating naive values as UTC) to its Africa/Addis_Ababa date."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(BUSINESS_ZONE).date()

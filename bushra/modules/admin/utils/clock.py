"""East Africa time for clocks that are stored in UTC."""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

try:
    NAIROBI = ZoneInfo("Africa/Nairobi")
except Exception:
    NAIROBI = timezone(timedelta(hours=3))


def nairobi_time(value, fmt="%d %b %Y, %H:%M"):
    """Format a naive UTC timestamp in Nairobi local time."""
    if not isinstance(value, datetime):
        return ""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(NAIROBI).strftime(fmt)

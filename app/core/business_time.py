"""
Business-local time for the voice agent.

The agent books in the business's own wall-clock time ("Monday at 10am").
The server owns the time zone maths: it resolves the business time zone,
tells the agent today's local date and time, and converts the agent's
local wall-clock time to UTC for storage. The model never does offsets or
daylight-saving arithmetic itself.
"""

import logging
from datetime import datetime, timezone
from typing import Iterable, Optional
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.core.config import DEFAULT_BUSINESS_TIMEZONE

logger = logging.getLogger(__name__)

# Format the agent must use for appointment times: local wall-clock, no offset.
LOCAL_DATETIME_FORMAT_HINT = "YYYY-MM-DDTHH:MM"


def validate_timezone(name: str) -> str:
    """Return `name` if it is a valid IANA time zone, else raise ValueError."""
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise ValueError(f"unknown time zone {name!r}; use an IANA name such as America/New_York") from None
    return name


def resolve_business_timezone(candidates: Iterable[Optional[str]]) -> ZoneInfo:
    """First valid IANA zone among `candidates`, else DEFAULT_BUSINESS_TIMEZONE."""
    for name in candidates:
        if not name:
            continue
        try:
            return ZoneInfo(name)
        except (ZoneInfoNotFoundError, ValueError):
            logger.warning("[TIME] ignoring invalid time zone %r", name)
    logger.warning("[TIME] no business time zone configured; using DEFAULT_BUSINESS_TIMEZONE=%s", DEFAULT_BUSINESS_TIMEZONE)
    return ZoneInfo(DEFAULT_BUSINESS_TIMEZONE)


def local_wall_clock_to_utc(value: str, tz: ZoneInfo) -> datetime:
    """Read `value` as wall-clock time in `tz` and return the UTC instant.

    Any offset the model appends ("Z", "-05:00") is ignored: the contract is
    business-local wall-clock time, and models tend to tack on "Z" out of
    habit, which is what stored 10am bookings as 10:00 UTC.
    Raises ValueError with a message the agent can act on.
    """
    raw = (value or "").strip()
    if not raw:
        raise ValueError(f"empty datetime; use {LOCAL_DATETIME_FORMAT_HINT} in local time")
    try:
        parsed = datetime.fromisoformat(raw[:-1] if raw.endswith("Z") else raw)
    except ValueError as exc:
        raise ValueError(f"invalid datetime {value!r}; use {LOCAL_DATETIME_FORMAT_HINT} in local time") from exc
    if parsed.tzinfo is not None or raw.endswith("Z"):
        logger.info("[TIME] dropping offset from %r; treating it as %s wall-clock time", value, tz.key)
    local = parsed.replace(tzinfo=tz)
    return local.astimezone(timezone.utc)


def describe_current_time(tz: ZoneInfo, now: Optional[datetime] = None) -> str:
    """Prompt block that anchors relative dates ("tomorrow", "next Monday")."""
    local_now = (now or datetime.now(timezone.utc)).astimezone(tz)
    return (
        "# CURRENT DATE AND TIME (business local time)\n"
        f"Right now it is {local_now:%A, %B} {local_now.day}, {local_now.year}, "
        f"{local_now:%I:%M %p} in {tz.key}.\n"
        "Work out dates like \"tomorrow\" or \"next Monday\" from this date. "
        f"Pass appointment_datetime as {LOCAL_DATETIME_FORMAT_HINT} in this local time, "
        "exactly as the caller agreed it, for example 2026-03-09T10:00. "
        "Do not add a time zone or convert it.\n"
    )

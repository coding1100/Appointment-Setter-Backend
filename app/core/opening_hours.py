"""
Opening hours a voice agent may book within.

Stored on the agent as {"monday": {"start": "09:00", "end": "17:00"}, ...} in
business-local 24-hour time. A weekday that is not listed is closed.
"""

from datetime import datetime, time, timedelta
from typing import Annotated, Dict, Literal, Mapping, Optional

from pydantic import AfterValidator, BaseModel, field_validator, model_validator

WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
Weekday = Literal["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]


def _parse(value: str) -> time:
    return datetime.strptime(value, "%H:%M").time()


def _spoken(value: time) -> str:
    return value.strftime("%I:%M %p").lstrip("0")


class DayHours(BaseModel):
    start: str
    end: str

    @field_validator("start", "end")
    @classmethod
    def _hh_mm(cls, value: str) -> str:
        try:
            _parse(value)
        except ValueError:
            raise ValueError("use 24-hour HH:MM, for example 09:00") from None
        return value

    @model_validator(mode="after")
    def _closes_after_opening(self) -> "DayHours":
        if _parse(self.end) <= _parse(self.start):
            raise ValueError("closing time must be after opening time")
        return self


def _require_open_day(hours: Dict[Weekday, DayHours]) -> Dict[Weekday, DayHours]:
    if not hours:
        raise ValueError("set opening hours for at least one day")
    return hours


OpeningHours = Annotated[Dict[Weekday, DayHours], AfterValidator(_require_open_day)]


def opening_hours_error(start: datetime, duration_minutes: int, hours: Mapping[str, Mapping[str, str]]) -> Optional[str]:
    """Why a booking at business-local `start` falls outside opening hours, or None if it fits."""
    day = WEEKDAYS[start.weekday()]
    day_hours = hours.get(day)
    if not day_hours:
        return f"the business is closed on {day.title()}s"
    opens, closes = _parse(day_hours["start"]), _parse(day_hours["end"])
    end = start + timedelta(minutes=duration_minutes)
    if start.time() < opens or end.date() != start.date() or end.time() > closes:
        return (
            f"on {day.title()}s the business is open {_spoken(opens)} to {_spoken(closes)}, "
            f"and an appointment takes {duration_minutes} minutes"
        )
    return None


def describe_opening_hours(hours: Mapping[str, Mapping[str, str]], duration_minutes: int) -> str:
    """Prompt block so the agent only offers times it can actually book."""
    lines = [
        f"{day.title()}: {_spoken(_parse(hours[day]['start']))} to {_spoken(_parse(hours[day]['end']))}"
        if day in hours
        else f"{day.title()}: closed"
        for day in WEEKDAYS
    ]
    return (
        "# OPENING HOURS (business local time)\n"
        + "\n".join(lines)
        + f"\nAppointments last {duration_minutes} minutes and must start and finish within these hours. "
        "Only suggest times that fit.\n"
    )

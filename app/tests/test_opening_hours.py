"""
Voice agents need opening hours and a time zone, only book inside those hours,
and tell the caller the real reason a time cannot be booked.
"""

import asyncio
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from app.agents.voice_worker import VoiceAgent
from app.api.v1.schemas.agent import AgentCreate
from app.core.opening_hours import describe_opening_hours, opening_hours_error

NEW_YORK = ZoneInfo("America/New_York")
WEEKDAY_HOURS = {day: {"start": "09:00", "end": "17:00"} for day in ("monday", "tuesday", "wednesday", "thursday", "friday")}

AGENT = {
    "name": "Front desk",
    "voice_id": "Puck",
    "greeting_message": "Thanks for calling the clinic.",
    "service_type": "Healthcare",
    "timezone": "America/New_York",
    "working_hours": WEEKDAY_HOURS,
}


@pytest.mark.parametrize(
    "change, message",
    [
        ({"timezone": None}, "timezone"),
        ({"working_hours": None}, "working_hours"),
        ({"working_hours": {}}, "at least one day"),
        ({"timezone": "Mars/Olympus"}, "unknown time zone"),
        ({"working_hours": {"monday": {"start": "17:00", "end": "09:00"}}}, "after opening"),
        ({"working_hours": {"monday": {"start": "9am", "end": "17:00"}}}, "HH:MM"),
        ({"working_hours": {"funday": {"start": "09:00", "end": "17:00"}}}, "funday"),
    ],
)
def test_agent_requires_valid_hours_and_timezone(change, message):
    payload = {key: value for key, value in {**AGENT, **change}.items() if value is not None}
    with pytest.raises(ValidationError, match=message):
        AgentCreate(**payload)


def test_agent_accepts_hours_and_timezone():
    agent = AgentCreate(**AGENT)
    assert agent.model_dump()["working_hours"]["monday"] == {"start": "09:00", "end": "17:00"}


@pytest.mark.parametrize(
    "local_start, expected",
    [
        (datetime(2026, 11, 2, 9, 0), None),  # Monday, opens
        (datetime(2026, 11, 2, 16, 0), None),  # last slot ends at closing
        (datetime(2026, 11, 2, 8, 30), "open 9:00 AM to 5:00 PM"),
        (datetime(2026, 11, 2, 16, 30), "open 9:00 AM to 5:00 PM"),  # would run past closing
        (datetime(2026, 11, 8, 3, 0), "closed on Sundays"),
    ],
)
def test_opening_hours_error(local_start, expected):
    error = opening_hours_error(local_start, 60, WEEKDAY_HOURS)
    assert error is None if expected is None else expected in error


def test_prompt_lists_every_day():
    block = describe_opening_hours(WEEKDAY_HOURS, 60)
    assert "Monday: 9:00 AM to 5:00 PM" in block
    assert "Sunday: closed" in block


def _book(agent, when):
    return agent.book_appointment(
        customer_name="Maria Lopez",
        customer_phone="+12125552000",
        customer_email="",
        service_type="Annual physical",
        service_address="",
        appointment_datetime=when,
    )


def test_booking_outside_hours_is_refused_with_the_reason(monkeypatch):
    from app.api.v1.services.appointment import appointment_service

    async def must_not_create(**_kwargs):
        raise AssertionError("booked outside opening hours")

    monkeypatch.setattr(appointment_service, "create_appointment", must_not_create)
    agent = VoiceAgent(instructions="test", tenant_id="tenant-1", business_tz=NEW_YORK, working_hours=WEEKDAY_HOURS)

    reply = asyncio.run(_book(agent, "2026-11-08T03:00"))
    assert "closed on Sundays" in reply


def test_unavailable_slot_reason_reaches_the_agent(monkeypatch):
    from app.api.v1.services.appointment import AppointmentSlotUnavailable, appointment_service

    async def conflicting(**_kwargs):
        raise AppointmentSlotUnavailable("Time slot conflicts with existing appointment")

    monkeypatch.setattr(appointment_service, "create_appointment", conflicting)
    agent = VoiceAgent(instructions="test", tenant_id="tenant-1", business_tz=NEW_YORK, working_hours=WEEKDAY_HOURS)

    reply = asyncio.run(_book(agent, "2026-11-09T10:00"))
    assert "conflicts with existing appointment" in reply

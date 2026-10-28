"""
Appointment times from the voice agent are business-local wall-clock time
and must be stored as the matching UTC instant.
"""

import asyncio
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

import pytest

from app.agents.voice_worker import VoiceAgent
from app.core.business_time import describe_current_time, local_wall_clock_to_utc, resolve_business_timezone

NEW_YORK = ZoneInfo("America/New_York")


@pytest.mark.parametrize(
    "agent_value, expected_utc",
    [
        ("2026-11-02T10:00", "2026-11-02T15:00:00+00:00"),  # after DST ends: UTC-5
        ("2026-10-29T15:00", "2026-10-29T19:00:00+00:00"),  # before DST ends: UTC-4
        ("2026-11-02T10:00:00Z", "2026-11-02T15:00:00+00:00"),  # habitual "Z" is ignored
        ("2026-11-02T10:00:00-05:00", "2026-11-02T15:00:00+00:00"),
    ],
)
def test_local_wall_clock_to_utc(agent_value, expected_utc):
    assert local_wall_clock_to_utc(agent_value, NEW_YORK).isoformat() == expected_utc


def test_local_wall_clock_to_utc_rejects_garbage():
    with pytest.raises(ValueError, match="YYYY-MM-DDTHH:MM"):
        local_wall_clock_to_utc("next monday", NEW_YORK)


def test_resolve_business_timezone_skips_missing_and_invalid():
    assert resolve_business_timezone([None, "Not/AZone", "America/Chicago"]).key == "America/Chicago"
    assert resolve_business_timezone([]).key == "UTC"


def test_describe_current_time_gives_local_date_and_zone():
    block = describe_current_time(NEW_YORK, now=datetime(2026, 10, 28, 23, 30, tzinfo=timezone.utc))
    assert "Wednesday, October 28, 2026, 07:30 PM in America/New_York" in block


def test_booking_stores_local_time_as_utc(monkeypatch):
    from app.api.v1.services.appointment import appointment_service

    captured = {}

    async def fake_create(**kwargs):
        captured["stored"] = kwargs["appointment_datetime"]
        return {"id": "appt-1"}

    async def fake_customer_email(_email, _name, when, *_args, **_kwargs):
        captured["emailed"] = when
        return True

    async def fake_team_email(self, **_booking):
        return True

    monkeypatch.setattr(appointment_service, "create_appointment", fake_create)
    monkeypatch.setattr(appointment_service.email_service, "send_appointment_confirmation", fake_customer_email)
    monkeypatch.setattr(VoiceAgent, "_send_team_lead_notification_for_appointment", fake_team_email)

    async def scenario():
        agent = VoiceAgent(instructions="test", tenant_id="tenant-1", business_tz=NEW_YORK)
        await agent.book_appointment(
            customer_name="John Smith",
            customer_phone="+12125550198",
            customer_email="john@example.com",
            service_type="Annual physical",
            service_address="",
            appointment_datetime="2026-11-02T10:00:00Z",
        )
        await agent.drain_background_tasks()

    asyncio.run(scenario())
    assert captured["stored"].isoformat() == "2026-11-02T15:00:00+00:00"
    assert captured["emailed"].strftime("%Y-%m-%d %I:%M %p %Z") == "2026-11-02 10:00 AM EST"

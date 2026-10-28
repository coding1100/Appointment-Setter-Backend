"""
The booking tool must answer the caller without waiting for the team email,
and the team email must still be sent before the job shuts down.
"""

import asyncio
import time

from app.agents.voice_worker import VoiceAgent

TEAM_EMAIL_SECONDS = 0.5


def _patch_booking(monkeypatch, sent):
    from app.api.v1.services.appointment import appointment_service

    async def fake_create(**_kwargs):
        return {"id": "appt-1"}

    async def fake_customer_email(*_args, **_kwargs):
        return True

    async def slow_team_email(self, **booking):
        await asyncio.sleep(TEAM_EMAIL_SECONDS)
        sent.append(booking["appointment_id"])
        return True

    monkeypatch.setattr(appointment_service, "create_appointment", fake_create)
    monkeypatch.setattr(appointment_service.email_service, "send_appointment_confirmation", fake_customer_email)
    monkeypatch.setattr(VoiceAgent, "_send_team_lead_notification_for_appointment", slow_team_email)


def _book(agent):
    return agent.book_appointment(
        customer_name="Maria Lopez",
        customer_phone="+12125552000",
        customer_email="maria@example.com",
        service_type="Annual physical",
        service_address="120 Riverside Dr",
        appointment_datetime="2030-01-07T14:00:00Z",
    )


def test_booking_reply_does_not_wait_for_team_email(monkeypatch):
    sent = []
    _patch_booking(monkeypatch, sent)

    async def scenario():
        agent = VoiceAgent(instructions="test", tenant_id="tenant-1", call_id="call-1")
        started = time.perf_counter()
        reply = await _book(agent)
        elapsed = time.perf_counter() - started

        assert "Appointment booked" in reply
        assert elapsed < TEAM_EMAIL_SECONDS / 2, f"booking reply waited {elapsed:.2f}s for the team email"
        assert sent == []

        await agent.drain_background_tasks()
        assert sent == ["appt-1"]

    asyncio.run(scenario())


def test_drain_is_a_no_op_without_background_work():
    async def scenario():
        agent = VoiceAgent(instructions="test", tenant_id="tenant-1")
        started = time.perf_counter()
        await agent.drain_background_tasks()
        assert time.perf_counter() - started < 0.05

    asyncio.run(scenario())

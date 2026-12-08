"""
The healthcare agent's tools for changing an existing appointment, and its
booking behaviour without an email. A fake in-memory store stands in for
Postgres and keeps the tenant scoping the real queries have.
"""

import asyncio
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from app.agents.voice_worker import VoiceAgent
from app.api.v1.services.appointment import appointment_service
from app.api.v1.services.scheduling import scheduling_service
from app.services.store import store

NY = ZoneInfo("America/New_York")
HOURS = {day: {"start": "08:00", "end": "18:00"} for day in ("monday", "tuesday", "wednesday", "thursday", "friday")}


def _next_weekday_at(hour: int, days_ahead: int = 7) -> datetime:
    """A future weekday at `hour` New York time, as a UTC instant."""
    day = datetime.now(NY).date() + timedelta(days=days_ahead)
    while day.weekday() >= 5:
        day += timedelta(days=1)
    return datetime(day.year, day.month, day.day, hour, tzinfo=NY).astimezone(timezone.utc)


def _row(row_id, tenant_id, phone, when, status="scheduled"):
    return {
        "id": row_id,
        "tenant_id": tenant_id,
        "customer_name": "Maria Lopez",
        "customer_phone": phone,
        "customer_email": None,
        "service_type": "Annual physical",
        "service_details": "Reason: checkup. Patient: returning. Doctor preference: none.",
        "appointment_datetime": when.isoformat(),
        "duration_minutes": 60,
        "status": status,
    }


@pytest.fixture
def db(monkeypatch):
    rows = {}

    async def by_range(tenant_id, start_date, end_date, statuses=None, limit=1000):
        return sorted(
            (
                dict(r)
                for r in rows.values()
                if r["tenant_id"] == tenant_id
                and start_date <= r["appointment_datetime"] <= end_date
                and (not statuses or r["status"] in statuses)
            ),
            key=lambda r: r["appointment_datetime"],
        )

    async def get(appointment_id):
        return dict(rows[appointment_id]) if appointment_id in rows else None

    async def update(appointment_id, data):
        rows[appointment_id].update(data)
        return dict(rows[appointment_id])

    monkeypatch.setattr(store, "list_appointments_by_date_range", by_range)
    monkeypatch.setattr(store, "get_appointment", get)
    monkeypatch.setattr(store, "update_appointment", update)

    async def no_email(*_args, **_kwargs):
        return True

    monkeypatch.setattr(appointment_service.email_service, "send_appointment_reschedule", no_email)
    monkeypatch.setattr(appointment_service.email_service, "send_appointment_cancellation", no_email)
    return rows


def _agent(tenant_id="tenant-a", caller_phone="+12125550142"):
    return VoiceAgent(
        instructions="test",
        tenant_id=tenant_id,
        call_id="call-1",
        business_tz=NY,
        working_hours=HOURS,
        caller_phone=caller_phone,
    )


def run(coro):
    return asyncio.run(coro)


def test_find_uses_caller_id_and_lists_the_appointment(db):
    db["a1"] = _row("a1", "tenant-a", "(212) 555-0142", _next_weekday_at(10))

    reply = run(_agent().find_my_appointments())

    assert reply.startswith("Upcoming appointments:\n1. ")
    assert "10:00 AM" in reply and "Annual physical" in reply


def test_find_never_matches_another_tenants_appointment(db):
    db["other"] = _row("other", "tenant-b", "+12125550142", _next_weekday_at(10))

    reply = run(_agent(tenant_id="tenant-a").find_my_appointments())

    assert reply.startswith("No upcoming appointment found")


def test_find_filters_by_tenant_even_if_the_store_returns_foreign_rows(db, monkeypatch):
    foreign = _row("other", "tenant-b", "+12125550142", _next_weekday_at(10))

    async def leaky(**_kwargs):
        return [foreign]

    monkeypatch.setattr(store, "list_appointments_by_date_range", leaky)

    assert run(appointment_service.find_upcoming_by_phone("tenant-a", "+12125550142")) == []


def test_find_ignores_past_cancelled_and_other_numbers(db):
    db["past"] = _row("past", "tenant-a", "+12125550142", datetime.now(timezone.utc) - timedelta(days=2))
    db["cancelled"] = _row("cancelled", "tenant-a", "+12125550142", _next_weekday_at(9), status="cancelled")
    db["done"] = _row("done", "tenant-a", "+12125550142", _next_weekday_at(11), status="completed")
    db["someone"] = _row("someone", "tenant-a", "+12125550199", _next_weekday_at(12))

    assert run(_agent().find_my_appointments()).startswith("No upcoming appointment found")


def test_find_asks_for_a_number_when_there_is_no_caller_id(db):
    reply = run(_agent(caller_phone="").find_my_appointments())

    assert "Ask the caller" in reply


def test_find_accepts_a_spoken_number(db):
    db["a1"] = _row("a1", "tenant-a", "+12125550142", _next_weekday_at(10))

    reply = run(_agent(caller_phone="").find_my_appointments(phone_number="212 555 0142"))

    assert reply.startswith("Upcoming appointments:")


def test_reschedule_moves_the_appointment_and_keeps_it_holding_its_slot(db):
    db["a1"] = _row("a1", "tenant-a", "+12125550142", _next_weekday_at(10))
    new_local = (_next_weekday_at(14).astimezone(NY)).strftime("%Y-%m-%dT%H:%M")

    async def scenario():
        agent = _agent()
        await agent.find_my_appointments()
        return await agent.reschedule_appointment(1, new_local)

    reply = run(scenario())

    assert reply.startswith("Appointment moved to")
    assert db["a1"]["status"] == "rescheduled"
    assert db["a1"]["appointment_datetime"] == _next_weekday_at(14).isoformat()
    # A rescheduled appointment still blocks its new slot.
    ok, _ = run(scheduling_service.validate_appointment_time("tenant-a", _next_weekday_at(14)))
    assert not ok


def test_reschedule_can_shift_within_its_own_slot(db):
    db["a1"] = _row("a1", "tenant-a", "+12125550142", _next_weekday_at(10))
    shifted = (_next_weekday_at(10) + timedelta(minutes=30)).astimezone(NY).strftime("%Y-%m-%dT%H:%M")

    async def scenario():
        agent = _agent()
        await agent.find_my_appointments()
        return await agent.reschedule_appointment(1, shifted)

    assert run(scenario()).startswith("Appointment moved to")


def test_reschedule_rejects_a_time_outside_opening_hours(db):
    db["a1"] = _row("a1", "tenant-a", "+12125550142", _next_weekday_at(10))
    too_late = _next_weekday_at(20).astimezone(NY).strftime("%Y-%m-%dT%H:%M")

    async def scenario():
        agent = _agent()
        await agent.find_my_appointments()
        return await agent.reschedule_appointment(1, too_late)

    reply = run(scenario())

    assert reply.startswith("Reschedule failed")
    assert db["a1"]["status"] == "scheduled"


def test_reschedule_rejects_a_taken_slot(db):
    db["a1"] = _row("a1", "tenant-a", "+12125550142", _next_weekday_at(10))
    db["a2"] = _row("a2", "tenant-a", "+12125550177", _next_weekday_at(15))
    taken = _next_weekday_at(15).astimezone(NY).strftime("%Y-%m-%dT%H:%M")

    async def scenario():
        agent = _agent()
        await agent.find_my_appointments()
        return await agent.reschedule_appointment(1, taken)

    assert run(scenario()).startswith("Reschedule failed")


def test_reschedule_and_cancel_only_touch_appointments_that_were_found(db):
    db["other"] = _row("other", "tenant-b", "+12125550142", _next_weekday_at(10))
    new_local = _next_weekday_at(14).astimezone(NY).strftime("%Y-%m-%dT%H:%M")

    async def scenario():
        agent = _agent(tenant_id="tenant-a")
        await agent.find_my_appointments()
        return await agent.reschedule_appointment(1, new_local), await agent.cancel_appointment(1)

    reschedule, cancel = run(scenario())

    assert reschedule.startswith("No such appointment")
    assert cancel.startswith("No such appointment")
    assert db["other"]["status"] == "scheduled"


def test_cancel_marks_the_appointment_cancelled(db):
    db["a1"] = _row("a1", "tenant-a", "+12125550142", _next_weekday_at(10))

    async def scenario():
        agent = _agent()
        await agent.find_my_appointments()
        return await agent.cancel_appointment(1)

    reply = run(scenario())

    assert "cancelled" in reply
    assert db["a1"]["status"] == "cancelled"


def test_booking_without_an_email_does_not_promise_one(monkeypatch):
    sent = []

    async def fake_create(**kwargs):
        assert kwargs["customer_email"] is None
        return {"id": "appt-1"}

    async def fail_if_emailed(*_args, **_kwargs):
        sent.append(True)
        return True

    async def team_email(self, **_booking):
        return True

    monkeypatch.setattr(appointment_service, "create_appointment", fake_create)
    monkeypatch.setattr(appointment_service.email_service, "send_appointment_confirmation", fail_if_emailed)
    monkeypatch.setattr(VoiceAgent, "_send_team_lead_notification_for_appointment", team_email)

    async def scenario():
        agent = _agent()
        reply = await agent.book_appointment(
            customer_name="Maria Lopez",
            customer_phone="+12125550142",
            customer_email="",
            service_type="Annual physical",
            service_address="",
            appointment_datetime=_next_weekday_at(10).astimezone(NY).strftime("%Y-%m-%dT%H:%M"),
            service_details="Reason: checkup. Patient: new. Doctor preference: none.",
        )
        await agent.drain_background_tasks()
        return reply

    reply = run(scenario())

    assert reply.startswith("Appointment booked.")
    assert "do NOT mention an email" in reply
    assert sent == []

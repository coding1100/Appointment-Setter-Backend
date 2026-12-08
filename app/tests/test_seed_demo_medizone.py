"""Invariants of the MediZone demo data: nothing here may reach a real person or break the booking rules."""

import importlib.util
import random
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "seed_demo_medizone.py"
FICTIONAL_PHONE = re.compile(r"^\+1\d{3}5550(1\d\d)$")


@pytest.fixture(scope="module")
def seed():
    spec = importlib.util.spec_from_file_location("seed_demo_medizone", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def data(seed):
    rng = random.Random(1)
    now = datetime(2026, 12, 8, 15, 0, tzinfo=timezone.utc)
    patients = seed.build_patients(rng)
    return patients, seed.build_appointments(rng, patients, now), now


def test_patients_are_fictional_and_unique(data, seed):
    patients, _, _ = data

    assert len(patients) == 120
    assert all(FICTIONAL_PHONE.match(p["phone"]) for p in patients)
    assert len({p["phone"] for p in patients}) == 120
    assert all(p["email"].endswith("@example.com") for p in patients)
    assert seed.CLINIC_PHONE not in {p["phone"] for p in patients}
    assert FICTIONAL_PHONE.match(seed.CLINIC_PHONE) and FICTIONAL_PHONE.match(seed.ESCALATION_PHONE)


def test_appointments_fit_opening_hours_and_never_double_book_a_doctor(data, seed):
    _, appointments, _ = data
    booked = set()

    assert 130 <= len(appointments) <= 170
    for a in appointments:
        local = a["start"].astimezone(seed.CLINIC_TZ)
        weekday = local.weekday()
        assert weekday != 6
        hours = seed.SATURDAY_START_HOURS if weekday == 5 else seed.WEEKDAY_START_HOURS
        assert local.hour in hours and local.minute == 0
        assert weekday in a["doctor"]["days"]
        assert a["doctor"]["key"] in seed.SERVICES[a["service"]][1]
        key = (a["doctor"]["key"], a["start"])
        assert key not in booked
        booked.add(key)


def test_upcoming_visits_leave_the_afternoons_open_for_live_bookings(data, seed):
    _, appointments, now = data

    upcoming = [a for a in appointments if a["start"] > now]
    assert upcoming
    assert all(a["start"].astimezone(seed.CLINIC_TZ).hour < 12 for a in upcoming)


def test_status_mix_is_realistic(data):
    _, appointments, now = data
    statuses = {a["status"] for a in appointments}

    assert {"completed", "cancelled", "no_show", "scheduled", "rescheduled"} <= statuses
    assert all(a["status"] in {"scheduled", "rescheduled", "cancelled"} for a in appointments if a["start"] > now + timedelta(days=1))


def test_no_sms_send_is_left_for_the_worker(seed):
    source = SCRIPT.read_text()

    assert '"scheduled"' not in source.split("def seed_sms")[1]
    assert all(camp["status"] in {"completed", "paused"} for camp in seed.CAMPAIGNS)

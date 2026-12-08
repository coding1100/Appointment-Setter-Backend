"""
Seed the MediZone demo clinic: a permanent, fictional US family practice with a
clinic owner login, a voice agent, a chatbot, patients, appointments and SMS
history, so every dashboard screen has realistic data.

Safe to re-run: every record has a stable id derived from a fixed namespace and
each section is skipped once its marker row exists. Nothing here contacts
Twilio, LiveKit or an email server; all phone numbers are in the fictional
555-0100 to 555-0199 range and every SMS row is a finished historical record
(no `scheduled` send exists, so the SMS worker has nothing to pick up).

Usage (inside the backend container):
  MEDIZONE_OWNER_PASSWORD='...' python scripts/seed_demo_medizone.py
When the owner already exists their password is left unchanged.
"""

import argparse
import asyncio
import itertools
import os
import random
import secrets
import sys
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.api.v1.schemas.auth import UserCreate  # noqa: E402
from app.api.v1.services.auth import auth_service  # noqa: E402
from app.api.v1.services.tenant import tenant_service  # noqa: E402
from app.models.auth import UserRole  # noqa: E402
from app.services.database import session_scope  # noqa: E402
from app.services.org_service import org_service  # noqa: E402
from app.services.postgres_models import (  # noqa: E402
    AppointmentDomainModel,
    ChatbotChatMessageModel,
    ChatbotChatSessionModel,
    ContactModel,
    ScheduledSendModel,
    SmsCampaignEnrollmentModel,
    SmsCampaignModel,
    SmsConversationModel,
    SmsLeadModel,
    SmsMessageModel,
    SmsSuppressionModel,
)
from app.services.store import store  # noqa: E402

NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "https://medizone.example/demo-seed")
CLINIC_TZ = ZoneInfo("America/New_York")
UTC = timezone.utc

CLINIC_NAME = "MediZone"
CLINIC_PHONE = "+17045550142"
ESCALATION_PHONE = "+17045550100"
OWNER_EMAIL = "owner@medizone.example"
ADDRESS = "418 Meridian Park Way, Suite 210, Charlotte, NC 28203"

WORKING_HOURS = {
    **{day: {"start": "08:00", "end": "18:00"} for day in ("monday", "tuesday", "wednesday", "thursday", "friday")},
    "saturday": {"start": "09:00", "end": "13:00"},
}
WEEKDAY_START_HOURS = [8, 9, 10, 11, 13, 14, 15, 16, 17]  # 12:00 is lunch
SATURDAY_START_HOURS = [9, 10, 11, 12]

DOCTORS = [
    {"key": "raman", "name": "Dr. Priya Raman", "specialty": "Family medicine", "days": {0, 1, 2, 3, 4}},
    {"key": "okafor", "name": "Dr. Daniel Okafor", "specialty": "Family and sports medicine", "days": {0, 1, 3, 4}},
    {"key": "vasquez", "name": "Dr. Elena Vasquez", "specialty": "Pediatrics", "days": {0, 1, 2, 3, 5}},
    {"key": "brooks", "name": "Dr. Hannah Brooks", "specialty": "Women's health", "days": {1, 2, 3, 4}},
    {"key": "patel", "name": "Nina Patel, NP", "specialty": "Nurse practitioner", "days": {0, 1, 2, 3, 4, 5}},
]

# name -> (weight, eligible doctor keys, patient pool, reasons)
SERVICES = {
    "Annual physical": (22, ["raman", "okafor", "patel"], "adult", ["Annual physical", "Yearly check-up", "Routine physical"]),
    "Sick visit": (16, ["raman", "okafor", "patel", "vasquez"], "any", ["Sick visit", "Not feeling well, wants to be seen"]),
    "Follow-up visit": (14, ["raman", "okafor", "brooks", "patel"], "adult", ["Follow-up from last visit", "Follow-up appointment"]),
    "Flu shot and vaccinations": (12, ["patel", "vasquez", "raman"], "any", ["Flu shot", "Vaccination update", "Flu shot for the family"]),
    "Pediatric well-child visit": (10, ["vasquez"], "child", ["Well-child check", "Routine child check-up"]),
    "Women's health exam": (7, ["brooks"], "woman", ["Annual women's health exam", "Routine women's health visit"]),
    "Lab draw": (6, ["patel"], "adult", ["Routine lab work", "Bloodwork ordered by the clinic"]),
    "Telehealth consult": (5, ["raman", "okafor", "brooks", "patel"], "adult", ["Video visit", "Telehealth check-in"]),
    "Chronic care review": (5, ["raman", "okafor"], "adult", ["Chronic care review", "Quarterly care review"]),
    "Sports or school physical": (3, ["okafor", "vasquez", "patel"], "child", ["School physical", "Sports physical", "Camp forms"]),
}
INSURANCE = "We accept most major commercial plans and Medicare. Coverage depends on your plan, so please confirm with the front desk."

FEMALE_FIRST = ["Olivia", "Sophia", "Isabella", "Mia", "Charlotte", "Amelia", "Harper", "Evelyn", "Abigail", "Emily", "Ella", "Avery", "Scarlett", "Grace", "Chloe", "Victoria", "Riley", "Aria", "Lily", "Zoey", "Hannah", "Nora", "Layla", "Stella", "Maya", "Naomi", "Alice", "Ruth", "Claire", "Lucia", "Tessa", "Monica", "Joanna", "Priscilla", "Renee", "Dana", "Carla", "Yasmin", "Imani", "Keiko", "Bianca", "Marisol", "Leah", "Vera", "Gwen", "Paula", "Selena", "Tamara", "Wendy", "Joy"]
MALE_FIRST = ["Liam", "Noah", "Oliver", "Elijah", "James", "William", "Benjamin", "Lucas", "Henry", "Theodore", "Jack", "Levi", "Alexander", "Mason", "Ethan", "Daniel", "Jacob", "Logan", "Jackson", "Sebastian", "Aiden", "Owen", "Samuel", "Gabriel", "Carter", "Anthony", "Hector", "Marcus", "Dennis", "Victor", "Raymond", "Felix", "Omar", "Tariq", "Andre", "Kenji", "Rafael", "Calvin", "Trevor", "Stuart", "Gordon", "Lawrence", "Nathan", "Isaac", "Darius", "Miles", "Reuben", "Walter", "Julian", "Dmitri"]
CHILD_FIRST = ["Ava", "Leo", "Zoe", "Max", "Ivy", "Eli", "Nina", "Theo", "Ruby", "Finn", "Cora", "Milo", "Piper", "Kai", "Lena", "Owen", "June", "Beau", "Rosa", "Sam"]
LAST_NAMES = ["Alvarez", "Bennett", "Castillo", "Dawson", "Ellison", "Fitzgerald", "Gallagher", "Hawkins", "Ibrahim", "Jensen", "Kowalski", "Lindqvist", "Montgomery", "Nakamura", "Okonkwo", "Pemberton", "Quintero", "Rosenberg", "Sutherland", "Tran", "Underwood", "Vance", "Whitfield", "Yamamoto", "Zielinski", "Abernathy", "Brennan", "Calloway", "Delgado", "Eriksen", "Fontaine", "Grayson", "Holloway", "Iverson", "Jaramillo", "Kendrick", "Lockwood", "Mendoza", "Norwood", "Osei", "Prescott", "Rutledge", "Salazar", "Thornton", "Ugarte", "Valdez", "Winslow", "Xiong", "Yoon", "Zamora"]


def sid(kind: str, key: Any) -> str:
    """Stable id: the same kind and key always give the same uuid."""
    return str(uuid.uuid5(NAMESPACE, f"{kind}:{key}"))


def iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def local_to_utc(day: date, hour: int, minute: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=CLINIC_TZ).astimezone(UTC)


# ---------------------------------------------------------------------------
# Tenant, owner, agents
# ---------------------------------------------------------------------------


async def seed_identity(owner_password: str) -> Dict[str, Any]:
    tenant_id = sid("tenant", "medizone")
    now = iso(datetime.now(UTC))

    tenant = await store.get_tenant(tenant_id)
    if not tenant:
        clash = await store.get_tenant_by_name_lower(CLINIC_NAME.lower())
        if clash:
            raise SystemExit(f"A tenant named {CLINIC_NAME} already exists with a different id ({clash['id']}); not seeding.")
        tenant = await store.create_tenant(
            {
                "id": tenant_id,
                "name": CLINIC_NAME,
                "name_lower": CLINIC_NAME.lower(),
                "owner_email": OWNER_EMAIL,
                "timezone": "America/New_York",
                "status": "active",
                "created_at": now,
                "updated_at": now,
            }
        )
    await tenant_service.ensure_org_mapping_for_tenant(tenant)
    customer_org = await store.get_org_by_legacy_tenant_id(tenant_id, prefer_customer=True)

    if not await store.get_business_config(tenant_id):
        await store.create_business_config(
            {
                "id": sid("business-config", tenant_id),
                "tenant_id": tenant_id,
                "business_name": CLINIC_NAME,
                "industry": "Healthcare",
                "service_area": ["28203", "Charlotte, NC"],
                "working_hours": WORKING_HOURS,
                "appointment_duration": 60,
                "buffer_time": 15,
                "timezone": "America/New_York",
                "contact_email": "frontdesk@medizone.example",
                "contact_phone": CLINIC_PHONE,
                "address": ADDRESS,
                "website": "https://medizone.example",
                "description": "MediZone is a family medicine practice offering primary care for adults and children, women's health and same-week sick visits.",
                "doctors": [{"name": d["name"], "specialty": d["specialty"]} for d in DOCTORS],
                "services": list(SERVICES),
                "insurance": INSURANCE,
                "created_at": now,
                "updated_at": now,
            }
        )
    if not await store.get_agent_settings(tenant_id):
        await store.create_agent_settings(
            {
                "id": sid("agent-settings", tenant_id),
                "tenant_id": tenant_id,
                "greeting_script": "Thank you for calling MediZone, this is Sofia. How can I help you today?",
                "recording_disclosure": "This call may be recorded for quality and training.",
                "escalation_phone": ESCALATION_PHONE,
                "created_at": now,
                "updated_at": now,
            }
        )

    owner = await auth_service.get_user_by_email(OWNER_EMAIL)
    owner_created = owner is None
    if owner_created:
        owner = await auth_service.create_user(
            UserCreate(
                email=OWNER_EMAIL,
                username="medizone.owner",
                password=owner_password,
                first_name="Morgan",
                last_name="Ellis",
                role=UserRole.TENANT_ADMIN,
            )
        )
        owner = await auth_service.update_user_fields(
            owner["id"],
            {
                "is_verified": True,
                "is_email_verified": True,
                "status": "active",
                "is_active": True,
                "allowed_app_ids": ["appointment_setter", "chatbot_agents", "sms"],
                "default_app_id": "appointment_setter",
                "active_org_id": customer_org["id"],
            },
        )
    await org_service.create_membership(org_id=customer_org["id"], user_id=owner["id"], role="customer_owner")

    voice_agent_id = sid("voice-agent", tenant_id)
    if not await store.get_agent(voice_agent_id):
        await store.create_agent(
            {
                "id": voice_agent_id,
                "agent_type": "voice",
                "tenant_id": tenant_id,
                "name": "Sofia",
                "voice_id": "Kore",
                "language": "en-US",
                "greeting_message": "Thank you for calling MediZone, this is Sofia. How can I help you today?",
                "service_type": "Healthcare",
                "system_prompt": "",
                "timezone": "America/New_York",
                "working_hours": WORKING_HOURS,
                "status": "active",
                "created_at": now,
                "updated_at": now,
            }
        )
    phone_id = sid("phone-number", CLINIC_PHONE)
    if not await store.get_phone_number(phone_id):
        # Placeholder line in the fictional 555-01xx range: no Twilio number is bought or attached.
        await store.create_phone_number(
            {
                "id": phone_id,
                "tenant_id": tenant_id,
                "agent_id": voice_agent_id,
                "phone_number": CLINIC_PHONE,
                "twilio_integration_id": "",
                "status": "active",
                "usage_role": "voice_agent_inbound",
                "role_status": "active",
                "created_at": now,
                "updated_at": now,
            }
        )

    chatbot_id = sid("chatbot", tenant_id)
    if not await store.get_chatbot_agent(chatbot_id):
        await store.create_chatbot_agent(chatbot_payload(chatbot_id, owner["id"], now))

    return {
        "tenant_id": tenant_id,
        "customer_org_id": customer_org["id"],
        "owner_id": owner["id"],
        "owner_created": owner_created,
        "voice_agent_id": voice_agent_id,
        "chatbot_id": chatbot_id,
    }


def chatbot_payload(chatbot_id: str, owner_id: str, now: str) -> Dict[str, Any]:
    facts = (
        f"MediZone is a family medicine clinic at {ADDRESS}. Phone {CLINIC_PHONE[2:5]}-{CLINIC_PHONE[5:8]}-{CLINIC_PHONE[8:]}. "
        "Hours: Monday to Friday 8:00 AM to 6:00 PM, Saturday 9:00 AM to 1:00 PM, closed Sunday. "
        "Doctors: " + "; ".join(f"{d['name']} ({d['specialty']})" for d in DOCTORS) + ". "
        "Services: " + ", ".join(SERVICES) + ". " + INSURANCE + " Free parking is behind the building."
    )
    return {
        "id": chatbot_id,
        "agent_type": "chatbot",
        "owner_user_id": owner_id,
        "name": "MediZone Virtual Assistant",
        "welcome_message": "Hi, welcome to MediZone. I can help with hours, doctors, services and booking. How can I help?",
        "allowed_origins": ["https://medizone.example"],
        "theme": {"primary_color": "#0F766E", "background_color": "#FFFFFF", "text_color": "#0F172A"},
        "status": "active",
        "domain_key": "healthcare",
        "custom_domain_name": None,
        "behavior_config": {
            "persona": "MediZone front desk assistant",
            "goal": "Help visitors with scheduling, clinic information and general administrative questions.",
            "tone": "friendly",
            "response_style": "concise",
            "allowed_topics": ["appointments", "hours", "doctors", "services", "location", "insurance basics"],
            "blocked_topics": ["medical advice", "diagnosis", "treatment guidance", "medication"],
            "escalation_instructions": "For emergencies tell the user to call 911 (988 for a mental health crisis). For anything else you cannot answer, offer the front desk at 704-555-0142.",
            "custom_instructions": "",
            "language": "en",
        },
        "knowledge_config": {
            "business_facts": facts,
            "faq_items": [
                {"question": "Do you take walk-ins?", "answer": "We prefer appointments, but call the front desk and we will fit you in when we can."},
                {"question": "Which insurance do you accept?", "answer": INSURANCE},
                {"question": "Where do I park?", "answer": "There is free parking behind the building, with entrances on Meridian Park Way."},
            ],
        },
        "launcher_config": {
            "mode": "launcher",
            "position": "bottom-right",
            "button_label": "Chat with us",
            "button_icon": "message-circle",
            "accent_color": "#0F766E",
        },
        "embed_token_version": 1,
        "created_at": now,
        "updated_at": now,
    }


# ---------------------------------------------------------------------------
# Patients (contacts) and appointments
# ---------------------------------------------------------------------------


def build_patients(rng: random.Random) -> List[Dict[str, Any]]:
    """120 fictional patients with unique 555-01xx phones and example.com emails."""
    phones = [f"+1{area}5550{n:03d}"[:12] for area in ("704", "980") for n in range(100, 200)]
    phones = [p for p in phones if p not in (CLINIC_PHONE, ESCALATION_PHONE)]
    rng.shuffle(phones)
    firsts = [(n, "woman") for n in FEMALE_FIRST] + [(n, "adult") for n in MALE_FIRST] + [(n, "child") for n in CHILD_FIRST]
    rng.shuffle(firsts)
    lasts = LAST_NAMES[:]
    patients = []
    for index, (first, kind) in enumerate(firsts[:120]):
        last = lasts[index % len(lasts)]
        patients.append(
            {
                "index": index,
                "id": sid("contact", index),
                "name": f"{first} {last}",
                "first": first,
                "kind": kind,
                "phone": phones[index],
                "email": f"{first.lower()}.{last.lower()}{index}@example.com",
            }
        )
    return patients


def doctor_by_key(key: str) -> Dict[str, Any]:
    return next(d for d in DOCTORS if d["key"] == key)


def build_appointments(rng: random.Random, patients: List[Dict[str, Any]], now: datetime) -> List[Dict[str, Any]]:
    """About 150 visits from six weeks ago to two weeks ahead, inside opening hours.

    A doctor is never booked twice at the same start. Upcoming days keep a few
    consecutive morning visits so the afternoons stay open for live demo
    bookings (the booking check blocks the hour either side of a visit).
    """
    today = now.astimezone(CLINIC_TZ).date()
    pools = {
        "child": [p for p in patients if p["kind"] == "child"],
        "woman": [p for p in patients if p["kind"] == "woman"],
        "adult": [p for p in patients if p["kind"] in ("woman", "adult")],
        "any": patients,
    }
    cycles = {name: itertools.cycle(rng.sample(pool, len(pool))) for name, pool in pools.items()}
    names = list(SERVICES)
    weights = [SERVICES[n][0] for n in names]
    taken = set()
    slots: List[tuple] = []  # (day, hour)

    for offset in range(-42, 15):
        day = today + timedelta(days=offset)
        weekday = day.weekday()
        if weekday == 6:
            continue
        hours = SATURDAY_START_HOURS if weekday == 5 else WEEKDAY_START_HOURS
        if offset < 0:
            count = rng.choice([2, 2, 3]) if weekday == 5 else rng.choice([2, 3, 3, 4, 4])
            for _ in range(count):
                slots.append((day, rng.choices(hours, weights=[3 if h < 12 else 2 for h in hours])[0]))
        else:
            count = 2 if weekday == 5 else rng.choice([2, 3, 3])
            morning = [h for h in hours if h < 12]
            first = rng.randint(0, len(morning) - count)
            slots.extend((day, h) for h in morning[first : first + count])

    appointments: List[Dict[str, Any]] = []
    seen_patient = set()
    for day, hour in sorted(slots):
        start = local_to_utc(day, hour)
        pick = None
        for _ in range(12):
            name = rng.choices(names, weights=weights)[0]
            options = [k for k in SERVICES[name][1] if day.weekday() in doctor_by_key(k)["days"] and (k, start) not in taken]
            if options:
                pick = (name, rng.choice(options))
                break
        if not pick:
            continue
        service, doctor_key = pick
        taken.add((doctor_key, start))
        doctor = doctor_by_key(doctor_key)
        patient = next(cycles[SERVICES[service][2]])
        if service == "Sports or school physical" and rng.random() < 0.4:
            patient = next(cycles["adult"])
        patient_type = "returning" if patient["id"] in seen_patient else "new"
        seen_patient.add(patient["id"])
        appointments.append(
            {
                "index": len(appointments),
                "start": start,
                "service": service,
                "doctor": doctor,
                "patient": patient,
                "patient_type": patient_type,
                "reason": rng.choice(SERVICES[service][3]),
                "source": rng.choices(["voice_agent", "chatbot", "front_desk"], weights=[45, 20, 35])[0],
                "prefers_doctor": rng.random() < 0.55,
                "has_email": rng.random() < 0.8,
            }
        )

    upcoming = [a for a in appointments if a["start"] > now + timedelta(days=1)]
    for a in appointments:
        a["status"] = status_for(rng, a, now)
    for a in rng.sample(upcoming, min(6, len(upcoming))):
        a["status"] = "rescheduled"
    for a in rng.sample([x for x in upcoming if x["status"] == "scheduled"], 2):
        a["status"] = "cancelled"
    return appointments


def status_for(rng: random.Random, appointment: Dict[str, Any], now: datetime) -> str:
    if appointment["start"] > now:
        return "scheduled"
    roll = rng.random()
    return "completed" if roll < 0.82 else "cancelled" if roll < 0.92 else "no_show"


def booking_time(rng: random.Random, appointment: Dict[str, Any], now: datetime) -> datetime:
    """When the visit was booked: days ahead of the visit, sometimes out of hours for voice and chat."""
    start = appointment["start"]
    local = start.astimezone(CLINIC_TZ).date() - timedelta(days=rng.randint(1, 14))
    out_of_hours = appointment["source"] != "front_desk" and rng.random() < 0.3
    hour = rng.choice([5, 6, 7, 19, 20, 21, 22]) if out_of_hours else rng.randint(8, 17)
    created = local_to_utc(local, hour, rng.randint(0, 59))
    if created >= min(now, start):
        created = min(now, start) - timedelta(minutes=rng.randint(10, 600))
    return created


def appointment_rows(rng: random.Random, appointments: List[Dict[str, Any]], ids: Dict[str, Any], now: datetime) -> List[AppointmentDomainModel]:
    rows = []
    for a in appointments:
        patient, doctor, start = a["patient"], a["doctor"], a["start"]
        created = booking_time(rng, a, now)
        updated = created
        status = a["status"]
        data: Dict[str, Any] = {
            "id": sid("appointment", a["index"]),
            "tenant_id": ids["tenant_id"],
            "legacy_tenant_id": ids["tenant_id"],
            "customer_org_id": ids["customer_org_id"],
            "call_id": f"demo-call-{sid('call', a['index'])[:8]}" if a["source"] == "voice_agent" else None,
            "customer_name": patient["name"],
            "customer_phone": patient["phone"],
            "customer_email": patient["email"] if a["has_email"] else None,
            "service_type": a["service"],
            "service_address": "",
            "appointment_datetime": iso(start),
            "duration_minutes": 60,
            "service_details": (
                f"Reason: {a['reason']}. Patient: {a['patient_type']}. "
                f"Doctor preference: {doctor['name'] if a['prefers_doctor'] else 'none'}."
            ),
            "status": status,
            "appointment_data": {
                "source": a["source"],
                "doctor": doctor["name"],
                "patient_type": a["patient_type"],
                "contact_id": patient["id"],
                "demo_seed": "medizone",
            },
        }
        if status == "completed":
            updated = start + timedelta(minutes=55)
            data["completed_at"] = iso(updated)
        elif status == "no_show":
            updated = start + timedelta(minutes=20)
            data["no_show_at"] = iso(updated)
        elif status == "cancelled":
            updated = max(created, start - timedelta(hours=rng.randint(4, 72)))
            updated = min(updated, now)
            data["cancelled_at"] = iso(updated)
            data["cancellation_reason"] = rng.choice(["Cancelled by the patient on a phone call", "Cancelled by text message", "Schedule conflict", "Patient asked to rebook later"])
        elif status == "rescheduled":
            updated = min(now, created + timedelta(days=rng.randint(1, 3)))
            data["previous_appointment_datetime"] = iso(start - timedelta(days=rng.choice([1, 2, 3])))
            data["reschedule_reason"] = rng.choice(["Rescheduled by the patient on a phone call", "Rescheduled from the schedule"])
        data["created_at"], data["updated_at"] = iso(created), iso(updated)
        rows.append(
            AppointmentDomainModel(
                id=data["id"],
                tenant_id=ids["tenant_id"],
                status=status,
                appointment_datetime=data["appointment_datetime"],
                data=data,
                created_at=created,
                updated_at=updated,
            )
        )
    return rows


def seed_patients_and_appointments(rng: random.Random, ids: Dict[str, Any], patients: List[Dict[str, Any]], now: datetime) -> Dict[str, int]:
    appointments = build_appointments(rng, patients, now)
    first_visit = {}
    for a in appointments:
        first_visit.setdefault(a["patient"]["id"], a["start"])
    with session_scope() as session:
        if session.get(AppointmentDomainModel, sid("appointment", 0)) is not None:
            return {"contacts": 0, "appointments": 0}
        rows = appointment_rows(rng, appointments, ids, now)
        for p in patients:
            created = min(now, first_visit.get(p["id"], now) - timedelta(days=rng.randint(2, 20)))
            source = rng.choice(["voice_agent", "chatbot", "front_desk", "website_form"])
            session.add(
                ContactModel(
                    id=p["id"],
                    tenant_id=ids["tenant_id"],
                    data={
                        "id": p["id"],
                        "tenant_id": ids["tenant_id"],
                        "name": p["name"],
                        "email": p["email"],
                        "phone_number": p["phone"],
                        "source": source,
                        "demo_seed": "medizone",
                        "created_at": iso(created),
                    },
                    created_at=created,
                    updated_at=created,
                )
            )
        session.add_all(rows)
    return {"contacts": len(patients), "appointments": len(rows)}


# ---------------------------------------------------------------------------
# Chatbot sessions
# ---------------------------------------------------------------------------

DOCTOR_LINE = "; ".join(f"{d['name']} ({d['specialty']})" for d in DOCTORS)
NO_ADVICE = "I can't give medical advice, but I can help you book a visit so a clinician can answer that. If it feels urgent, please call 911 (or 988 for a mental health crisis)."

CHAT_SCRIPTS = [
    [("visitor", "What are your hours?"), ("bot", "We're open Monday to Friday 8:00 AM to 6:00 PM and Saturday 9:00 AM to 1:00 PM. We're closed on Sundays."), ("visitor", "Great, thanks!"), ("bot", "You're welcome. Anything else I can help with?")],
    [("visitor", "Where are you located? Is there parking?"), ("bot", "We're at 418 Meridian Park Way, Suite 210, Charlotte, NC 28203. There's free parking behind the building."), ("visitor", "Perfect, see you soon."), ("bot", "Great, we look forward to seeing you.")],
    [("visitor", "Do you take insurance?"), ("bot", "We accept most major commercial plans and Medicare. Coverage depends on your plan, so please confirm with the front desk at 704-555-0142."), ("visitor", "Ok I'll call. Thanks"), ("bot", "Happy to help. Have a good day.")],
    [("visitor", "I'd like to book an annual physical."), ("bot", "Happy to help. Our annual physicals are with Dr. Priya Raman, Dr. Daniel Okafor or Nina Patel, NP. You can book by calling 704-555-0142 any time, our phone receptionist will find a time. Would you like our hours too?"), ("visitor", "Yes please"), ("bot", "Monday to Friday 8:00 AM to 6:00 PM and Saturday 9:00 AM to 1:00 PM.")],
    [("visitor", "Do you do flu shots? Is it walk-in?"), ("bot", "Yes, we offer flu shots and other vaccinations. We prefer appointments, but call the front desk at 704-555-0142 and we'll fit you in when we can."), ("visitor", "Thanks")],
    [("visitor", "Which doctors do you have?"), ("bot", f"Our team: {DOCTOR_LINE}."), ("visitor", "Is there someone for kids?"), ("bot", "Yes, Dr. Elena Vasquez is our pediatrician. She sees children for well-child visits, vaccinations and school physicals.")],
    [("visitor", "I have a headache that won't go away. What should I take?"), ("bot", NO_ADVICE), ("visitor", "Ok, can I get an appointment this week?"), ("bot", "You can call 704-555-0142 and the receptionist will look for the soonest time. Would you like the opening hours?")],
    [("visitor", "My chest hurts and I feel dizzy"), ("bot", "That could be an emergency. Please call 911 right now. If you are in crisis you can also call or text 988. I can't give medical advice, but please get help immediately.")],
    [("visitor", "Do you have a women's health doctor?"), ("bot", "Yes, Dr. Hannah Brooks provides women's health exams and follow-up visits. She is in the clinic Tuesday to Friday. You can book by calling 704-555-0142."), ("visitor", "Thank you")],
    [("visitor", "Can I do a video visit?"), ("bot", "Yes, we offer telehealth consults with Dr. Raman, Dr. Okafor, Dr. Brooks and Nina Patel, NP. Call the front desk at 704-555-0142 to set one up.")],
    [("visitor", "What does my kid need for a school physical?"), ("bot", "I can't advise on medical requirements, but our front desk can tell you what to bring. School and sports physicals are offered by Dr. Okafor, Dr. Vasquez and Nina Patel, NP. Call 704-555-0142 to book."), ("visitor", "Got it")],
    [("visitor", "Is it ok to take ibuprofen with my other medicine?"), ("bot", NO_ADVICE), ("visitor", "Fine, I'll call my pharmacist"), ("bot", "That sounds like a good idea. Is there anything about scheduling I can help with?")],
    [("visitor", "I need to reschedule my appointment"), ("bot", "I can't change appointments in chat. Please call 704-555-0142 and our receptionist can move or cancel it for you, even outside office hours."), ("visitor", "Ok will do")],
    [("visitor", "Do you see patients on Sundays?"), ("bot", "We're closed on Sundays. Our Saturday hours are 9:00 AM to 1:00 PM, and Monday to Friday 8:00 AM to 6:00 PM.")],
]
HUMAN_HANDOFF = [("visitor", "Hi, I want to talk to someone about moving my visit and a billing question."), ("bot", "I'll let the front desk know so a person can help you. Please stay on this page."), ("human", "Hi, this is the MediZone front desk. I can help with both. What is the name on the appointment?")]
VISITOR_PAGES = [("/", "MediZone Family Medicine"), ("/services", "Services | MediZone"), ("/doctors", "Our doctors | MediZone"), ("/contact", "Contact | MediZone")]


def seed_chats(rng: random.Random, ids: Dict[str, Any], now: datetime) -> int:
    first_id = sid("chat-session", 0)
    with session_scope() as session:
        if session.get(ChatbotChatSessionModel, first_id) is not None:
            return 0
        total = 25
        for index in range(total):
            session_id = sid("chat-session", index)
            script = HUMAN_HANDOFF if index == total - 1 else CHAT_SCRIPTS[index % len(CHAT_SCRIPTS)]
            days_back = 42 - index * 42 / total + rng.random()
            started = now - timedelta(days=days_back, hours=rng.randint(0, 11))
            if index >= total - 3:
                started = now - timedelta(minutes=rng.randint(20, 240))
            open_session = index >= total - 3
            human = index == total - 1
            visitor_session = f"vis_{sid('visitor', index).replace('-', '')[:16]}"
            token = "".join(ch for ch in visitor_session if ch.isalnum())[:6]
            page, title = VISITOR_PAGES[index % len(VISITOR_PAGES)]
            welcome = "Hi, welcome to MediZone. I can help with hours, doctors, services and booking. How can I help?"
            lines = [("bot", welcome)] + script
            moment = started
            last_text = ""
            for position, (sender, text) in enumerate(lines):
                moment = moment + timedelta(seconds=rng.randint(4, 40) if sender == "bot" else rng.randint(15, 90))
                message_id = sid("chat-message", f"{index}:{position}")
                session.add(
                    ChatbotChatMessageModel(
                        id=message_id,
                        session_id=session_id,
                        sender_type=sender,
                        sender_id=ids["owner_id"] if sender == "human" else None,
                        content=text,
                        data={
                            "id": message_id,
                            "session_id": session_id,
                            "chatbot_id": ids["chatbot_id"],
                            "sender_type": sender,
                            "sender_id": ids["owner_id"] if sender == "human" else None,
                            "content": text,
                            "created_at": iso(moment),
                        },
                        created_at=moment,
                        updated_at=moment,
                    )
                )
                last_text = text
            data = {
                "id": session_id,
                "chatbot_id": ids["chatbot_id"],
                "owner_user_id": ids["owner_id"],
                "origin": "https://medizone.example",
                "page_url": f"https://medizone.example{page}",
                "page_title": title,
                "visitor_session_id": visitor_session,
                "visitor_label": f"Visitor {token}",
                "is_returning_visitor": index % 5 == 4,
                "status": "open" if open_session else "closed",
                "control_mode": "human" if human else "bot",
                "assigned_operator_id": ids["owner_id"] if human else None,
                "assigned_operator_name": "Morgan Ellis" if human else None,
                "started_at": iso(started),
                "last_activity_at": iso(moment),
                "last_restored_at": None,
                "taken_over_at": iso(moment) if human else None,
                "released_at": None,
                "closed_at": None if open_session else iso(moment + timedelta(minutes=rng.randint(2, 30))),
                "last_message_preview": last_text[:140],
                "demo_seed": "medizone",
            }
            session.add(
                ChatbotChatSessionModel(
                    id=session_id,
                    chatbot_id=ids["chatbot_id"],
                    owner_user_id=ids["owner_id"],
                    visitor_session_id=visitor_session,
                    origin="https://medizone.example",
                    status=data["status"],
                    control_mode=data["control_mode"],
                    assigned_operator_id=data["assigned_operator_id"],
                    assigned_operator_name=data["assigned_operator_name"],
                    data=data,
                    created_at=started,
                    updated_at=moment,
                )
            )
    return total


# ---------------------------------------------------------------------------
# SMS: leads, three finished campaigns, conversations, suppressions
# ---------------------------------------------------------------------------

CAMPAIGNS = [
    {
        "key": "flu",
        "name": "Flu shot drive",
        "status": "completed",
        "size": 26,
        "days_ago": 34,
        "steps": [
            {"body": "Hi {{name}}, flu shot season is here. Book yours at MediZone by calling 704-555-0142. Reply STOP to opt out.", "delay_minutes": 0},
            {"body": "Hi {{name}}, a quick reminder that flu shots are available at MediZone this week. Call 704-555-0142. Reply STOP to opt out.", "delay_minutes": 2880},
        ],
    },
    {
        "key": "reminders",
        "name": "Appointment reminders",
        "status": "completed",
        "size": 30,
        "days_ago": 20,
        "steps": [{"body": "Hi {{name}}, this is MediZone. A reminder of your visit tomorrow with {{doctor}}. Reply STOP to opt out.", "delay_minutes": 0}],
    },
    {
        "key": "recall",
        "name": "Annual physical recall",
        "status": "paused",
        "size": 28,
        "days_ago": 9,
        "steps": [
            {"body": "Hi {{name}}, it has been a year since your last physical at MediZone. Call 704-555-0142 to book. Reply STOP to opt out.", "delay_minutes": 0},
            {"body": "Hi {{name}}, we still have openings for annual physicals this month. Call 704-555-0142. Reply STOP to opt out.", "delay_minutes": 4320},
        ],
    },
]
THANKS_REPLIES = ["Thanks, see you then!", "Got it, thank you", "Yes I'll be there", "Thank you!"]
HUMAN_REPLIES = ["Can I come in Thursday instead?", "Do you have anything after 5?", "Is the flu shot covered by my insurance?", "Please call me tomorrow morning", "Can I bring my daughter too?"]
STAFF_FOLLOW_UP = "Hi, this is the MediZone front desk. We have called you back about your message. Thank you!"
WAITING_FOR_TEAM = 4


def seed_sms(rng: random.Random, ids: Dict[str, Any], patients: List[Dict[str, Any]], now: datetime) -> Dict[str, int]:
    """Leads, three finished campaigns and their history. No row is left in a state the SMS worker would send."""
    tenant_id = ids["tenant_id"]
    adults = [p for p in patients if p["kind"] != "child"]
    with session_scope() as session:
        if session.get(SmsCampaignModel, sid("sms-campaign", CAMPAIGNS[0]["key"])) is not None:
            return {}
        leads: List[Dict[str, Any]] = []
        for position, p in enumerate(rng.sample(adults, 70)):
            created = now - timedelta(days=rng.randint(45, 70), hours=rng.randint(0, 12))
            lead_id = sid("sms-lead", p["id"])
            data = {
                "id": lead_id,
                "tenant_id": tenant_id,
                "phone_number": p["phone"],
                "status": "completed",
                "name": p["name"].split()[0],
                "merge_fields": {"doctor": rng.choice(DOCTORS)["name"], "full_name": p["name"]},
                "source": "Website form" if position % 5 == 0 else "Patient list",
                "demo_seed": "medizone",
            }
            leads.append({"id": lead_id, "phone": p["phone"], "data": data, "created": created, "opted_out": False})

        counts = {"leads": len(leads), "campaigns": 0, "enrollments": 0, "sends": 0, "messages": 0, "conversations": 0, "suppressions": 0}
        thread: Dict[str, List[Dict[str, Any]]] = {}

        def note(lead: Dict[str, Any], message_id: str, at: datetime, direction: str, body: str, status: str, campaign_id: Optional[str] = None, **extra: Any) -> None:
            outbound = direction == "outbound"
            thread.setdefault(lead["id"], []).append(
                {"id": message_id, "campaign_id": campaign_id, "direction": direction, "status": status, "from": CLINIC_PHONE if outbound else lead["phone"], "to": lead["phone"] if outbound else CLINIC_PHONE, "body": body, "at": at, **extra}
            )

        offset = 0
        waiting_candidates: List[Dict[str, Any]] = []
        for camp in CAMPAIGNS:
            members = [lead for lead in leads[offset : offset + camp["size"]] if not lead["opted_out"]]
            offset += camp["size"] - 6  # consecutive campaigns overlap on a few leads
            campaign_id = sid("sms-campaign", camp["key"])
            created = now - timedelta(days=camp["days_ago"], hours=3)
            session.add(
                SmsCampaignModel(
                    id=campaign_id,
                    tenant_id=tenant_id,
                    from_phone_number=CLINIC_PHONE,
                    status=camp["status"],
                    data={
                        "id": campaign_id,
                        "tenant_id": tenant_id,
                        "from_phone_number": CLINIC_PHONE,
                        "status": camp["status"],
                        "name": camp["name"],
                        "steps": camp["steps"],
                        "throttle_per_min": 30,
                        "timezone": "America/New_York",
                        "respect_quiet_hours": True,
                        "lead_ids": [m["id"] for m in members],
                        "demo_seed": "medizone",
                    },
                    created_at=created,
                    updated_at=created,
                )
            )
            counts["campaigns"] += 1
            for lead in members:
                roll = rng.random()
                outcome = "completed" if roll < 0.76 else "paused_on_reply" if roll < 0.96 else "opted_out"
                enrollment_id = sid("sms-enrollment", f"{camp['key']}:{lead['id']}")
                steps_sent = len(camp["steps"]) if outcome == "completed" else 1
                session.add(SmsCampaignEnrollmentModel(id=enrollment_id, tenant_id=tenant_id, campaign_id=campaign_id, lead_id=lead["id"], state=outcome, current_step=steps_sent, data={"demo_seed": "medizone"}, created_at=created, updated_at=created))
                counts["enrollments"] += 1
                send_at = created + timedelta(minutes=rng.randint(5, 90))
                for step_index, step in enumerate(camp["steps"]):
                    send_at += timedelta(minutes=step["delay_minutes"])
                    body = step["body"].replace("{{name}}", lead["data"]["name"]).replace("{{doctor}}", lead["data"]["merge_fields"]["doctor"])
                    sent = step_index < steps_sent
                    state = "sent" if sent else ("suppressed" if outcome == "opted_out" else "canceled")
                    session.add(ScheduledSendModel(id=sid("sms-send", f"{enrollment_id}:{step_index}"), tenant_id=tenant_id, campaign_id=campaign_id, enrollment_id=enrollment_id, lead_id=lead["id"], to_phone_number=lead["phone"], step_index=step_index, send_after=send_at, status=state, attempts=1 if sent else 0, data={"body": body, "from_phone_number": CLINIC_PHONE, "demo_seed": "medizone"}, created_at=created, updated_at=send_at))
                    counts["sends"] += 1
                    if sent:
                        note(lead, sid("sms-message", f"{enrollment_id}:{step_index}"), send_at, "outbound", body, "delivered" if rng.random() < 0.96 else "undelivered", campaign_id)
                if outcome == "opted_out":
                    stop_at = send_at + timedelta(minutes=rng.randint(2, 40))
                    note(lead, sid("sms-message", f"stop:{lead['id']}"), stop_at, "inbound", "STOP", "received")
                    lead["opted_out"] = True
                    lead["data"]["status"] = "opted_out"
                    session.add(SmsSuppressionModel(id=sid("sms-suppression", lead["phone"]), tenant_id=tenant_id, phone_number=lead["phone"], reason="opted_out", data={"demo_seed": "medizone"}, created_at=stop_at, updated_at=stop_at))
                    counts["suppressions"] += 1
                elif outcome == "paused_on_reply":
                    lead["data"]["status"] = "replied"
                    waiting_candidates.append({"lead": lead, "reply_at": send_at + timedelta(minutes=rng.randint(3, 120)), "campaign": camp["key"]})
                elif rng.random() < 0.3:
                    note(lead, sid("sms-message", f"thanks:{camp['key']}:{lead['id']}"), send_at + timedelta(minutes=rng.randint(3, 120)), "inbound", rng.choice(THANKS_REPLIES), "received")
                    lead["data"]["status"] = "replied"

        # The newest replies that need a person are still waiting; older ones were answered by the team.
        waiting_candidates = [c for c in waiting_candidates if not c["lead"]["opted_out"]]
        waiting_ids = {c["lead"]["id"] for c in sorted(waiting_candidates, key=lambda c: c["reply_at"])[-WAITING_FOR_TEAM:]}
        for candidate in waiting_candidates:
            lead = candidate["lead"]
            text = rng.choice(HUMAN_REPLIES)
            if lead["id"] in waiting_ids:
                reply_at = now - timedelta(hours=rng.randint(2, 40))
                note(lead, sid("sms-message", f"reply:{candidate['campaign']}:{lead['id']}"), reply_at, "inbound", text, "received", waiting=True)
            else:
                reply_at = candidate["reply_at"]
                note(lead, sid("sms-message", f"reply:{candidate['campaign']}:{lead['id']}"), reply_at, "inbound", text, "received")
                note(lead, sid("sms-message", f"staff:{candidate['campaign']}:{lead['id']}"), reply_at + timedelta(minutes=rng.randint(20, 90)), "outbound", STAFF_FOLLOW_UP, "delivered", human=True)

        manual = adults[-1]
        if not any(lead["phone"] == manual["phone"] and lead["opted_out"] for lead in leads):
            session.add(SmsSuppressionModel(id=sid("sms-suppression", manual["phone"]), tenant_id=tenant_id, phone_number=manual["phone"], reason="manual", data={"demo_seed": "medizone"}, created_at=now - timedelta(days=11), updated_at=now - timedelta(days=11)))
            counts["suppressions"] += 1

        for lead in leads:
            session.add(SmsLeadModel(id=lead["id"], tenant_id=tenant_id, phone_number=lead["phone"], status=lead["data"]["status"], data=lead["data"], created_at=lead["created"], updated_at=lead["created"]))
            messages = sorted(thread.get(lead["id"], []), key=lambda m: m["at"])
            for m in messages:
                session.add(
                    SmsMessageModel(
                        id=m["id"],
                        tenant_id=tenant_id,
                        campaign_id=m["campaign_id"],
                        lead_id=lead["id"],
                        direction=m["direction"],
                        twilio_sid="SMDEMO" + uuid.uuid5(NAMESPACE, m["id"]).hex[:28],
                        status=m["status"],
                        from_phone_number=m["from"],
                        to_phone_number=m["to"],
                        data={"body": m["body"], "demo_seed": "medizone"},
                        created_at=m["at"],
                        updated_at=m["at"],
                    )
                )
                counts["messages"] += 1
            if not messages:
                continue
            waiting = any(m.get("waiting") for m in messages)
            handled_by_team = any(m.get("human") for m in messages)
            session.add(
                SmsConversationModel(
                    id=sid("sms-conversation", lead["id"]),
                    tenant_id=tenant_id,
                    lead_id=lead["id"],
                    lead_phone_number=lead["phone"],
                    tenant_phone_number=CLINIC_PHONE,
                    control_mode="human" if waiting or handled_by_team else "automated",
                    status="open" if waiting else "closed",
                    last_message_at=messages[-1]["at"],
                    unread_count=1 if waiting else 0,
                    data={"demo_seed": "medizone"},
                    created_at=messages[0]["at"],
                    updated_at=messages[-1]["at"],
                )
            )
            counts["conversations"] += 1
        return counts


# ---------------------------------------------------------------------------


async def main() -> None:
    parser = argparse.ArgumentParser(description="Seed the MediZone demo clinic (idempotent).")
    parser.add_argument("--owner-password", default=os.environ.get("MEDIZONE_OWNER_PASSWORD"), help="Password for the clinic owner (used only when creating the owner). Generated when omitted.")
    args = parser.parse_args()
    password = args.owner_password or (secrets.token_urlsafe(12) + "Aa1")
    rng = random.Random(20261208)
    now = datetime.now(UTC)

    ids = await seed_identity(password)
    print(f"tenant {CLINIC_NAME} id={ids['tenant_id']}")
    if ids["owner_created"]:
        print(f"owner created: {OWNER_EMAIL}" + ("" if args.owner_password else f" password={password}"))
    else:
        print(f"owner already exists: {OWNER_EMAIL} (password unchanged)")

    patients = build_patients(rng)
    print("patients/appointments:", seed_patients_and_appointments(rng, ids, patients, now))
    print("chat sessions:", seed_chats(rng, ids, now))
    print("sms:", seed_sms(rng, ids, patients, now))


if __name__ == "__main__":
    asyncio.run(main())

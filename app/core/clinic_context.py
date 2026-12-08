"""
Clinic details the healthcare voice agent can talk about.

Doctors and services live in the tenant's business config next to the
name, address and phone:

    {"business_name": "MediZone", "address": "...", "contact_phone": "...",
     "doctors": [{"name": "Dr. Maya Chen", "specialty": "Family medicine"}],
     "services": ["Annual physical", "Flu shot"],
     "insurance": "Most major plans; the front desk confirms coverage."}

Opening hours are described separately (see `app.core.opening_hours`).
"""

from typing import Any, Iterable, Mapping, Optional


def _text(value: Any) -> str:
    return str(value or "").strip()


def _doctor_line(doctor: Any) -> str:
    if isinstance(doctor, Mapping):
        name = _text(doctor.get("name"))
        specialty = _text(doctor.get("specialty"))
        return f"{name} ({specialty})" if name and specialty else name
    return _text(doctor)


def _service_name(service: Any) -> str:
    return _text(service.get("name")) if isinstance(service, Mapping) else _text(service)


def _lines(items: Iterable[str]) -> list[str]:
    return [f"- {item}" for item in items if item]


def clinic_name(tenant: Optional[Mapping[str, Any]], business: Optional[Mapping[str, Any]]) -> str:
    """The name callers know the clinic by: business name first, then the tenant name."""
    return _text((business or {}).get("business_name")) or _text((tenant or {}).get("name"))


def describe_clinic(business: Optional[Mapping[str, Any]]) -> str:
    """Prompt block with the clinic's doctors, services and contact details ("" when none are configured)."""
    business = business or {}
    doctors = _lines(_doctor_line(d) for d in business.get("doctors") or [])
    services = _lines(_service_name(s) for s in business.get("services") or [])
    details = _lines(
        f"{label}: {_text(business.get(key))}"
        for label, key in (
            ("Address", "address"),
            ("Phone", "contact_phone"),
            ("Website", "website"),
            ("Insurance", "insurance"),
        )
        if _text(business.get(key))
    )
    if not (doctors or services or details):
        return ""

    blocks = ["# CLINIC INFORMATION (only state what is listed here)"]
    if doctors:
        blocks.append("Doctors and clinicians:\n" + "\n".join(doctors))
    if services:
        blocks.append("Services offered:\n" + "\n".join(services))
    if details:
        blocks.append("Location, contact and insurance:\n" + "\n".join(details))
    blocks.append(
        "If the caller asks whether the clinic offers something, answer from the lists above. "
        "If it is not listed, say you don't see it and offer to book a general visit. "
        "Do not invent doctors, services, prices or insurance details."
    )
    return "\n".join(blocks) + "\n"

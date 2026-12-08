"""The healthcare prompt: clinic identity, intake, change flows, no read-back."""

from app.chatbot_agents.domain_templates import get_domain_template
from app.core.clinic_context import clinic_name, describe_clinic
from app.core.prompts import TEMPLATE_MAP, build_agent_instructions, create_healthcare_template, get_template

BUSINESS = {
    "business_name": "MediZone",
    "address": "250 W 57th St, New York, NY",
    "contact_phone": "+1 (212) 555-0142",
    "doctors": [
        {"name": "Dr. Maya Chen", "specialty": "Family medicine"},
        {"name": "Dr. Omar Haddad", "specialty": "Pediatrics"},
    ],
    "services": ["Annual physical", {"name": "Flu shot"}],
    "insurance": "Most major plans; the front desk confirms coverage.",
}


def _prompt(**kwargs):
    return build_agent_instructions(
        service_type="Healthcare",
        agent_name="Sofia",
        greeting_message="Thanks for calling MediZone.",
        business_name="MediZone",
        clinic_context=describe_clinic(BUSINESS),
        **kwargs,
    )


def test_prompt_names_the_clinic_and_lists_doctors_and_services():
    prompt = _prompt()

    assert "You are Sofia, the receptionist for MediZone" in prompt
    assert "Healthcare Scheduling" not in prompt
    assert "Dr. Maya Chen (Family medicine)" in prompt
    assert "- Flu shot" in prompt and "- Annual physical" in prompt
    assert "250 W 57th St" in prompt
    assert "Insurance: Most major plans" in prompt


def test_prompt_covers_intake_and_changing_appointments():
    prompt = _prompt()

    for needle in ("NEW OR RETURNING", "DOCTOR PREFERENCE", "Patient: new or", "Doctor preference:"):
        assert needle in prompt
    for tool in ("find_my_appointments", "reschedule_appointment", "cancel_appointment"):
        assert f"`{tool}" in prompt
    assert "`book_appointment`, `find_my_appointments`" in prompt


def test_prompt_has_no_read_back_and_no_hipaa_wording():
    prompt = _prompt()

    for gone in ("digit-by-digit", "Letter-by-letter", "# CONFIRM", "Just to confirm", "Confirm-summary", "HIPAA", "ending 2671"):
        assert gone not in prompt
    assert "# NO READ-BACK" in prompt
    assert "# PRIVACY\n" in prompt
    assert "911" in prompt and "988" in prompt


def test_email_is_optional():
    prompt = _prompt()

    assert "EMAIL (optional)" in prompt
    assert "no email given" in prompt


def test_callers_without_a_clinic_name_still_work():
    assert "receptionist for the clinic" in create_healthcare_template("Sofia")
    assert "receptionist for the clinic" in get_template("Healthcare", "Sofia")
    assert "receptionist for the clinic" in TEMPLATE_MAP["Healthcare"]("Sofia")
    assert "Sofia" in get_template("Plumbing", "Sofia")


def test_clinic_context_is_empty_without_details_and_name_falls_back_to_tenant():
    assert describe_clinic({}) == ""
    assert describe_clinic(None) == ""
    assert clinic_name({"name": "Tenant Co"}, {}) == "Tenant Co"
    assert clinic_name({"name": "Tenant Co"}, {"business_name": "MediZone"}) == "MediZone"


def test_chatbot_healthcare_prompt_forbids_medical_advice():
    prompt = get_domain_template("healthcare")["baseline_prompt"]

    assert "Provide clear informational guidance" not in prompt
    assert "Never give medical advice" in prompt
    assert "911" in prompt and "988" in prompt

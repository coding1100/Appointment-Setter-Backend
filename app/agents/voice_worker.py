"""
LiveKit Voice Agent Worker
===========================
Runs Gemini Live (`gemini-3.8-live`) end-to-end: the model handles VAD,
turn-taking, STT, LLM reasoning and TTS in a single realtime session. This
worker connects to LiveKit and handles voice agent sessions for inbound
telephony.

NOTE: `gemini-3.8-live` is Google's default model for low-latency voice
agents and needs livekit-plugins-google >= 1.8 (older plugins are rejected
with a 1007 on connect). Its proactive audio is always on and must not be
set explicitly, and `generate_reply()` works for the opening greeting. The
model can be switched back to 2.5 with the GEMINI_LIVE_MODEL env var.
https://ai.google.dev/gemini-api/docs/models/gemini-3.8-live
https://docs.livekit.io/agents/models/realtime/plugins/gemini/
"""

import asyncio
import json
import logging
import os
from datetime import datetime, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from livekit import agents
from livekit.agents import Agent, AgentSession, function_tool
from livekit.plugins.google.realtime import RealtimeModel
from google.genai.types import (
    AutomaticActivityDetection,
    EndSensitivity,
    Modality,
    RealtimeInputConfig,
    StartSensitivity,
)

from app.core.async_redis import async_redis_client
from app.core.config import (
    LIVEKIT_AGENT_NAME,
    LIVEKIT_API_KEY,
    LIVEKIT_API_SECRET,
    LIVEKIT_URL,
)
from app.core.business_time import describe_current_time, local_wall_clock_to_utc, resolve_business_timezone
from app.core.clinic_context import clinic_name, describe_clinic
from app.core.opening_hours import describe_opening_hours, opening_hours_error
from app.core.prompts import build_agent_instructions

# Prebuilt Gemini Live voices.
# https://ai.google.dev/gemini-api/docs/live#voices
_GEMINI_LIVE_VOICES = frozenset({
    "Achernar", "Achird", "Algenib", "Algieba", "Alnilam", "Aoede", "Autonoe",
    "Callirrhoe", "Charon", "Despina", "Enceladus", "Erinome", "Fenrir",
    "Gacrux", "Iapetus", "Kore", "Laomedeia", "Leda", "Orus", "Pulcherrima",
    "Puck", "Rasalgethi", "Sadachbia", "Sadaltager", "Schedar", "Sulafat",
    "Umbriel", "Vindemiatrix", "Zephyr", "Zubenelgenubi",
})
GEMINI_LIVE_DEFAULT_VOICE = "Puck"
# Gemini API Live model (uses GOOGLE_API_KEY). Overridable so a rollout can be
# rolled back from .env without a deploy, e.g.
# GEMINI_LIVE_MODEL=gemini-2.5-flash-native-audio-preview-12-2025
GEMINI_LIVE_MODEL = os.environ.get("GEMINI_LIVE_MODEL", "gemini-3.8-live")
# The 2.5 native-audio models only greet first with proactive audio enabled;
# 3.x models have it always on and reject the setting.
_GEMINI_LIVE_PROACTIVITY = {"proactivity": True} if GEMINI_LIVE_MODEL.startswith("gemini-2.5") else {}

# Server-side automatic activity detection — replaces client-side VAD +
# AgentSession endpointing. The defaults Live ships with are tuned for
# desktop microphones (long silence windows, conservative); for telephony
# we want tighter turn closure for snappier responses.
# https://ai.google.dev/gemini-api/docs/live#voice-activity-detection
_GEMINI_LIVE_REALTIME_INPUT_CONFIG = RealtimeInputConfig(
    automatic_activity_detection=AutomaticActivityDetection(
        start_of_speech_sensitivity=StartSensitivity.START_SENSITIVITY_HIGH,
        end_of_speech_sensitivity=EndSensitivity.END_SENSITIVITY_HIGH,
        silence_duration_ms=100,
        prefix_padding_ms=200,
    ),
)

# Hard upper bound on any single call. Even if the LLM ignores the prompt's
# "call end_call after the closing line" instruction, this watchdog guarantees
# the session is torn down so Twilio billing stops and worker capacity is
# released. Tune per traffic; 5 minutes covers a full appointment booking with
# headroom for slow speech / corrections.
MAX_CALL_DURATION_SECONDS = int(os.environ.get("VOICE_AGENT_MAX_CALL_DURATION", "300"))

# How long shutdown waits for background side effects (team emails). Must stay
# under the worker's 10s shutdown_process_timeout.
BACKGROUND_DRAIN_TIMEOUT_S = 8.0

# Length of every appointment the voice agent books.
APPOINTMENT_DURATION_MINUTES = 60

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("VoiceAgentWorker")


# =========================================================
# AGENT
# =========================================================
def _parse_iso_datetime(value: str) -> datetime:
    """Parse an ISO 8601 datetime string (incl. 'Z') into a tz-aware UTC datetime.

    Raises ValueError with a clear message so the calling tool can return that
    message to the LLM, which then knows to ask the user for a clearer time.
    """
    s = (value or "").strip()
    if not s:
        raise ValueError("empty datetime string")
    iso = s[:-1] + "+00:00" if s.endswith("Z") else s
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError as exc:
        raise ValueError(f"invalid ISO 8601 datetime: {value!r}") from exc
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


class VoiceAgent(Agent):
    """Voice agent with the tools the prompt actually calls.

    Tools exposed to the LLM (kept minimal — every extra @function_tool
    inflates the per-turn schema the model evaluates):
      * ``book_appointment`` — appointment-booking agents; persists + emails.
      * ``find_my_appointments`` / ``reschedule_appointment`` /
        ``cancel_appointment``: change an existing appointment of the
        caller, always within this agent's tenant.
      * ``capture_lead``     — lead-capture agents (e.g. Lisa); emails team.
      * ``end_call``         — terminate the session after the closing line.

    Internal helpers (not @function_tool):
      * ``send_appointment_confirmation_email`` — direct email primitive,
        used by tests; not visible to the LLM.
    """

    def __init__(
        self,
        instructions: str,
        tenant_id: Optional[str],
        call_id: Optional[str] = None,
        agent_name: str = "",
        service_type: str = "",
        job_ctx: Optional[agents.JobContext] = None,
        business_tz: ZoneInfo = ZoneInfo("UTC"),
        working_hours: Optional[dict] = None,
        caller_phone: str = "",
    ):
        super().__init__(instructions=instructions)
        self.tenant_id = tenant_id
        # Caller ID from the SIP participant ("" for browser tests).
        self.caller_phone = (caller_phone or "").strip()
        # Appointment times arrive as business-local wall-clock time.
        self.business_tz = business_tz
        # Empty on agents created before opening hours were required: no hours check.
        self.working_hours = working_hours or {}
        self.call_id = call_id
        # Agent context — auto-injected into capture_lead notifications so
        # the LLM never has to know or pass its own identity. The team's
        # inbox shows which agent took the call and which vertical it was.
        self.agent_name = (agent_name or "").strip()
        self.service_type = (service_type or "").strip()
        # JobContext is the official handle for ending a SIP call —
        # `job_ctx.api.room.delete_room(...)` disconnects the SIP participant
        # (Twilio's leg) and drops the caller's phone. session.aclose() does
        # NOT reliably terminate SIP, which is the production symptom we saw
        # ("speech not done in time after interruption", "entrypoint did not
        # exit in time"). Ref: https://docs.livekit.io/recipes/sip_lifecycle/
        self._job_ctx = job_ctx
        self._booking_completed = False  # idempotency guard for book_appointment
        self._lead_captured = False      # idempotency guard for capture_lead
        # Appointments the caller may change: only what find_my_appointments
        # returned in this call (already limited to this tenant).
        self._found_appointments: list[dict] = []
        # Side effects the caller should not wait on (team emails). Kept until
        # the job shuts down so a hang-up never cancels them mid-send.
        self._background_tasks: set[asyncio.Task] = set()

    def _run_in_background(self, coro, name: str) -> None:
        task = asyncio.create_task(coro, name=name)
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    async def drain_background_tasks(self) -> None:
        """Shutdown hook: let pending side effects finish before the job exits.

        Bounded below the worker's 10s `shutdown_process_timeout` so shutdown
        stays clean. https://docs.livekit.io/agents/server/job/
        """
        if not self._background_tasks:
            return
        _, pending = await asyncio.wait(set(self._background_tasks), timeout=BACKGROUND_DRAIN_TIMEOUT_S)
        for task in pending:
            logger.error("[SHUTDOWN] background task %s did not finish; cancelling", task.get_name())
            task.cancel()

    # ------------------------------------------------------------------
    # Tool: book the appointment + send emails
    # ------------------------------------------------------------------
    @function_tool
    async def book_appointment(
        self,
        customer_name: str,
        customer_phone: str,
        customer_email: str,
        service_type: str,
        service_address: str,
        appointment_datetime: str,
        service_details: str = "",
    ) -> str:
        """Persist the appointment and send confirmation emails.

        `customer_email` may be "" when the caller has none; no email is sent
        then, and the reply tells the LLM not to mention one.

        Call this EXACTLY ONCE, as soon as the last required answer is in.
        `appointment_datetime` is the business's LOCAL date and time as
        YYYY-MM-DDTHH:MM (e.g. "2025-12-25T14:30"), exactly as agreed with the
        caller, with no time zone; the server converts it to UTC.
        Returns a short status string for the LLM to react to: on success it
        instructs the LLM to deliver the closing line and call end_call; on
        failure it instructs the LLM to apologise and offer to retry.
        """
        if self._booking_completed:
            return (
                "Already booked. Deliver the closing line and call end_call."
            )
        if not self.tenant_id:
            logger.error("[BOOK] tenant_id missing on VoiceAgent; cannot book")
            return (
                "Booking failed: missing tenant context. Apologise to the "
                "caller and call end_call."
            )
        logger.info("[BOOK] requested appointment_datetime=%r tz=%s", appointment_datetime, self.business_tz.key)
        try:
            appointment_dt = local_wall_clock_to_utc(appointment_datetime, self.business_tz)
        except ValueError as exc:
            logger.warning("[BOOK] Bad datetime from LLM: %s", exc)
            return (
                f"Booking failed: {exc}. Ask the caller to restate the date "
                "and time clearly."
            )

        if self.working_hours:
            outside_hours = opening_hours_error(
                appointment_dt.astimezone(self.business_tz), APPOINTMENT_DURATION_MINUTES, self.working_hours
            )
            if outside_hours:
                logger.info("[BOOK] Rejected %s: %s", appointment_datetime, outside_hours)
                return (
                    f"Booking failed: {outside_hours}. Tell the caller and offer a time "
                    "within opening hours."
                )

        from app.api.v1.services.appointment import AppointmentSlotUnavailable, appointment_service

        clean_email = (customer_email or "").strip() or None
        clean_name = customer_name.strip()
        clean_service = service_type.strip()
        clean_address = service_address.strip()
        clean_details = (service_details or "").strip() or None

        try:
            appointment = await appointment_service.create_appointment(
                tenant_id=self.tenant_id,
                customer_name=clean_name,
                customer_phone=customer_phone.strip(),
                customer_email=clean_email,
                service_type=clean_service,
                service_address=clean_address,
                appointment_datetime=appointment_dt,
                service_details=clean_details,
                call_id=self.call_id,
                duration_minutes=APPOINTMENT_DURATION_MINUTES,
                # Own the email path so we can tell the LLM whether it
                # actually went out, instead of pretending success.
                send_email=False,
            )
        except AppointmentSlotUnavailable as exc:
            logger.info("[BOOK] Rejected %s: %s", appointment_datetime, exc)
            return (
                f"Booking failed: {exc}. Tell the caller why in plain words and "
                "offer a different time."
            )
        except Exception:
            logger.exception("[BOOK] create_appointment crashed")
            return (
                "Booking failed due to a system error. Apologise to the "
                "caller and call end_call."
            )

        if not appointment:
            # create_appointment returns None when saving fails; it has
            # already logged the cause.
            return (
                "Booking failed due to a system error. Apologise to the "
                "caller and call end_call."
            )

        # Emails show the time the caller agreed to, in the business's zone.
        local_appointment_dt = appointment_dt.astimezone(self.business_tz)

        # Team-notification email — uses the SAME generic `send_lead_notification`
        # primitive that capture_lead uses, so the team inbox gets one
        # consistent format for every captured "thing" across every agent
        # vertical (appointment bookings AND lead captures). The caller never
        # hears about it, so it runs in the background instead of adding an
        # SMTP round trip (1-3s) of silence before the agent replies.
        self._run_in_background(
            self._notify_team_of_booking(
                customer_name=clean_name,
                customer_phone=customer_phone.strip(),
                customer_email=clean_email or "",
                appointment_datetime=local_appointment_dt,
                service_type=clean_service,
                service_address=clean_address,
                service_details=clean_details or "",
                appointment_id=appointment.get("id") or "",
            ),
            name=f"team-email:{appointment.get('id')}",
        )

        # Send the customer confirmation ourselves so we can read the
        # boolean status. `send_appointment_confirmation` catches its own
        # SMTP errors and returns False, logging the cause; we use that
        # signal to tell the LLM the truth instead of empty-promising an
        # email that never went out (common SMTP causes: MAIL_FROM domain
        # does not match the authenticated SMTP user — handled by the
        # Gmail-From defense in EmailService — or auth failure, or the
        # SMTP server unreachable). The booking still succeeds in the DB
        # regardless.
        customer_email_sent = False
        if clean_email:
            try:
                customer_email_sent = bool(
                    await appointment_service.email_service.send_appointment_confirmation(
                        clean_email,
                        clean_name,
                        local_appointment_dt,
                        clean_service,
                        clean_address,
                        appointment_id=appointment.get("id"),
                        service_details=clean_details,
                    )
                )
            except Exception:
                logger.exception("[BOOK] customer confirmation email send raised")

        self._booking_completed = True
        logger.info(
            "[BOOK] Created appointment id=%s tenant=%s call=%s customer_email_sent=%s",
            appointment.get("id"), self.tenant_id, self.call_id, customer_email_sent,
        )
        if customer_email_sent:
            return (
                "Appointment booked AND confirmation email sent. Speak a "
                "short closing line out loud that confirms the email is on "
                "its way, then call end_call."
            )
        if not clean_email:
            return (
                "Appointment booked. The caller gave no email, so none was "
                "sent. Speak a short closing line out loud that says they "
                "are all set, do NOT mention an email, then call end_call."
            )
        return (
            "Appointment booked, BUT the confirmation email did NOT go "
            "out (SMTP failure - check backend logs). Speak a short closing "
            "line out loud that apologises briefly and says a teammate will "
            "follow up by phone, then call end_call. Do NOT promise an email."
        )

    # ------------------------------------------------------------------
    # Tools: find, move or cancel the caller's existing appointment
    # ------------------------------------------------------------------
    def _spoken_when(self, iso_value: str) -> str:
        from app.core.response_mappers import parse_iso_timestamp

        when = parse_iso_timestamp(iso_value)
        if not when:
            return "an unknown time"
        local = when.astimezone(self.business_tz)
        return f"{local:%A, %B} {local.day} at {local.hour % 12 or 12}:{local:%M %p}"

    def _found_appointment(self, appointment_number: int) -> Optional[dict]:
        """The appointment find_my_appointments listed under this number, if any."""
        if 1 <= appointment_number <= len(self._found_appointments):
            appointment = self._found_appointments[appointment_number - 1]
            if appointment.get("tenant_id") == self.tenant_id:
                return appointment
        return None

    @function_tool
    async def find_my_appointments(self, phone_number: str = "") -> str:
        """Look up the caller's upcoming appointments at this clinic.

        Call with no arguments first: it uses the number the caller is
        phoning from. If nothing is found, ask the caller for the number the
        appointment was booked under and pass it as `phone_number`.
        Returns the appointments, numbered from 1; use those numbers with
        reschedule_appointment and cancel_appointment.
        """
        if not self.tenant_id:
            logger.error("[FIND] tenant_id missing on VoiceAgent; cannot look up appointments")
            return "Lookup failed: missing tenant context. Apologise to the caller and call end_call."
        number = (phone_number or "").strip() or self.caller_phone
        if not number:
            return "No phone number to search with. Ask the caller for the number the appointment was booked under."

        from app.api.v1.services.appointment import appointment_service

        try:
            found = await appointment_service.find_upcoming_by_phone(self.tenant_id, number)
        except Exception:
            logger.exception("[FIND] appointment lookup crashed")
            return "Lookup failed due to a system error. Apologise to the caller and offer to take their details instead."

        self._found_appointments = found
        logger.info("[FIND] tenant=%s call=%s matches=%d", self.tenant_id, self.call_id, len(found))
        if not found:
            return "No upcoming appointment found for that number. Tell the caller and offer to book a new one."
        lines = []
        for index, appointment in enumerate(found, start=1):
            line = f"{index}. {self._spoken_when(appointment.get('appointment_datetime'))}, {appointment.get('service_type') or 'visit'}"
            if appointment.get("service_details"):
                line += f" ({appointment['service_details']})"
            lines.append(line)
        return "Upcoming appointments:\n" + "\n".join(lines)

    @function_tool
    async def reschedule_appointment(self, appointment_number: int, new_datetime: str) -> str:
        """Move one of the caller's appointments found by find_my_appointments.

        `appointment_number` is its number in that list. `new_datetime` is the
        business's LOCAL date and time as YYYY-MM-DDTHH:MM, with no time zone.
        """
        appointment = self._found_appointment(appointment_number)
        if not appointment:
            return "No such appointment. Call find_my_appointments first and use a number from its list."
        try:
            new_dt = local_wall_clock_to_utc(new_datetime, self.business_tz)
        except ValueError as exc:
            return f"Reschedule failed: {exc}. Ask the caller to restate the date and time clearly."

        duration = appointment.get("duration_minutes") or APPOINTMENT_DURATION_MINUTES
        if self.working_hours:
            outside_hours = opening_hours_error(new_dt.astimezone(self.business_tz), duration, self.working_hours)
            if outside_hours:
                return f"Reschedule failed: {outside_hours}. Tell the caller and offer a time within opening hours."

        from app.api.v1.services.appointment import AppointmentSlotUnavailable, appointment_service

        try:
            updated = await appointment_service.reschedule_appointment(
                appointment["id"], new_dt, reason="Rescheduled by the patient on a phone call"
            )
        except AppointmentSlotUnavailable as exc:
            return f"Reschedule failed: {exc}. Tell the caller why in plain words and offer a different time."
        except Exception:
            logger.exception("[RESCHEDULE] crashed")
            return "Reschedule failed due to a system error. Apologise to the caller and call end_call."
        if not updated:
            return "Reschedule failed due to a system error. Apologise to the caller and call end_call."

        self._found_appointments[appointment_number - 1] = updated
        logger.info("[RESCHEDULE] appointment=%s tenant=%s call=%s", appointment["id"], self.tenant_id, self.call_id)
        return (
            f"Appointment moved to {self._spoken_when(updated.get('appointment_datetime'))}. "
            "Speak a short closing line out loud, then call end_call."
        )

    @function_tool
    async def cancel_appointment(self, appointment_number: int) -> str:
        """Cancel one of the caller's appointments found by find_my_appointments.

        `appointment_number` is its number in that list.
        """
        appointment = self._found_appointment(appointment_number)
        if not appointment:
            return "No such appointment. Call find_my_appointments first and use a number from its list."

        from app.api.v1.services.appointment import appointment_service

        try:
            cancelled = await appointment_service.cancel_appointment(
                appointment["id"], reason="Cancelled by the patient on a phone call"
            )
        except Exception:
            logger.exception("[CANCEL] crashed")
            return "Cancellation failed due to a system error. Apologise to the caller and call end_call."
        if not cancelled:
            return "Cancellation failed due to a system error. Apologise to the caller and call end_call."

        self._found_appointments.pop(appointment_number - 1)
        logger.info("[CANCEL] appointment=%s tenant=%s call=%s", appointment["id"], self.tenant_id, self.call_id)
        return (
            f"Appointment on {self._spoken_when(cancelled.get('appointment_datetime'))} cancelled. "
            "Offer to book a new time; if the caller declines, speak a short closing line out loud, then call end_call."
        )

    # ------------------------------------------------------------------
    # Tool: generic lead capture — usable by any agent vertical
    # ------------------------------------------------------------------
    @function_tool
    async def capture_lead(
        self,
        customer_name: str,
        customer_phone: str,
        customer_email: str,
        summary: str,
        details: str = "",
    ) -> str:
        """Capture caller info and email the tenant's team for follow-up.

        Generic primitive — works for ANY agent vertical (scholarly help,
        real estate, healthcare scheduling, etc.). The recipient is the
        tenant's configured `owner_email`. The agent's identity and
        vertical are auto-injected from the agent's configuration, so the
        LLM never needs to pass them.

        Call EXACTLY ONCE per call, AFTER all the fields your prompt's
        workflow tells you to gather have been collected and confirmed by
        the caller, and BEFORE end_call.

        Arguments:
            customer_name:  The caller's full name.
            customer_phone: The caller's phone number (any common format).
                            Pass the confirmed digits — the email will
                            tel:-link them automatically.
            customer_email: The caller's email. Pass "" if none was given.
            summary:        ONE line, the headline of the lead. Becomes the
                            email subject. Examples:
                              "Exam help — proctored, due 12/25 14:30 EST"
                              "Buyer interested in 2BR condo, Westwood"
                              "Annual check-up booking, prefers mornings"
            details:        Multi-line free-form body — the structured
                            fields you captured, one per line as
                            "Field: Value". Newlines are preserved in the
                            email. Pass "" if there's nothing beyond the
                            summary. Examples:
                              Service: Exam help
                              Proctored: Yes
                              Due: 2025-12-25 14:30 EST
                              Subject: Statistics

        Returns a status string the LLM uses to choose its spoken closing line:
          * success -> closing should confirm the team will follow up.
          * failure -> closing should say a teammate will call back; do
                       NOT promise a specific follow-up channel.
        """
        if self._lead_captured:
            return "Lead already captured. Speak a brief closing line out loud, then call end_call."
        if not self.tenant_id:
            logger.error("[LEAD] tenant_id missing on VoiceAgent; cannot capture lead")
            return (
                "Captured the details locally but couldn't notify the team "
                "(missing tenant context). Apologise briefly and call end_call."
            )

        from app.services.email.service import EmailService
        from app.services.store import store

        # Resolve where the team notification goes — the tenant's owner
        # email. Same field that drives appointment owner-notifications.
        try:
            tenant = await store.get_tenant(self.tenant_id)
        except Exception:
            logger.exception("[LEAD] failed to load tenant for lead notification")
            tenant = None
        team_email = ((tenant or {}).get("owner_email") or "").strip()
        tenant_name = ((tenant or {}).get("name") or "").strip()

        clean_name = customer_name.strip() or "Unknown caller"
        clean_phone = customer_phone.strip()
        clean_email = (customer_email or "").strip()
        clean_summary = summary.strip() or "(no summary provided)"
        clean_details = (details or "").strip()

        lead_data = {
            "tenant_id": self.tenant_id,
            "tenant_name": tenant_name,
            "call_id": self.call_id,
            "captured_at": datetime.now(timezone.utc).isoformat(),
            "agent_name": self.agent_name,
            "service_type": self.service_type,
            "customer_name": clean_name,
            "customer_phone": clean_phone,
            "customer_email": clean_email,
            "summary": clean_summary,
            "details": clean_details,
        }

        if not team_email:
            # No team inbox configured — log the full payload so the lead
            # is at least recoverable from worker logs.
            logger.error(
                "[LEAD] tenant=%s has no owner_email; cannot notify team. lead=%s",
                self.tenant_id, lead_data,
            )
            self._lead_captured = True
            return (
                "Captured the lead but the team inbox isn't configured. "
                "Apologise briefly and call end_call."
            )

        email_sent = False
        try:
            email_sent = await EmailService().send_lead_notification(team_email, lead_data)
        except Exception:
            logger.exception("[LEAD] team notification email crashed")

        self._lead_captured = True
        logger.info(
            "[LEAD] captured tenant=%s call=%s team=%s email_sent=%s agent=%s service=%s phone=%s",
            self.tenant_id, self.call_id, team_email, email_sent,
            self.agent_name or "<unknown>", self.service_type or "<unknown>", clean_phone,
        )

        if email_sent:
            return (
                "Lead captured and the team has been notified by email. "
                "Speak a short closing line out loud that confirms a teammate "
                "will follow up shortly, then call end_call."
            )
        return (
            "Lead captured but the team-notification email did NOT go out "
            "(check backend logs). Speak a short closing line out loud saying "
            "a teammate will call the caller back, then call end_call. Do "
            "NOT promise a specific channel like text or email."
        )

    # ------------------------------------------------------------------
    # Email primitive — used internally + directly by tests/admin code
    # ------------------------------------------------------------------
    async def send_appointment_confirmation_email(
        self,
        customer_email: str,
        customer_name: str,
        appointment_time: str,
        service_type: str,
        service_address: str,
    ) -> str:
        """Send the customer confirmation + the tenant-owner notification.

        Standalone primitive (no DB insert) — useful for retry/admin flows
        and exercised by `tests/test_voice_worker_email.py`. Returns the
        canonical success string for callers that need to detect success.
        """
        from app.services.email.service import EmailService
        from app.services.store import store

        appointment_dt = _parse_iso_datetime(appointment_time)

        owner_email = ""
        if self.tenant_id:
            tenant = await store.get_tenant(self.tenant_id)
            owner_email = (tenant or {}).get("owner_email") or ""

        email_service = EmailService()
        await email_service.send_appointment_confirmation(
            customer_email,
            customer_name,
            appointment_dt,
            service_type,
            service_address,
        )
        if owner_email:
            await email_service.send_appointment_owner_notification(
                owner_email,
                customer_name,
                customer_email,
                appointment_dt,
                service_type,
                service_address,
            )
        return "Appointment confirmation email sent successfully."

    async def _notify_team_of_booking(self, **booking) -> None:
        """Background wrapper: never lets a flaky team email sink the booking."""
        try:
            sent = await self._send_team_lead_notification_for_appointment(**booking)
            logger.info("[BOOK] team notification for %s sent=%s", booking.get("appointment_id"), sent)
        except Exception as exc:
            logger.warning("[BOOK] Team notification failed (non-fatal): %s", exc)

    async def _send_team_lead_notification_for_appointment(
        self,
        customer_name: str,
        customer_phone: str,
        customer_email: str,
        appointment_datetime: datetime,
        service_type: str,
        service_address: str,
        service_details: str = "",
        appointment_id: str = "",
    ) -> bool:
        """Send the tenant's team a lead-shaped notification for a new booking.

        Uses the same generic `send_lead_notification` primitive that
        capture_lead uses, so the team inbox is consistent across every
        agent vertical. Returns True on successful SMTP delivery, False
        otherwise; the caller logs the bool for visibility.
        """
        from app.services.email.service import EmailService
        from app.services.store import store

        if not self.tenant_id:
            return False
        tenant = await store.get_tenant(self.tenant_id)
        if not tenant:
            return False
        team_email = (tenant.get("owner_email") or "").strip()
        if not team_email:
            return False

        # Render the appointment as a lead payload — same shape Lisa uses,
        # so the team email format is identical across agents.
        when_pretty = appointment_datetime.strftime("%B %d, %Y at %I:%M %p %Z").strip()
        summary = f"Appointment booked - {service_type or 'service'}"
        if when_pretty:
            summary += f", {when_pretty}"

        details_lines = []
        if service_type:
            details_lines.append(f"Service: {service_type}")
        if service_address:
            details_lines.append(f"Address: {service_address}")
        if when_pretty:
            details_lines.append(f"When: {when_pretty}")
        if service_details:
            details_lines.append(f"Notes: {service_details}")
        if appointment_id:
            details_lines.append(f"Appointment ID: {appointment_id}")

        lead_data = {
            "tenant_id": self.tenant_id,
            "tenant_name": (tenant.get("name") or "").strip(),
            "call_id": self.call_id,
            "captured_at": datetime.now(timezone.utc).isoformat(),
            "agent_name": self.agent_name,
            "service_type": self.service_type,
            "customer_name": customer_name,
            "customer_phone": customer_phone,
            "customer_email": customer_email,
            "summary": summary,
            "details": "\n".join(details_lines),
        }
        return await EmailService().send_lead_notification(team_email, lead_data)

    # ------------------------------------------------------------------
    # Tools: end the call cleanly — official LiveKit SIP recipe
    # ------------------------------------------------------------------
    # Why delete_room and not session.aclose():
    #   "Deleting the room disconnects all remote users, including SIP
    #    callers." — https://docs.livekit.io/agents/prebuilt/tools/end-call-tool/
    # session.aclose() is the agent's view of teardown and does not
    # reliably propagate SIP BYE to Twilio. The earlier production error
    # ("speech not done in time after interruption, cancelling the speech
    # arbitrarily") was the symptom of aclose() racing in-flight speech.
    async def _finish_call(self) -> str:
        logger.info(
            "[CALL] finishing call (tenant=%s call=%s)",
            self.tenant_id, self.call_id,
        )

        # Gemini Live closes the call the natural way: the model speaks the
        # goodbye line as part of the same turn that invokes end_call (per
        # the prompt's END CALL section). All this method does is wait for
        # that in-flight audio to finish playing — then delete the room.
        #
        # We do NOT call generate_reply here, and we do NOT interrupt the
        # current speech: doing either fights the Live model and produces
        # the silent-hangup symptom (model emits goodbye -> we cancel it ->
        # delete_room before audio drains -> caller hears nothing).
        try:
            current = self.session.current_speech
            if current is not None:
                try:
                    await asyncio.wait_for(
                        current.wait_for_playout(), timeout=15.0,
                    )
                    logger.info("[CALL] closing-line audio drained")
                except asyncio.TimeoutError:
                    logger.warning(
                        "[CALL] timed out (15s) waiting for closing-line playout; hanging up anyway",
                    )
            else:
                logger.warning("[CALL] no current Gemini speech to drain before hangup")
        except Exception as exc:
            logger.warning("[CALL] error draining closing-line audio: %s", exc)

        # Step 2b: suppress a repeated closing line.
        #
        # Proactive audio (always on for gemini-3.8-live) can make the model
        # spontaneously start a SECOND turn — another goodbye / "is there
        # anything else?" — in the gap
        # between the intended goodbye draining above and the room being
        # deleted below. The caller hears the closing line twice.
        #
        # Once the intended goodbye has drained, interrupt the session to
        # cancel any proactive follow-up turn before we hang up. This runs
        # AFTER the drain, so it never clips the real goodbye — it only
        # kills the unwanted repeat.
        try:
            fut = self.session.interrupt()
            # interrupt() returns a Future that resolves once the in-flight
            # speech is actually cancelled; await it (briefly) so the proactive
            # turn is stopped before we delete the room rather than racing it.
            try:
                await asyncio.wait_for(asyncio.ensure_future(fut), timeout=2.0)
            except asyncio.TimeoutError:
                pass
            logger.info("[CALL] interrupted any proactive follow-up turn before hangup")
        except Exception as exc:
            logger.warning("[CALL] error interrupting proactive follow-up: %s", exc)

        # Step 3: hard hangup via room deletion — the only reliable way to
        # terminate the SIP participant. Falls back to aclose() only if the
        # job context isn't available.
        if self._job_ctx is not None:
            try:
                from livekit import api as lk_api

                await self._job_ctx.api.room.delete_room(
                    lk_api.DeleteRoomRequest(room=self._job_ctx.room.name)
                )
                logger.info(
                    "[CALL] room deleted; SIP participant disconnected (tenant=%s call=%s)",
                    self.tenant_id, self.call_id,
                )
                return "Call ended."
            except Exception as exc:
                logger.warning(
                    "[CALL] delete_room failed (%s); falling back to session.aclose()",
                    exc,
                )

        try:
            await self.session.aclose()
        except Exception as exc:
            logger.warning("[CALL] aclose() raised during finish: %s", exc)
        return "Call ended."

    @function_tool
    async def end_call(self) -> str:
        """End the call after Gemini has spoken its goodbye out loud.

        Call exactly ONCE per call: after book_appointment succeeds, when
        the caller asks to hang up, or after retry discipline is exhausted.
        The same Gemini turn must include the spoken goodbye before this tool
        call; this tool only waits for the current speech to finish playing
        and then hangs up.
        """
        return await self._finish_call()


# =========================================================
# ENTRYPOINT
# =========================================================
async def _load_business_timezone(tenant_id: Optional[str], agent_timezone: str) -> ZoneInfo:
    """Business time zone: the agent's setting, then tenant record, then business info, then DEFAULT_BUSINESS_TIMEZONE."""
    from app.services.store import store

    if agent_timezone:
        return resolve_business_timezone([agent_timezone])
    if not tenant_id:
        return resolve_business_timezone([])
    tenant, business = await asyncio.gather(store.get_tenant(tenant_id), store.get_business_config(tenant_id))
    return resolve_business_timezone([(tenant or {}).get("timezone"), (business or {}).get("timezone")])


async def _load_clinic_profile(tenant_id: Optional[str]) -> tuple[str, str]:
    """(clinic name, prompt block with its doctors, services and contact details) for a healthcare tenant."""
    if not tenant_id:
        return "", ""
    from app.services.store import store

    tenant, business = await asyncio.gather(store.get_tenant(tenant_id), store.get_business_config(tenant_id))
    return clinic_name(tenant, business), describe_clinic(business)


async def entrypoint(ctx: agents.JobContext):
    logger.info("=" * 80)
    logger.info("[WORKER ENTRYPOINT] Voice agent starting")
    logger.info(f"[WORKER ENTRYPOINT] Room: {ctx.room.name}")
    logger.info("=" * 80)

    # 1️⃣ Connect, then wait for the caller. `wait_for_participant` returns as
    # soon as the caller is in the room (immediately if they already are), so
    # there is no fixed delay and no race with a slow SIP join.
    # https://docs.livekit.io/agents/server/job/
    await ctx.connect()
    caller = await ctx.wait_for_participant()

    # 2️⃣ Determine connection type: SIP (phone) or WebRTC (browser)
    attrs = caller.attributes or {}
    is_sip = bool(attrs.get("lk_callid") or attrs.get("sip.h.x-lk-callid") or attrs.get("sip.twilio.callSid"))
    sip_participant = caller if is_sip else None

    config = None
    tenant_id = None
    call_id = None

    if sip_participant:
        # ========================================
        # PHONE CALL MODE (SIP participant)
        # ========================================
        logger.info("[WORKER ENTRYPOINT] Detected SIP participant (phone call)")
        attrs = sip_participant.attributes
        original_call_sid = attrs.get("lk_callid") or attrs.get("sip.h.x-lk-callid") or attrs.get("sip.twilio.callSid")

        if not original_call_sid:
            raise RuntimeError("Missing CallSid in SIP attributes")

        logger.info(f"[WORKER ENTRYPOINT] CallSid: {original_call_sid}")

        # Load config from Redis by CallSid
        config = await async_redis_client.get(f"call_config:{original_call_sid}")
        if not config:
            raise RuntimeError(f"No config found for CallSid {original_call_sid}")

        config = json.loads(config)
        tenant_id = config.get("tenant_id")
        call_id = config.get("call_id")
        logger.info(f"[WORKER ENTRYPOINT] Loaded config for tenant: {tenant_id}, call_id: {call_id}")

    else:
        # ========================================
        # BROWSER TEST MODE (WebRTC participant)
        # ========================================
        logger.info("[WORKER ENTRYPOINT] Detected WebRTC participant (browser test)")
        
        # Browser test rooms: config is stored by room name
        room_name = ctx.room.name
        config_key = f"room_config:{room_name}"
        logger.info(f"[WORKER ENTRYPOINT] Looking up config for room: {room_name}")
        
        config = await async_redis_client.get(config_key)
        if not config:
            raise RuntimeError(f"No config found for browser test room: {room_name}")
        
        config = json.loads(config)
        tenant_id = config.get("tenant_id")
        call_id = config.get("call_id") or config.get("session_id")
        logger.info(f"[WORKER ENTRYPOINT] Loaded browser test config for tenant: {tenant_id}, call_id: {call_id}")

    # 4️⃣ Build instructions. Append the configured greeting as an explicit
    # opening-line directive so the Live model produces it as its very first
    # turn — no per-turn `instructions=...` round-trip needed. Falling back
    # to a generic greeting if the agent record didn't configure one.
    service_type = config.get("service_type", "Home Services")
    agent_data = config.get("agent_data") or {}
    agent_name = agent_data.get("name", "Assistant")
    greeting_message = agent_data.get("greeting_message") or ""
    business_tz = await _load_business_timezone(tenant_id, agent_data.get("timezone") or "")
    working_hours = agent_data.get("working_hours") or {}
    if not working_hours:
        logger.warning("[WORKER ENTRYPOINT] Agent %s has no opening hours; bookings are not limited to them", agent_data.get("id"))
    schedule_context = describe_current_time(business_tz)
    if working_hours:
        schedule_context += describe_opening_hours(working_hours, APPOINTMENT_DURATION_MINUTES)
    business_name, clinic_context = await _load_clinic_profile(tenant_id) if service_type == "Healthcare" else ("", "")
    instructions = build_agent_instructions(
        service_type=service_type,
        agent_name=agent_name,
        greeting_message=greeting_message,
        system_prompt=agent_data.get("system_prompt"),
        schedule_context=schedule_context,
        business_name=business_name,
        clinic_context=clinic_context,
    )

    # 5️⃣ Create agent. Pass the JobContext through so the agent can call
    # `ctx.api.room.delete_room(...)` for the official SIP hangup.
    # agent_name + service_type are forwarded so the generic capture_lead
    # tool can auto-inject them into the team notification email without
    # the LLM having to know its own identity.
    agent = VoiceAgent(
        instructions=instructions,
        tenant_id=tenant_id,
        call_id=call_id,
        agent_name=agent_name,
        service_type=service_type,
        job_ctx=ctx,
        business_tz=business_tz,
        working_hours=working_hours,
        caller_phone=attrs.get("sip.phoneNumber", "") if sip_participant else "",
    )

# =====================================================
    # ✅ AGENT SESSION — Gemini Live (multimodal realtime)
    # =====================================================
    # The Gemini Live model does STT + LLM + TTS + turn detection in a
    # single bidirectional stream. All of those layers happen server-side
    # at Google, so we do NOT pass `vad=`, `min_endpointing_delay=`,
    # `max_endpointing_delay=`, `allow_interruptions=`, or any other
    # client-side endpointing knobs — they'd just add a redundant
    # processing hop before the model sees the audio.
    #
    # Latency tuning lives on the RealtimeModel via `realtime_input_config`,
    # which pushes tightening to the model boundary where it actually matters.
    # https://ai.google.dev/gemini-api/docs/live
    chosen_voice = (config.get("voice_id") or "").strip()
    live_voice = chosen_voice if chosen_voice in _GEMINI_LIVE_VOICES else GEMINI_LIVE_DEFAULT_VOICE
    logger.info(
        "[REALTIME] Using Gemini Live model=%s voice=%s (requested=%r)",
        GEMINI_LIVE_MODEL, live_voice, chosen_voice or None,
    )

    session = AgentSession(
        llm=RealtimeModel(
            model=GEMINI_LIVE_MODEL,
            voice=live_voice,
            language="en-US",
            temperature=0.4,
            # Audio-only output — no parallel text generation overhead.
            modalities=[Modality.AUDIO],
            # Skip server-side transcription we never read.
            input_audio_transcription=None,
            output_audio_transcription=None,
            realtime_input_config=_GEMINI_LIVE_REALTIME_INPUT_CONFIG,
            **_GEMINI_LIVE_PROACTIVITY,
        ),
    )

    ctx.add_shutdown_callback(agent.drain_background_tasks)
    await session.start(room=ctx.room, agent=agent)
    logger.info("[WORKER ENTRYPOINT] ✓ Agent session started")

    # 7️⃣ Trigger the Live model's first turn. The OPENING LINE directive
    # appended to the prompt above tells the model exactly what to say;
    # we just need to nudge it to start (Gemini Live doesn't auto-emit
    # without a generate_reply call).
    try:
        opening_handle = session.generate_reply()
        await asyncio.wait_for(opening_handle.wait_for_playout(), timeout=15.0)
        logger.info("[WORKER ENTRYPOINT] Greeting played: %r", greeting_message)
    except Exception as exc:
        logger.warning("[WORKER ENTRYPOINT] greeting playout error: %s", exc)

    closed_event = asyncio.Event()

    @session.on("close")
    def on_close(_):
        async def cleanup():
            try:
                # Clean up both tenant_config and room_config
                await async_redis_client.delete(f"tenant_config:{tenant_id}:{call_id}")
                await async_redis_client.delete(f"room_config:{ctx.room.name}")
                logger.info("[CLEANUP] Deleted per-call configs")
            except Exception as e:
                logger.warning(f"[CLEANUP] Failed: {e}")
            closed_event.set()

        asyncio.create_task(cleanup())

    # Hard cap on call duration. Even if the LLM ignores the prompt and never
    # calls end_call, this guarantees the session is torn down so Twilio billing
    # stops, the agent slot is released, and we have a predictable upper bound
    # on call cost. The watchdog is cancelled when the session closes normally.
    async def _call_duration_watchdog() -> None:
        try:
            await asyncio.sleep(MAX_CALL_DURATION_SECONDS)
        except asyncio.CancelledError:
            return
        if closed_event.is_set():
            return
        logger.warning(
            "[CALL] Max duration %ss reached for tenant=%s call=%s — force-closing",
            MAX_CALL_DURATION_SECONDS, tenant_id, call_id,
        )
        try:
            await session.aclose()
        except Exception as exc:
            logger.warning("[CALL] aclose() during watchdog raised: %s", exc)

    watchdog_task = asyncio.create_task(_call_duration_watchdog())
    try:
        await closed_event.wait()
    finally:
        watchdog_task.cancel()
    logger.info(f"[WORKER ENTRYPOINT] Call completed for tenant {tenant_id}")


# =========================================================
# WORKER BOOTSTRAP
# =========================================================
if __name__ == "__main__":
    import multiprocessing

    multiprocessing.freeze_support()

    agents.cli.run_app(
        agents.WorkerOptions(
            entrypoint_fnc=entrypoint,
            api_key=LIVEKIT_API_KEY,
            api_secret=LIVEKIT_API_SECRET,
            ws_url=LIVEKIT_URL,
            agent_name=LIVEKIT_AGENT_NAME,
        )
    )

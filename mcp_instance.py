from mcp.server.fastmcp import FastMCP

from tools.get_medication_context_tool import get_medication_context
from tools.get_vital_trend_tool import get_vital_trend
from tools.suggest_threshold_profile_tool import suggest_threshold_profile
from tools.triage_alarm_tool import triage_alarm

mcp = FastMCP("AlarmIQ", stateless_http=True, host="0.0.0.0")

_original_get_capabilities = mcp._mcp_server.get_capabilities


def _patched_get_capabilities(notification_options, experimental_capabilities):
    caps = _original_get_capabilities(notification_options, experimental_capabilities)
    caps.model_extra["extensions"] = {
        "ai.promptopinion/fhir-context": {
            "scopes": [
                {"name": "patient/Patient.rs", "required": True},
                {"name": "patient/Observation.rs", "required": True},
                {"name": "patient/MedicationRequest.rs", "required": True},
                {"name": "patient/MedicationAdministration.rs", "required": True},
                {"name": "patient/Condition.rs", "required": False},
            ]
        }
    }
    return caps


mcp._mcp_server.get_capabilities = _patched_get_capabilities


# AlarmIQ tools.
# Tools 1 & 2 are data fetchers. Tools 3 & 4 are LLM-backed reasoning.

mcp.tool(
    name="get_vital_trend",
    description=(
        "Low-level data tool. Returns recent observations for one vital sign + summary stats "
        "(mean, min, max, latest, trend, alarm-breach count). "
        "DO NOT call this if the user is asking to triage an alarm — call `triage_alarm` "
        "instead, which handles the data fetch internally and returns the full reasoning. "
        "Only call `get_vital_trend` if the user explicitly asks for raw vital readings or a chart. "
        "Parameters accepted: spo2, heart_rate, respiratory_rate, map, temperature."
    ),
)(get_vital_trend)

mcp.tool(
    name="get_medication_context",
    description=(
        "Low-level data tool. Returns the current patient's active medications and recent "
        "administrations from FHIR, each enriched with known vital sign effects. "
        "DO NOT call this if the user is asking to triage an alarm — `triage_alarm` already "
        "uses this data internally. Only call `get_medication_context` when the user asks "
        "directly about the patient's medications."
    ),
)(get_medication_context)

mcp.tool(
    name="triage_alarm",
    description=(
        "★ PRIMARY TOOL. Triages a single ICU monitor alarm. "
        "Call this — and ONLY this — whenever the user reports an alarm event "
        "(SpO2, heart rate, MAP, respiratory rate, temperature, etc.). "
        "Internally fetches the 4-hour vital trend, active medications, recent administrations, "
        "and alarm recurrence — you do not need to chain other tools. "
        "Returns a complete structured decision: urgency_tier (URGENT | MONITOR | LIKELY_ARTIFACT), "
        "rationale, full interpretation paragraph, contributing_factors, baseline_context, "
        "medication_link, recommended_action, escalate_to_physician (boolean), "
        "reassess_in_minutes, and a confidence score. The response is self-sufficient — "
        "do not call get_vital_trend or get_medication_context after this; just present the result."
    ),
)(triage_alarm)

mcp.tool(
    name="suggest_threshold_profile",
    description=(
        "After at least 3 LIKELY_ARTIFACT classifications for the same parameter, "
        "recommends a patient-specific alarm threshold the nurse can accept. "
        "The numeric value is clamped against hard physiological safety floors (SpO2 >= 88, HR >= 40, "
        "MAP >= 60, etc.) and a 10% per-step adjustment cap — code, not the LLM, owns those limits. "
        "Returns the suggested threshold, justification, expected false-alarm reduction, "
        "physician-approval flag, and a list of any safety clamps that were applied."
    ),
)(suggest_threshold_profile)

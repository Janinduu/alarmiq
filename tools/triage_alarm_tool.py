"""Tool 3 — triage_alarm.

The reasoning core of AlarmIQ. Given an alarm event, the tool:

1. Internally fetches the relevant 4-hour vital trend (in-process call to
   `fetch_vital_trend`, no extra MCP round trip).
2. Internally fetches the patient's active medications + recent administrations.
3. Computes alarm-event recurrence from the vital series (number of distinct
   threshold crossings, median duration of each event) — this is the signal a
   nurse uses to recognise a nuisance pattern.
4. Builds a focused prompt and runs ONE LLM call constrained to a JSON schema.
5. Returns a structured triage decision (URGENT / MONITOR / LIKELY_ARTIFACT)
   with a cited rationale, recommended action, and escalation flag.

Design intent: the agent makes a single tool call ("an alarm fired, please
triage") and gets back a complete machine-consumable decision. No multi-turn
agent dance, no parsing of prose. See PROGRESS.md "Day 2 Strategic finding"
for why this matters.
"""

from __future__ import annotations

import json
import statistics
from datetime import datetime
from typing import Annotated

from mcp.server.fastmcp import Context
from pydantic import Field

from fhir_client import FhirClient
from fhir_utilities import get_fhir_context, get_patient_id_if_context_exists
from reasoning.llm_client import LLMError, generate_structured
from reasoning.prompts import (
    TRIAGE_RESPONSE_SCHEMA,
    TRIAGE_SYSTEM_PROMPT,
    build_triage_user_prompt,
)
from tools.get_medication_context_tool import fetch_medication_context
from tools.get_vital_trend_tool import fetch_vital_trend


_DEFAULT_VITAL_LOOKBACK = 4
_DEFAULT_MED_LOOKBACK = 6


def _compute_alarm_recurrence(
    observations: list[dict],
    alarm_threshold: float | None,
    alarm_type: str | None,
) -> dict | None:
    """Count distinct alarm 'events' in the observation series.

    An 'event' is a contiguous run of readings breaching the alarm_threshold.
    Returns count + median duration (minutes). Returns None if the threshold
    is unknown or the series is too short to analyse.
    """
    if alarm_threshold is None or not observations or len(observations) < 3:
        return None

    def _breaches(v: float) -> bool:
        # If alarm_type is 'high' / 'low', honour it. Otherwise infer from the
        # triggered value relative to the threshold.
        if alarm_type == "high":
            return v > alarm_threshold
        if alarm_type == "low":
            return v < alarm_threshold
        # Default: either side counts as a breach.
        return v > alarm_threshold or v < alarm_threshold

    runs: list[list[dict]] = []
    current: list[dict] = []
    for o in observations:
        if _breaches(float(o["value"])):
            current.append(o)
        else:
            if current:
                runs.append(current)
                current = []
    if current:
        runs.append(current)

    if not runs:
        return {"event_count": 0, "median_duration_minutes": None, "total_minutes_breached": 0}

    durations_min: list[float] = []
    for run in runs:
        try:
            start = datetime.fromisoformat(run[0]["timestamp"].replace("Z", "+00:00"))
            end = datetime.fromisoformat(run[-1]["timestamp"].replace("Z", "+00:00"))
            minutes = max(0.5, (end - start).total_seconds() / 60.0)
        except Exception:
            minutes = 0.5
        durations_min.append(minutes)

    return {
        "event_count": len(runs),
        "median_duration_minutes": round(statistics.median(durations_min), 1),
        "max_duration_minutes": round(max(durations_min), 1),
        "total_minutes_breached": round(sum(durations_min), 1),
    }


async def triage_alarm(
    parameter: Annotated[
        str,
        Field(description="Vital sign that triggered the alarm. e.g. spo2, heart_rate, respiratory_rate, map, temperature."),
    ],
    triggered_value: Annotated[
        float,
        Field(description="The vital reading that crossed the alarm threshold."),
    ],
    alarm_threshold: Annotated[
        float | None,
        Field(description="The threshold value the reading crossed. Optional but improves reasoning."),
    ] = None,
    alarm_type: Annotated[
        str | None,
        Field(description="Direction of the breach: 'low', 'high', or 'rate-of-change'."),
    ] = None,
    triggered_at: Annotated[
        str | None,
        Field(description="ISO8601 timestamp the alarm fired. If omitted, treated as 'just now'."),
    ] = None,
    alarm_id: Annotated[
        str | None,
        Field(description="Caller-supplied id echoed back in the response for logging / correlation."),
    ] = None,
    patient_age: Annotated[
        int | None,
        Field(description="Patient age. Optional context that can shape interpretation."),
    ] = None,
    primary_diagnosis: Annotated[
        str | None,
        Field(description="Primary working diagnosis. Optional context."),
    ] = None,
    patientId: Annotated[  # noqa: N803
        str | None,
        Field(description="Patient FHIR id. Optional — usually injected via Po's FHIR context."),
    ] = None,
    ctx: Context = None,
) -> str:
    if not patientId:
        patientId = get_patient_id_if_context_exists(ctx)
        if not patientId:
            raise ValueError("No patient context available — pass patientId or invoke from a patient session.")

    fhir_context = get_fhir_context(ctx)
    if not fhir_context:
        raise ValueError("FHIR context could not be retrieved from request headers.")

    client = FhirClient(base_url=fhir_context.url, token=fhir_context.token)

    # Fetch the data the LLM will reason over.
    # downsample=False so alarm-recurrence detection sees every reading; the prompt
    # builder downsamples again when including sample readings in the LLM context.
    vital_trend = await fetch_vital_trend(
        client=client,
        patient_id=patientId,
        parameter=parameter,
        lookback_hours=_DEFAULT_VITAL_LOOKBACK,
        downsample=False,
    )
    medication_context = await fetch_medication_context(
        client=client,
        patient_id=patientId,
        lookback_hours=_DEFAULT_MED_LOOKBACK,
    )

    alarm_event = {
        "alarm_id": alarm_id,
        "parameter": parameter,
        "triggered_value": triggered_value,
        "alarm_threshold": alarm_threshold,
        "alarm_type": alarm_type,
        "triggered_at": triggered_at,
    }
    patient_context = None
    if patient_age is not None or primary_diagnosis:
        patient_context = {"age": patient_age, "primary_diagnosis": primary_diagnosis}

    alarm_recurrence = _compute_alarm_recurrence(
        vital_trend.get("observations") or [],
        alarm_threshold,
        alarm_type,
    )

    user_prompt = build_triage_user_prompt(
        alarm_event=alarm_event,
        vital_trend=vital_trend,
        medication_context=medication_context,
        patient_context=patient_context,
        alarm_recurrence=alarm_recurrence,
    )

    try:
        decision = await generate_structured(
            system_prompt=TRIAGE_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            schema=TRIAGE_RESPONSE_SCHEMA,
            temperature=0.1,
            max_output_tokens=1500,
        )
    except LLMError as e:
        # Fail loudly — never silently degrade a clinical decision.
        return json.dumps({
            "error": "LLM_ERROR",
            "message": str(e),
            "alarm_id": alarm_id,
        })

    # Echo metadata so the caller can correlate / log.
    decision["alarm_id"] = alarm_id
    decision["patient_id"] = patientId
    decision["parameter"] = parameter
    decision["triggered_value"] = triggered_value
    if vital_trend.get("summary"):
        decision["vital_summary"] = vital_trend["summary"]
    if alarm_recurrence is not None:
        decision["alarm_recurrence"] = alarm_recurrence
    return json.dumps(decision)

"""Tool 4 — suggest_threshold_profile.

After a series of LIKELY_ARTIFACT classifications, recommend a patient-specific
threshold the nurse can accept. This is AlarmIQ's "actionable deliverable" —
it doesn't just classify, it proposes a change.

The LLM produces the *justification narrative*. The numeric value is then
clamped against hard physiological floors / ceilings and a max-step cap by
`reasoning.safety_floors.clamp_threshold_suggestion` BEFORE we return.

This split is deliberate: a clinically dangerous suggestion cannot reach the
nurse even if the LLM produced one — code, not prompt, owns safety.
"""

from __future__ import annotations

import json
from typing import Annotated

from mcp.server.fastmcp import Context
from pydantic import Field

from fhir_client import FhirClient
from fhir_utilities import get_fhir_context, get_patient_id_if_context_exists
from reasoning.llm_client import LLMError, generate_structured
from reasoning.prompts import (
    THRESHOLD_RESPONSE_SCHEMA,
    THRESHOLD_SYSTEM_PROMPT,
    build_threshold_user_prompt,
)
from reasoning.safety_floors import clamp_threshold_suggestion
from tools.get_vital_trend_tool import fetch_vital_trend


_DEFAULT_VITAL_LOOKBACK = 4
_MIN_PRIOR_ARTIFACTS_TO_SUGGEST = 3


async def suggest_threshold_profile(
    parameter: Annotated[
        str,
        Field(description="Vital sign whose threshold should be reconsidered, e.g. heart_rate, spo2."),
    ],
    current_threshold: Annotated[
        float,
        Field(description="The current alarm threshold value, in the vital's native unit."),
    ],
    direction: Annotated[
        str,
        Field(description="'raise' to loosen the alarm (fewer false positives), 'lower' to tighten it."),
    ],
    alarm_history_count: Annotated[
        int,
        Field(description="How many alarms have fired for this parameter in the lookback window.", ge=0),
    ],
    recent_triage_decisions: Annotated[
        list[str] | None,
        Field(description="Optional list of recent urgency_tier strings (e.g. ['LIKELY_ARTIFACT', 'LIKELY_ARTIFACT', 'MONITOR']). Used to gate suggestions: at least 3 LIKELY_ARTIFACT entries are required before a suggestion is produced."),
    ] = None,
    patientId: Annotated[  # noqa: N803
        str | None,
        Field(description="Patient FHIR id. Optional — usually injected via Po's FHIR context."),
    ] = None,
    ctx: Context = None,
) -> str:
    if direction not in ("raise", "lower"):
        raise ValueError("direction must be 'raise' or 'lower'.")

    # Code-enforced gate: never suggest a change without enough evidence of false positives.
    artifact_count = sum(1 for d in (recent_triage_decisions or []) if d == "LIKELY_ARTIFACT")
    if artifact_count < _MIN_PRIOR_ARTIFACTS_TO_SUGGEST:
        return json.dumps({
            "suggested_threshold": None,
            "current_threshold": current_threshold,
            "delta": 0,
            "delta_pct": 0,
            "requires_physician_approval": False,
            "expected_false_alarm_reduction": "",
            "justification": (
                f"Insufficient evidence to suggest a threshold change. AlarmIQ requires at least "
                f"{_MIN_PRIOR_ARTIFACTS_TO_SUGGEST} prior LIKELY_ARTIFACT classifications in the window; "
                f"only {artifact_count} present."
            ),
            "suggested_reassessment_hours": 0,
            "safety_notes": [],
            "gate": "INSUFFICIENT_EVIDENCE",
        })

    if not patientId:
        patientId = get_patient_id_if_context_exists(ctx)
        if not patientId:
            raise ValueError("No patient context available — pass patientId or invoke from a patient session.")

    fhir_context = get_fhir_context(ctx)
    if not fhir_context:
        raise ValueError("FHIR context could not be retrieved from request headers.")

    client = FhirClient(base_url=fhir_context.url, token=fhir_context.token)
    vital_trend = await fetch_vital_trend(
        client=client,
        patient_id=patientId,
        parameter=parameter,
        lookback_hours=_DEFAULT_VITAL_LOOKBACK,
        downsample=False,
    )

    user_prompt = build_threshold_user_prompt(
        parameter=parameter,
        current_threshold=current_threshold,
        direction=direction,
        vital_trend=vital_trend,
        alarm_history_count=alarm_history_count,
        recent_triage_decisions=recent_triage_decisions,
    )

    try:
        llm_out = await generate_structured(
            system_prompt=THRESHOLD_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            schema=THRESHOLD_RESPONSE_SCHEMA,
            temperature=0.1,
            max_output_tokens=600,
        )
    except LLMError as e:
        return json.dumps({"error": "LLM_ERROR", "message": str(e)})

    # Code-enforced clamp on the numeric value the LLM produced.
    clamped = clamp_threshold_suggestion(
        parameter=parameter,
        current_threshold=current_threshold,
        llm_suggested_threshold=float(llm_out["suggested_threshold"]),
        direction=direction,
    )

    return json.dumps({
        "suggested_threshold": clamped.suggested_threshold,
        "current_threshold": clamped.current_threshold,
        "delta": clamped.delta,
        "delta_pct": clamped.delta_pct,
        "requires_physician_approval": clamped.requires_physician_approval,
        "safety_floor": clamped.safety_floor,
        "safety_ceiling": clamped.safety_ceiling,
        "justification": llm_out.get("justification", ""),
        "expected_false_alarm_reduction": llm_out.get("expected_false_alarm_reduction", ""),
        "suggested_reassessment_hours": llm_out.get("suggested_reassessment_hours", 24),
        "safety_notes": clamped.notes,
        "clamps_applied": {
            "floor": clamped.floor_clamp_applied,
            "ceiling": clamped.ceiling_clamp_applied,
            "delta": clamped.delta_clamp_applied,
        },
        "gate": "OK",
    })

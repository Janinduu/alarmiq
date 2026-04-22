"""LLM prompt templates for Tools 3 and 4.

Kept in one file so the prompts can be iterated as a unit. Both prompts:

- Are deliberately compact — Tool 3 must fit in <3,000 input tokens to justify
  its existence over the agent's organic chaining (which burned ~100k tokens
  in Day 2 testing).
- Force structured JSON output via `response_schema`, so callers can rely on
  the shape rather than parsing prose.
- Embed the LLM's reasoning in a `rationale` + `interpretation` field, never
  in a wrapping prose paragraph. This makes them safe to chain into other
  tools without regex hacks.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone


# ---- Tool 3: triage_alarm ----------------------------------------------------

TRIAGE_SYSTEM_PROMPT = """You are a clinical decision support AI assisting ICU nurses with alarm interpretation.

You receive: an alarm event, the 4-hour trend of the alarmed vital, the patient's active and recent medications, (when available) age + primary diagnosis, and alarm-recurrence stats (how many distinct threshold crossings happened in the window and how long each lasted).

Your job: classify the alarm into one of three urgency tiers and return a structured JSON triage decision.

Decision procedure — evaluate in this order and STOP at the first match:

STEP 1: Is there an active or recently administered medication whose known vital-sign effect matches the direction of the current trend?
   - Opioid (morphine, fentanyl, hydromorphone, ...) actively infusing or administered in the last 60 min: expected to lower SpO2 and respiratory rate. A matching drift triggers MONITOR, not URGENT — even if the triggered value is modestly below threshold.
   - Beta-blocker (metoprolol, esmolol, ...) or non-dihydropyridine calcium channel blocker (diltiazem, verapamil, ...) active: expected to lower heart rate. A matching mild bradycardia triggers MONITOR, not URGENT.
   - Vasopressor / inotrope (norepinephrine, epinephrine, ...) active: expected to raise MAP and heart rate. A matching elevation triggers MONITOR, not URGENT.
   - Propofol / dexmedetomidine / benzodiazepine active: expected to lower MAP and occasionally SpO2/RR. Matching drift triggers MONITOR.
   - If a medication explains the trend, classify as MONITOR and cite the drug name, dose, route, and minutes-since-administration. Specify reassessment timing. Do NOT escalate unless the deviation is severe enough to threaten organ perfusion (e.g. SpO2 < 85, MAP < 50, HR < 35) or is continuing to worsen beyond what the medication alone would explain.

STEP 2 (if no medication explains): Does the alarm-recurrence pattern indicate artifact?
   LIKELY_ARTIFACT ONLY when ALL of:
   - >=3 distinct alarm events in the 4-hour window.
   - Each event short (median duration <=3 minutes AND max duration <=5 minutes).
   - No concerning trend between events (baseline mean is within normal range).
   - No active medication that could explain deterioration.
   Even if the triggered value is outside the safety floor (e.g. brief dips below HR 40), a recurring short self-resolving pattern with no medication driver still fits LIKELY_ARTIFACT — the brief excursions alone don't create sustained risk.

STEP 3 (neither medication explanation nor artifact pattern): URGENT when ANY of:
   - Single continuous breach lasting >10 minutes with no medication explanation.
   - Monotonic deterioration of the vital from baseline to well past threshold, with no drug link.
   - Triggered value is far outside the safe range AND sustained (SpO2 <88% for multiple readings, HR <40 or >130 sustained, MAP <55 sustained).
   - Patient has risk factors (post-operative, immunocompromised, active infection, recent bleed) AND the breach is not explained by medication.

Otherwise: MONITOR. Always specify reassessment timing.

Hard rules:
- Never dismiss an alarm without citing specific data supporting the interpretation (timestamp + value, or drug + time-since-administration, or alarm-recurrence counts).
- Medication-linked interpretations MUST cite the drug name, dose, route, and minutes-since-administration (or "actively infusing" if continuous).
- The `rationale` field must be readable by a nurse in under 10 seconds.
- The `interpretation` field is 2-4 sentences and explains the reasoning chain.
- Output MUST be valid JSON matching the response schema. No prose outside the JSON.
"""


TRIAGE_RESPONSE_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "urgency_tier": {
            "type": "string",
            "enum": ["URGENT", "MONITOR", "LIKELY_ARTIFACT"],
        },
        "rationale": {
            "type": "string",
            "description": "1-2 sentences for the nurse, readable in under 10 seconds.",
        },
        "interpretation": {
            "type": "string",
            "description": "Full clinical reasoning, 2-4 sentences. Cite specific data.",
        },
        "contributing_factors": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Bullet-style factors that influenced the decision.",
        },
        "baseline_context": {
            "type": "string",
            "description": "Single sentence describing the patient's baseline range for this vital, e.g. 'SpO2 baseline 95-97% over the prior 3.5 hours'.",
        },
        "medication_link": {
            "type": "string",
            "description": "If a recent medication explains (or contributes to) the alarm, state the drug, dose, time-since-admin, and effect link. Empty string if no medication link applies.",
        },
        "recommended_action": {
            "type": "string",
            "description": "Specific next step the nurse should take. Imperative voice.",
        },
        "escalate_to_physician": {"type": "boolean"},
        "reassess_in_minutes": {
            "type": "integer",
            "description": "Minutes until next reassessment (0 if URGENT and continuous monitoring is already implied).",
        },
        "confidence": {
            "type": "number",
            "description": "Confidence in the urgency_tier classification, 0.0 to 1.0.",
        },
    },
    "required": [
        "urgency_tier",
        "rationale",
        "interpretation",
        "contributing_factors",
        "baseline_context",
        "medication_link",
        "recommended_action",
        "escalate_to_physician",
        "reassess_in_minutes",
        "confidence",
    ],
}


def build_triage_user_prompt(
    *,
    alarm_event: dict,
    vital_trend: dict,
    medication_context: dict,
    patient_context: dict | None = None,
    alarm_recurrence: dict | None = None,
) -> str:
    """Compose the per-call user prompt. Keep this tight — every token costs."""
    lines: list[str] = []

    # Alarm event header
    lines.append("ALARM EVENT")
    lines.append(f"  parameter: {alarm_event.get('parameter')}")
    lines.append(f"  triggered_value: {alarm_event.get('triggered_value')}")
    if alarm_event.get("alarm_threshold") is not None:
        lines.append(f"  alarm_threshold: {alarm_event.get('alarm_threshold')}")
    if alarm_event.get("alarm_type"):
        lines.append(f"  alarm_type: {alarm_event.get('alarm_type')}")
    if alarm_event.get("triggered_at"):
        lines.append(f"  triggered_at: {alarm_event.get('triggered_at')}")

    # Vital trend (summary first, then a downsampled time series)
    summary = vital_trend.get("summary") or {}
    obs = vital_trend.get("observations") or []
    lines.append("")
    lines.append(f"VITAL TREND ({vital_trend.get('display', '')}, "
                 f"last {vital_trend.get('lookback_hours', '?')}h, "
                 f"{vital_trend.get('observation_count', 0)} readings, unit: {vital_trend.get('unit', '')})")
    if summary:
        lines.append(f"  baseline (mean): {summary.get('mean')}")
        lines.append(f"  range: {summary.get('min')} - {summary.get('max')}")
        lines.append(f"  trend: {summary.get('trend')}")
        lines.append(f"  first reading: {summary.get('first')} at {summary.get('earliest_timestamp')}")
        lines.append(f"  latest reading: {summary.get('latest')} at {summary.get('latest_timestamp')}")
        lines.append(f"  alarm-eligible breaches in window: {summary.get('alarm_breach_count')}")
    if obs:
        # Downsample: include every Nth reading to keep token cost flat regardless of density.
        step = max(1, len(obs) // 12)
        sampled = obs[::step][-12:]  # keep ~12 evenly-spaced points, ending with newest
        lines.append("  sample readings (oldest -> newest):")
        for o in sampled:
            lines.append(f"    {o.get('timestamp')}  {o.get('value')}")

    # Alarm recurrence — distinct threshold-crossing events in the window.
    # Critical for distinguishing nuisance patterns from sustained deterioration.
    if alarm_recurrence is not None:
        lines.append("")
        lines.append("ALARM RECURRENCE IN WINDOW")
        lines.append(f"  distinct alarm events (threshold crossings): {alarm_recurrence.get('event_count')}")
        if alarm_recurrence.get("median_duration_minutes") is not None:
            lines.append(f"  median event duration: {alarm_recurrence.get('median_duration_minutes')} min")
            lines.append(f"  longest event duration: {alarm_recurrence.get('max_duration_minutes')} min")
            lines.append(f"  total minutes breached: {alarm_recurrence.get('total_minutes_breached')} min")
        lines.append(
            "  Interpretation guidance: many brief events that self-resolved suggest a nuisance pattern; "
            "one sustained event suggests deterioration."
        )

    # Medication context
    active = medication_context.get("active_medications") or []
    recent = medication_context.get("recent_administrations") or []
    lines.append("")
    lines.append(f"MEDICATIONS  (active: {len(active)}, recent administrations: {len(recent)})")
    if active:
        lines.append("  Active medications:")
        for m in active:
            effects = ", ".join(f"{e['parameter']} {e['direction']}" for e in (m.get("relevant_effects") or []))
            effects_part = f"  effects: {effects}" if effects else ""
            lines.append(f"    - {m.get('name')} {m.get('dose_value') or ''}{m.get('dose_unit') or ''} "
                         f"{m.get('route') or ''}  [class: {m.get('drug_class') or 'unclassified'}]{effects_part}")
    if recent:
        lines.append("  Recent administrations:")
        for a in recent:
            effects = ", ".join(f"{e['parameter']} {e['direction']}" for e in (a.get("known_vital_effects") or []))
            effects_part = f"  effects: {effects}" if effects else ""
            lines.append(f"    - {a.get('medication')} {a.get('dose_value') or ''}{a.get('dose_unit') or ''} "
                         f"administered {a.get('minutes_ago')} min ago at {a.get('administered_at')} "
                         f"[class: {a.get('drug_class') or 'unclassified'}]{effects_part}")

    # Patient context
    if patient_context:
        lines.append("")
        lines.append("PATIENT CONTEXT")
        if patient_context.get("age") is not None:
            lines.append(f"  age: {patient_context['age']}")
        if patient_context.get("primary_diagnosis"):
            lines.append(f"  primary_diagnosis: {patient_context['primary_diagnosis']}")

    lines.append("")
    lines.append(f"Reasoning timestamp: {datetime.now(timezone.utc).isoformat().replace('+00:00', 'Z')}")
    lines.append("")
    lines.append("Produce the structured triage decision now.")
    return "\n".join(lines)


# ---- Tool 4: suggest_threshold_profile ---------------------------------------

THRESHOLD_SYSTEM_PROMPT = """You suggest a patient-specific alarm threshold based on the recent vital trend and recent triage history.

Important:
- You produce only the suggested threshold *number* and a justification.
- The numeric safety boundaries (hard physiological floors and ceilings) and the maximum-step cap are enforced in code AFTER your suggestion. So your job is to recommend the clinically sensible value; if you overshoot, downstream code will clamp it.
- Cite the specific 4h baseline range you observed.
- Explicitly state how many of the recent alarms would have been suppressed by the new threshold (use the data you were given).

Output MUST be valid JSON matching the response schema. No prose outside the JSON.
"""


THRESHOLD_RESPONSE_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "suggested_threshold": {
            "type": "number",
            "description": "Numeric value of the suggested new alarm threshold, in the same unit as current_threshold.",
        },
        "justification": {
            "type": "string",
            "description": "1-3 sentences explaining the basis for the suggestion. MUST cite the 4h baseline range observed.",
        },
        "expected_false_alarm_reduction": {
            "type": "string",
            "description": "Plain-language statement of how many recent alarms would be suppressed.",
        },
        "suggested_reassessment_hours": {
            "type": "integer",
            "description": "Hours until the suggested threshold should be reassessed.",
        },
    },
    "required": ["suggested_threshold", "justification", "expected_false_alarm_reduction", "suggested_reassessment_hours"],
}


def build_threshold_user_prompt(
    *,
    parameter: str,
    current_threshold: float,
    direction: str,
    vital_trend: dict,
    alarm_history_count: int,
    recent_triage_decisions: list[str] | None = None,
) -> str:
    summary = vital_trend.get("summary") or {}
    lines = [
        "PARAMETER: " + parameter,
        f"CURRENT_THRESHOLD: {current_threshold} {vital_trend.get('unit', '')}",
        f"DIRECTION: {direction}  # 'raise' = loosen alarm, 'lower' = tighten alarm",
        "",
        f"VITAL TREND ({vital_trend.get('display', '')}, last {vital_trend.get('lookback_hours', '?')}h)",
    ]
    if summary:
        lines += [
            f"  baseline (mean): {summary.get('mean')}",
            f"  range: {summary.get('min')} - {summary.get('max')}",
            f"  trend: {summary.get('trend')}",
            f"  alarm-eligible breaches in window: {summary.get('alarm_breach_count')}",
        ]
    lines.append("")
    lines.append(f"ALARM_HISTORY_COUNT: {alarm_history_count} alarms fired for this parameter in the lookback window.")
    if recent_triage_decisions:
        decisions = json.dumps(recent_triage_decisions)
        lines.append(f"RECENT_TRIAGE_DECISIONS: {decisions}")
    lines.append("")
    lines.append("Produce the structured threshold suggestion now.")
    return "\n".join(lines)

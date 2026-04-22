"""Code-enforced safety boundaries for Tool 4 (`suggest_threshold_profile`).

The LLM produces the *justification narrative*. This module produces the *number*.
By keeping the floor logic in Python rather than in a prompt, the LLM cannot
recommend a threshold below a hard physiological limit even if it tried —
because the value it suggests is post-hoc clamped here before the tool returns.

Two safety rules are enforced together:

1. **Hard physiological floor / ceiling** — pulled from `loinc_map.VITALS`. Below
   this is unrecoverable patient harm territory; we never recommend it.
2. **Maximum delta from current threshold** — capped per call. Even if the LLM
   wants a 25% loosening, we cap each adjustment to a clinically modest step.
"""

from __future__ import annotations

from dataclasses import dataclass

from loinc_map import resolve as resolve_vital


# Maximum single-step adjustment, expressed as a fraction of the current threshold.
# A 10% jump is the upper bound a single AlarmIQ run will recommend; anything
# larger requires multiple sessions or a physician override.
MAX_RELATIVE_DELTA = 0.10

# Anything beyond this fraction always requires physician approval, even if
# within the safety floor.
PHYSICIAN_APPROVAL_THRESHOLD = 0.05  # 5% delta -> physician must approve


@dataclass(frozen=True)
class ClampedSuggestion:
    suggested_threshold: float
    current_threshold: float
    delta: float
    delta_pct: float
    requires_physician_approval: bool
    safety_floor: float | None
    safety_ceiling: float | None
    floor_clamp_applied: bool       # true if LLM's number had to be raised to safety floor
    ceiling_clamp_applied: bool     # true if LLM's number had to be lowered to safety ceiling
    delta_clamp_applied: bool       # true if change was larger than MAX_RELATIVE_DELTA
    notes: list[str]                # human-readable record of every clamp the code applied


def clamp_threshold_suggestion(
    *,
    parameter: str,
    current_threshold: float,
    llm_suggested_threshold: float,
    direction: str,                  # "raise" (alarm fires too easily) or "lower"
) -> ClampedSuggestion:
    """Apply safety floor + ceiling + max-delta clamps to an LLM suggestion.

    `direction` is informational — if the LLM contradicts the requested direction
    (e.g. asks to lower SpO2 threshold when we wanted to raise it), we still clamp
    but the `notes` will record the contradiction so the caller can flag it.
    """
    vital = resolve_vital(parameter)
    notes: list[str] = []
    suggested = float(llm_suggested_threshold)

    # 1. Floor / ceiling enforcement (cannot be overridden by anything)
    floor_clamp_applied = False
    ceiling_clamp_applied = False
    if vital.safety_floor is not None and suggested < vital.safety_floor:
        notes.append(
            f"LLM suggestion {suggested} {vital.unit} is below safety floor "
            f"{vital.safety_floor} {vital.unit}; clamped to floor."
        )
        suggested = vital.safety_floor
        floor_clamp_applied = True
    if vital.safety_ceiling is not None and suggested > vital.safety_ceiling:
        notes.append(
            f"LLM suggestion {suggested} {vital.unit} is above safety ceiling "
            f"{vital.safety_ceiling} {vital.unit}; clamped to ceiling."
        )
        suggested = vital.safety_ceiling
        ceiling_clamp_applied = True

    # 2. Max-delta enforcement
    delta_clamp_applied = False
    raw_delta = suggested - current_threshold
    raw_pct = abs(raw_delta) / current_threshold if current_threshold else 0
    if raw_pct > MAX_RELATIVE_DELTA:
        capped_delta = MAX_RELATIVE_DELTA * current_threshold
        capped = current_threshold + (capped_delta if raw_delta > 0 else -capped_delta)
        notes.append(
            f"Adjustment from {current_threshold} to {round(suggested, 2)} ({round(raw_pct * 100, 1)}%) "
            f"exceeds the per-call cap of {int(MAX_RELATIVE_DELTA * 100)}%; "
            f"clamped to {round(capped, 2)}."
        )
        suggested = capped
        delta_clamp_applied = True

    # Direction sanity-check (informational only — we do not flip the sign)
    if direction == "raise" and suggested < current_threshold:
        notes.append(
            "Caller requested a 'raise' (loosen alarm) but the suggested threshold is lower — review."
        )
    elif direction == "lower" and suggested > current_threshold:
        notes.append(
            "Caller requested a 'lower' (tighten alarm) but the suggested threshold is higher — review."
        )

    final_delta = round(suggested - current_threshold, 2)
    final_pct = abs(final_delta) / current_threshold if current_threshold else 0
    requires_md_approval = final_pct >= PHYSICIAN_APPROVAL_THRESHOLD

    return ClampedSuggestion(
        suggested_threshold=round(suggested, 2),
        current_threshold=round(current_threshold, 2),
        delta=final_delta,
        delta_pct=round(final_pct, 4),
        requires_physician_approval=requires_md_approval,
        safety_floor=vital.safety_floor,
        safety_ceiling=vital.safety_ceiling,
        floor_clamp_applied=floor_clamp_applied,
        ceiling_clamp_applied=ceiling_clamp_applied,
        delta_clamp_applied=delta_clamp_applied,
        notes=notes,
    )

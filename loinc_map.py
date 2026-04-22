"""LOINC code lookup for the vitals AlarmIQ reasons over.

Keep this list small and clinically meaningful — these are the only parameters
AlarmIQ tools accept. Adding more here without a tool that uses them is dead code.
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class VitalDef:
    key: str          # short identifier our tools accept (e.g. "spo2")
    loinc: str        # LOINC code stored on FHIR Observations
    display: str      # human label for prompts and logs
    unit: str         # UCUM unit (matches what the bundle generator emits)
    safety_floor: float | None = None     # hard low limit Tool 4 may never cross
    safety_ceiling: float | None = None   # hard high limit Tool 4 may never cross


# Note: safety floors/ceilings are conservative defaults from common ICU practice.
# Tool 4 (suggest_threshold_profile) clamps any LLM-suggested threshold against these.
VITALS: dict[str, VitalDef] = {
    "spo2":           VitalDef("spo2",           "2708-6", "Oxygen saturation",  "%",      safety_floor=88.0),
    "heart_rate":     VitalDef("heart_rate",     "8867-4", "Heart rate",         "/min",   safety_floor=40.0,  safety_ceiling=140.0),
    "respiratory_rate": VitalDef("respiratory_rate", "9279-1", "Respiratory rate", "/min", safety_floor=8.0,   safety_ceiling=30.0),
    "map":            VitalDef("map",            "8478-0", "Mean arterial pressure", "mm[Hg]", safety_floor=60.0),
    "temperature":    VitalDef("temperature",    "8310-5", "Body temperature",   "Cel",    safety_floor=35.0,  safety_ceiling=39.5),
}

# Aliases the LLM or callers might use — normalise to canonical keys.
ALIASES: dict[str, str] = {
    "hr": "heart_rate",
    "pulse": "heart_rate",
    "rr": "respiratory_rate",
    "resp_rate": "respiratory_rate",
    "o2": "spo2",
    "oxygen_saturation": "spo2",
    "temp": "temperature",
    "mean_arterial_pressure": "map",
}


def resolve(parameter: str) -> VitalDef:
    """Resolve a parameter name to its VitalDef. Raises ValueError on unknown."""
    key = parameter.strip().lower().replace("-", "_").replace(" ", "_")
    key = ALIASES.get(key, key)
    if key not in VITALS:
        known = sorted(VITALS.keys())
        raise ValueError(f"Unknown vital parameter '{parameter}'. Known: {known}")
    return VITALS[key]

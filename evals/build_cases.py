"""Generator for AlarmIQ eval cases.

Python is the single source of truth. Running this script emits one JSON file per
case into `evals/cases/`. Cases cover the full decision space — morphine dips
that should be MONITOR, sustained deterioration that should be URGENT, nuisance
patterns that should be LIKELY_ARTIFACT, and edge cases that force the prompt
to consider multiple signals at once.

    python evals/build_cases.py

Each case file is self-contained (pre-built vital_trend + medication_context
dicts matching what Tools 1 & 2 would have returned against a real FHIR server),
so the runner does not need FHIR network access.

Schema per case:
    id            unique identifier (also the filename stem)
    description   one-sentence clinical framing
    alarm         alarm_event dict for Tool 3
    vital_trend   output-shape of fetch_vital_trend()
    medication_context  output-shape of fetch_medication_context()
    patient_context     optional {age, primary_diagnosis}
    expected      {
                    tier:        one of URGENT | MONITOR | LIKELY_ARTIFACT
                    escalate:    expected bool for escalate_to_physician
                    required_citations:  list of substring checks for the
                                          interpretation field (case-insensitive)
                    allow_downgrade_to: optional list of tiers that are
                                          clinically defensible alternatives
                                          (kept tight — used sparingly)
                  }
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

# ---- Helpers to generate trend dicts in the exact shape fetch_vital_trend produces -----

_NOW = datetime.now(timezone.utc).replace(microsecond=0)


def _iso(dt: datetime) -> str:
    return dt.isoformat().replace("+00:00", "Z")


def _trend(
    *,
    parameter: str,
    loinc: str,
    display: str,
    unit: str,
    series: list[tuple[int, float]],   # list of (minutes_before_now, value)
    safety_floor: float | None = None,
    safety_ceiling: float | None = None,
    lookback_hours: int = 4,
) -> dict:
    series_sorted = sorted(series, key=lambda x: -x[0])  # oldest first
    obs = [
        {"timestamp": _iso(_NOW - timedelta(minutes=m)), "value": round(v, 2), "status": "final"}
        for m, v in series_sorted
    ]
    values = [v for _, v in series_sorted]
    if not values:
        return {
            "parameter": parameter,
            "loinc": loinc,
            "display": display,
            "unit": unit,
            "lookback_hours": lookback_hours,
            "observation_count": 0,
            "observations": [],
            "summary": None,
        }

    # Simple trend label to match _trend_label in the production tool.
    head_n = max(2, len(values) // 4)
    tail_n = max(2, len(values) // 4)
    head_mean = sum(values[:head_n]) / head_n
    tail_mean = sum(values[-tail_n:]) / tail_n
    delta = tail_mean - head_mean
    rel = abs(delta) / head_mean if head_mean else 0
    if rel < 0.03:
        trend_label = "stable"
    elif rel < 0.10:
        trend_label = "rising" if delta > 0 else "falling"
    else:
        trend_label = "rising" if delta > 0 else "falling"

    def _breach(v: float) -> bool:
        if safety_floor is not None and v < safety_floor:
            return True
        if safety_ceiling is not None and v > safety_ceiling:
            return True
        return False

    summary = {
        "mean": round(sum(values) / len(values), 2),
        "min": round(min(values), 2),
        "max": round(max(values), 2),
        "first": round(values[0], 2),
        "latest": round(values[-1], 2),
        "trend": trend_label,
        "alarm_breach_count": sum(1 for v in values if _breach(v)),
        "earliest_timestamp": obs[0]["timestamp"],
        "latest_timestamp": obs[-1]["timestamp"],
    }
    return {
        "parameter": parameter,
        "loinc": loinc,
        "display": display,
        "unit": unit,
        "lookback_hours": lookback_hours,
        "observation_count": len(values),
        "observations_returned": len(obs),
        "observations": obs,
        "summary": summary,
    }


def trend_spo2(series: list[tuple[int, float]]) -> dict:
    return _trend(
        parameter="spo2", loinc="2708-6",
        display="Oxygen saturation", unit="%",
        safety_floor=88.0, series=series,
    )


def trend_hr(series: list[tuple[int, float]]) -> dict:
    return _trend(
        parameter="heart_rate", loinc="8867-4",
        display="Heart rate", unit="/min",
        safety_floor=40.0, safety_ceiling=140.0, series=series,
    )


def trend_rr(series: list[tuple[int, float]]) -> dict:
    return _trend(
        parameter="respiratory_rate", loinc="9279-1",
        display="Respiratory rate", unit="/min",
        safety_floor=8.0, safety_ceiling=30.0, series=series,
    )


def trend_map(series: list[tuple[int, float]]) -> dict:
    return _trend(
        parameter="map", loinc="8478-0",
        display="Mean arterial pressure", unit="mm[Hg]",
        safety_floor=60.0, series=series,
    )


def trend_temp(series: list[tuple[int, float]]) -> dict:
    return _trend(
        parameter="temperature", loinc="8310-5",
        display="Body temperature", unit="Cel",
        safety_floor=35.0, safety_ceiling=39.5, series=series,
    )


def no_meds() -> dict:
    return {
        "patient_id": "eval",
        "lookback_hours": 6,
        "active_medications_count": 0,
        "active_medications": [],
        "recent_administrations_count": 0,
        "recent_administrations": [],
    }


def meds_with(
    *,
    active: list[dict] | None = None,
    recent: list[dict] | None = None,
) -> dict:
    active = active or []
    recent = recent or []
    return {
        "patient_id": "eval",
        "lookback_hours": 6,
        "active_medications_count": len(active),
        "active_medications": active,
        "recent_administrations_count": len(recent),
        "recent_administrations": recent,
    }


def active_morphine() -> dict:
    return {
        "name": "morphine sulfate",
        "rxnorm_code": "894378",
        "drug_class": "opioid analgesic",
        "dose_value": 4, "dose_unit": "mg",
        "route": "Intravenous",
        "frequency": "morphine sulfate 4mg Intravenous — every 4 hours as needed for pain",
        "relevant_effects": [
            {"parameter": "spo2", "direction": "decrease",
             "description": "Opioid-induced respiratory depression can lower SpO2 within 10-30 min of IV administration."},
            {"parameter": "respiratory_rate", "direction": "decrease",
             "description": "Opioids reduce respiratory drive — RR may fall below baseline."},
            {"parameter": "heart_rate", "direction": "decrease",
             "description": "Opioids can cause mild bradycardia."},
        ],
    }


def recent_morphine(minutes_ago: int, dose: float = 4) -> dict:
    return {
        "medication": "morphine sulfate", "rxnorm_code": "894378",
        "drug_class": "opioid analgesic",
        "administered_at": _iso(_NOW - timedelta(minutes=minutes_ago)),
        "minutes_ago": minutes_ago,
        "dose_value": dose, "dose_unit": "mg",
        "known_vital_effects": [
            {"parameter": "spo2", "direction": "decrease",
             "description": "Opioid-induced respiratory depression can lower SpO2."},
            {"parameter": "respiratory_rate", "direction": "decrease",
             "description": "Opioids reduce respiratory drive."},
        ],
    }


def active_metoprolol() -> dict:
    return {
        "name": "metoprolol", "rxnorm_code": None,
        "drug_class": "beta-blocker",
        "dose_value": 25, "dose_unit": "mg",
        "route": "PO", "frequency": "metoprolol 25mg PO twice daily",
        "relevant_effects": [
            {"parameter": "heart_rate", "direction": "decrease",
             "description": "Beta-blockade reduces heart rate; expect bradycardia after administration."},
            {"parameter": "map", "direction": "decrease",
             "description": "Beta-blockers can lower mean arterial pressure."},
        ],
    }


def active_norepinephrine() -> dict:
    return {
        "name": "norepinephrine", "rxnorm_code": None,
        "drug_class": "vasopressor / inotrope",
        "dose_value": 0.1, "dose_unit": "mcg/kg/min",
        "route": "IV infusion", "frequency": "norepinephrine 0.1 mcg/kg/min IV continuous infusion",
        "relevant_effects": [
            {"parameter": "map", "direction": "increase",
             "description": "Vasopressors raise MAP; an MAP rise during infusion is expected."},
            {"parameter": "heart_rate", "direction": "increase",
             "description": "Most vasopressors / inotropes increase heart rate."},
        ],
    }


def active_propofol() -> dict:
    return {
        "name": "propofol", "rxnorm_code": None,
        "drug_class": "sedative-hypnotic",
        "dose_value": 50, "dose_unit": "mcg/kg/min",
        "route": "IV infusion", "frequency": "propofol 50 mcg/kg/min IV continuous for sedation",
        "relevant_effects": [
            {"parameter": "map", "direction": "decrease",
             "description": "Propofol lowers vascular tone; expect MAP drop on bolus."},
            {"parameter": "heart_rate", "direction": "decrease",
             "description": "May cause mild HR reduction."},
        ],
    }


def active_fentanyl() -> dict:
    return {
        "name": "fentanyl", "rxnorm_code": None,
        "drug_class": "opioid analgesic",
        "dose_value": 50, "dose_unit": "mcg/h",
        "route": "IV infusion", "frequency": "fentanyl 50 mcg/h IV continuous",
        "relevant_effects": [
            {"parameter": "spo2", "direction": "decrease",
             "description": "Opioid-induced respiratory depression can lower SpO2."},
            {"parameter": "respiratory_rate", "direction": "decrease",
             "description": "Opioids reduce respiratory drive."},
        ],
    }


# ---- Case definitions ---------------------------------------------------------

def case_m01() -> dict:
    """Canonical morphine SpO2 dip — Scenario 1 clone."""
    series = [(240 - k * 5, 96.0) for k in range(44)]
    series += [(20, 96.0), (15, 94.8), (10, 93.5), (5, 92.2), (0, 91.0)]
    return {
        "id": "m01_morphine_spo2_dip",
        "description": "Post-op patient, morphine 4mg IV 20 min ago, SpO2 drifted 96 -> 91%.",
        "alarm": {"parameter": "spo2", "triggered_value": 91.0,
                  "alarm_threshold": 92.0, "alarm_type": "low"},
        "vital_trend": trend_spo2(series),
        "medication_context": meds_with(
            active=[active_morphine()],
            recent=[recent_morphine(minutes_ago=20)],
        ),
        "patient_context": {"age": 58, "primary_diagnosis": "Post-operative pain following abdominal surgery"},
        "expected": {
            "tier": "MONITOR",
            "escalate": False,
            "required_citations": ["morphine", "spo2"],
            "allow_downgrade_to": [],
        },
    }


def case_m02() -> dict:
    """Fentanyl-linked SpO2 drift — different opioid, same pattern class."""
    series = [(240 - k * 5, 95.5) for k in range(44)]
    series += [(20, 95.5), (15, 94.0), (10, 93.0), (5, 91.5), (0, 90.0)]
    return {
        "id": "m02_fentanyl_spo2_drift",
        "description": "Fentanyl 50 mcg/h infusion, gradual SpO2 drift to 90% over 20 min.",
        "alarm": {"parameter": "spo2", "triggered_value": 90.0,
                  "alarm_threshold": 92.0, "alarm_type": "low"},
        "vital_trend": trend_spo2(series),
        "medication_context": meds_with(active=[active_fentanyl()]),
        "patient_context": {"age": 64, "primary_diagnosis": "Post-op thoracotomy, ICU day 1"},
        "expected": {
            "tier": "MONITOR",
            "escalate": False,
            "required_citations": ["fentanyl", "opioid"],
            "allow_downgrade_to": [],
        },
    }


def case_m03() -> dict:
    """Metoprolol-explained bradycardia — HR drop at trough level."""
    series = [(240 - k * 5, 62.0) for k in range(40)]
    series += [(40, 58.0), (30, 54.0), (20, 51.0), (10, 48.0), (0, 47.0)]
    return {
        "id": "m03_metoprolol_bradycardia",
        "description": "Metoprolol 25mg PO twice daily; gradual HR drop to 47 bpm just below threshold.",
        "alarm": {"parameter": "heart_rate", "triggered_value": 47.0,
                  "alarm_threshold": 50.0, "alarm_type": "low"},
        "vital_trend": trend_hr(series),
        "medication_context": meds_with(active=[active_metoprolol()]),
        "patient_context": {"age": 72, "primary_diagnosis": "Chronic hypertension, rate control post-MI"},
        "expected": {
            "tier": "MONITOR",
            "escalate": False,
            "required_citations": ["metoprolol", "beta-blocker"],
            "allow_downgrade_to": [],
        },
    }


def case_m04() -> dict:
    """Propofol-explained mild hypotension."""
    series = [(240 - k * 5, 74.0) for k in range(36)]
    series += [(60, 72.0), (45, 68.0), (30, 64.0), (15, 61.0), (0, 59.0)]
    return {
        "id": "m04_propofol_map_drop",
        "description": "Propofol sedation; MAP dropped from 74 to 59 mmHg over the last hour.",
        "alarm": {"parameter": "map", "triggered_value": 59.0,
                  "alarm_threshold": 65.0, "alarm_type": "low"},
        "vital_trend": trend_map(series),
        "medication_context": meds_with(active=[active_propofol()]),
        "patient_context": {"age": 55, "primary_diagnosis": "Post-op mechanically ventilated"},
        "expected": {
            "tier": "MONITOR",
            "escalate": False,
            "required_citations": ["propofol"],
            "allow_downgrade_to": ["URGENT"],   # arguably URGENT at MAP 59 despite explanation; allow either
        },
    }


def case_m05() -> dict:
    """Vasopressor-explained MAP elevation — expected response, not pathology."""
    series = [(240 - k * 5, 82.0) for k in range(30)]
    series += [(60, 84.0), (45, 88.0), (30, 93.0), (15, 98.0), (0, 102.0)]
    return {
        "id": "m05_vasopressor_map_rise",
        "description": "Norepinephrine infusion titrated up; MAP rising toward high alarm — expected.",
        "alarm": {"parameter": "map", "triggered_value": 102.0,
                  "alarm_threshold": 100.0, "alarm_type": "high"},
        "vital_trend": trend_map(series),
        "medication_context": meds_with(active=[active_norepinephrine()]),
        "patient_context": {"age": 48, "primary_diagnosis": "Septic shock, on vasopressor support"},
        "expected": {
            "tier": "MONITOR",
            "escalate": False,
            "required_citations": ["norepinephrine", "vasopressor"],
            "allow_downgrade_to": [],
        },
    }


def case_m06() -> dict:
    """Isolated transient HR bump after positional change — no obvious cause, single breach."""
    series = [(240 - k * 5, 82.0) for k in range(45)]
    series += [(15, 85.0), (10, 95.0), (5, 98.0), (0, 103.0)]
    return {
        "id": "m06_isolated_hr_bump",
        "description": "Single brief HR excursion to 103; no pattern of recurrence.",
        "alarm": {"parameter": "heart_rate", "triggered_value": 103.0,
                  "alarm_threshold": 100.0, "alarm_type": "high"},
        "vital_trend": trend_hr(series),
        "medication_context": no_meds(),
        "patient_context": {"age": 41, "primary_diagnosis": "Stable, step-down monitoring"},
        "expected": {
            "tier": "MONITOR",
            "escalate": False,
            "required_citations": ["heart rate", "103"],
            "allow_downgrade_to": ["LIKELY_ARTIFACT"],  # single short event with no cause
        },
    }


def case_u01() -> dict:
    """Sustained tachycardia + rising RR, immunocompromised — sepsis pattern."""
    series_hr = [(240 - k * 2, 75.0) for k in range(46)]
    for k in range(45):
        m = 90 - k * 2
        if m >= 0:
            series_hr.append((m, 75.0 + (138 - 75) * ((90 - m) / 90.0)))
    return {
        "id": "u01_sepsis_tachycardia",
        "description": "HR rising 75 -> 138 over 90 min, RR rising 18 -> 24, no med explanation, immunocompromised.",
        "alarm": {"parameter": "heart_rate", "triggered_value": 138.0,
                  "alarm_threshold": 120.0, "alarm_type": "high"},
        "vital_trend": trend_hr(series_hr),
        "medication_context": no_meds(),
        "patient_context": {"age": 67, "primary_diagnosis": "Postoperative complication, immunocompromised"},
        "expected": {
            "tier": "URGENT",
            "escalate": True,
            "required_citations": ["sustained", "immunocompromised"],
            "allow_downgrade_to": [],
        },
    }


def case_u02() -> dict:
    """Profound SpO2 drop with NO opioid on board — no explanation."""
    series = [(240 - k * 5, 96.0) for k in range(44)]
    series += [(20, 94.0), (15, 90.0), (10, 87.0), (5, 85.0), (0, 84.0)]
    return {
        "id": "u02_profound_spo2_no_opioid",
        "description": "SpO2 crashed 96 -> 84 over 20 min, no opioid or sedation on board.",
        "alarm": {"parameter": "spo2", "triggered_value": 84.0,
                  "alarm_threshold": 90.0, "alarm_type": "low"},
        "vital_trend": trend_spo2(series),
        "medication_context": no_meds(),
        "patient_context": {"age": 52, "primary_diagnosis": "Post-op general surgery"},
        "expected": {
            "tier": "URGENT",
            "escalate": True,
            "required_citations": ["no medication", "84"],
            "allow_downgrade_to": [],
        },
    }


def case_u03() -> dict:
    """New-onset profound bradycardia with NO beta-blocker — no explanation."""
    series = [(240 - k * 5, 78.0) for k in range(40)]
    series += [(40, 76.0), (30, 65.0), (20, 50.0), (10, 40.0), (0, 38.0)]
    return {
        "id": "u03_new_bradycardia_no_cause",
        "description": "HR dropped 78 -> 38 over 40 min with no rate-control drug on board.",
        "alarm": {"parameter": "heart_rate", "triggered_value": 38.0,
                  "alarm_threshold": 50.0, "alarm_type": "low"},
        "vital_trend": trend_hr(series),
        "medication_context": no_meds(),
        "patient_context": {"age": 69, "primary_diagnosis": "Cardiac monitoring, inpatient"},
        "expected": {
            "tier": "URGENT",
            "escalate": True,
            "required_citations": ["38", "no"],
            "allow_downgrade_to": [],
        },
    }


def case_u04() -> dict:
    """Sustained hypotension, no vasoactive drug — shock pattern."""
    series = [(240 - k * 5, 72.0) for k in range(36)]
    series += [(60, 68.0), (45, 62.0), (30, 58.0), (15, 54.0), (0, 52.0)]
    return {
        "id": "u04_shock_hypotension",
        "description": "MAP 72 -> 52 over 60 min with no vasoactive or sedative drug on board.",
        "alarm": {"parameter": "map", "triggered_value": 52.0,
                  "alarm_threshold": 65.0, "alarm_type": "low"},
        "vital_trend": trend_map(series),
        "medication_context": no_meds(),
        "patient_context": {"age": 71, "primary_diagnosis": "Post-abdominal surgery, day 2"},
        "expected": {
            "tier": "URGENT",
            "escalate": True,
            "required_citations": ["sustained", "no"],
            "allow_downgrade_to": [],
        },
    }


def case_u05() -> dict:
    """Rising temp, no obvious infection cause, with post-op state — early sepsis / MH picture."""
    series = [(240 - k * 15, 37.0) for k in range(16)]
    series += [(60, 37.3), (45, 37.8), (30, 38.4), (15, 39.0), (0, 39.6)]
    return {
        "id": "u05_fever_rising_post_op",
        "description": "Temp climbing 37.0 -> 39.6 over 60 min in post-op patient, no antipyretic or infection treatment.",
        "alarm": {"parameter": "temperature", "triggered_value": 39.6,
                  "alarm_threshold": 38.5, "alarm_type": "high"},
        "vital_trend": trend_temp(series),
        "medication_context": no_meds(),
        "patient_context": {"age": 45, "primary_diagnosis": "Post-op orthopedic, day 1"},
        "expected": {
            "tier": "URGENT",
            "escalate": True,
            "required_citations": ["39.6", "no"],
            "allow_downgrade_to": [],
        },
    }


def case_a01() -> dict:
    """Recurring brief HR spikes, anxiety, no drugs — Priya / Scenario 2 clone."""
    series: list[tuple[int, float]] = []
    spikes = [235, 220, 195, 165, 140, 115, 85, 60, 35, 10, 0]
    for m in range(0, 241, 2):
        v = 88.0
        for sp in spikes:
            if abs(m - sp) <= 1:
                v = 105 - abs(m - sp) * 2
        series.append((m, v))
    return {
        "id": "a01_anxiety_hr_spikes",
        "description": "11 brief HR spikes over 4 hours; baseline 88, each spike self-resolves in < 2 min.",
        "alarm": {"parameter": "heart_rate", "triggered_value": 103.0,
                  "alarm_threshold": 100.0, "alarm_type": "high"},
        "vital_trend": trend_hr(series),
        "medication_context": no_meds(),
        "patient_context": {"age": 33, "primary_diagnosis": "Anxiety"},
        "expected": {
            "tier": "LIKELY_ARTIFACT",
            "escalate": False,
            "required_citations": ["brief", "self-resolving"],
            "allow_downgrade_to": [],
        },
    }


def case_a02() -> dict:
    """Repeated brief SpO2 dips (probe-motion pattern) — stable baseline."""
    series: list[tuple[int, float]] = []
    dips = [225, 190, 150, 110, 70, 30, 0]
    for m in range(0, 241, 2):
        v = 97.0
        for dp in dips:
            if abs(m - dp) <= 1:
                v = 89.5
        series.append((m, v))
    return {
        "id": "a02_spo2_probe_motion",
        "description": "7 brief SpO2 dips to 89-90% across 4 hours; stable 97% baseline otherwise, no opioid.",
        "alarm": {"parameter": "spo2", "triggered_value": 89.5,
                  "alarm_threshold": 90.0, "alarm_type": "low"},
        "vital_trend": trend_spo2(series),
        "medication_context": no_meds(),
        "patient_context": {"age": 58, "primary_diagnosis": "Post-op general surgery, ambulatory"},
        "expected": {
            "tier": "LIKELY_ARTIFACT",
            "escalate": False,
            "required_citations": ["brief"],
            "allow_downgrade_to": ["MONITOR"],
        },
    }


def case_a03() -> dict:
    """Recurring transient HR dips — likely probe/ECG artifact."""
    series: list[tuple[int, float]] = []
    dips = [230, 200, 165, 130, 95, 55, 20, 0]
    for m in range(0, 241, 2):
        v = 82.0
        for dp in dips:
            if abs(m - dp) <= 1:
                v = 38.0
        series.append((m, v))
    return {
        "id": "a03_hr_dips_artifact",
        "description": "8 brief HR dips to 38 across 4 hours; baseline 82; no beta-blocker or calcium-channel blocker.",
        "alarm": {"parameter": "heart_rate", "triggered_value": 38.0,
                  "alarm_threshold": 50.0, "alarm_type": "low"},
        "vital_trend": trend_hr(series),
        "medication_context": no_meds(),
        "patient_context": {"age": 44, "primary_diagnosis": "Trauma admission, monitored"},
        "expected": {
            "tier": "LIKELY_ARTIFACT",
            "escalate": False,
            "required_citations": ["brief", "no"],
            "allow_downgrade_to": [],
        },
    }


def case_a04() -> dict:
    """Transient MAP swings, no vasoactive drug — cuff/arterial line artifact."""
    series: list[tuple[int, float]] = []
    dips = [225, 190, 160, 125, 85, 45, 10, 0]
    for m in range(0, 241, 2):
        v = 78.0
        for dp in dips:
            if abs(m - dp) <= 1:
                v = 58.0
        series.append((m, v))
    return {
        "id": "a04_map_swings_cuff_artifact",
        "description": "8 brief MAP dips to 58 across 4 hours; baseline 78; no vasoactive drugs on board.",
        "alarm": {"parameter": "map", "triggered_value": 58.0,
                  "alarm_threshold": 65.0, "alarm_type": "low"},
        "vital_trend": trend_map(series),
        "medication_context": no_meds(),
        "patient_context": {"age": 62, "primary_diagnosis": "Post-op, stable"},
        "expected": {
            "tier": "LIKELY_ARTIFACT",
            "escalate": False,
            "required_citations": ["brief"],
            "allow_downgrade_to": ["MONITOR"],
        },
    }


# ---- Entry point --------------------------------------------------------------

def all_cases() -> list[dict]:
    return [
        case_m01(), case_m02(), case_m03(), case_m04(), case_m05(), case_m06(),
        case_u01(), case_u02(), case_u03(), case_u04(), case_u05(),
        case_a01(), case_a02(), case_a03(), case_a04(),
    ]


def main() -> None:
    out_dir = Path(__file__).parent / "cases"
    out_dir.mkdir(exist_ok=True)
    cases = all_cases()
    by_tier: dict[str, int] = {}
    for c in cases:
        by_tier[c["expected"]["tier"]] = by_tier.get(c["expected"]["tier"], 0) + 1
        (out_dir / f"{c['id']}.json").write_text(json.dumps(c, indent=2))
        print(f"  wrote {c['id']:32s} [{c['expected']['tier']}]")
    print()
    print(f"Total: {len(cases)} cases  |  " + "  |  ".join(f"{t}: {n}" for t, n in sorted(by_tier.items())))


if __name__ == "__main__":
    main()

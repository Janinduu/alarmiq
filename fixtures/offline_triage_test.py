"""Offline triage test — exercises the full reasoning path without Po.

Loads one of the scenario bundles from `fixtures/`, extracts the vitals and
medications that Tools 1 & 2 would have built from live FHIR, and calls the
same `reasoning.llm_client.generate_structured` + triage prompt that Tool 3
uses in production.

This proves the LLM + prompt + schema work end-to-end, independently of Po's
agent layer. Run whenever Po is quota-throttled or we want to iterate on the
prompt without burning chat context.

    python fixtures/offline_triage_test.py scenario_1
    python fixtures/offline_triage_test.py scenario_2
    python fixtures/offline_triage_test.py scenario_3
"""

from __future__ import annotations

import asyncio
import json
import statistics
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from loinc_map import resolve as resolve_vital
from medication_effects import lookup as lookup_med
from reasoning.llm_client import GEMINI_MODEL, generate_structured
from reasoning.prompts import (
    TRIAGE_RESPONSE_SCHEMA,
    TRIAGE_SYSTEM_PROMPT,
    build_triage_user_prompt,
)
from tools.triage_alarm_tool import _compute_alarm_recurrence


# Each scenario: (bundle filename, alarm parameters to triage, patient context)
SCENARIOS = {
    "scenario_1": {
        "bundle": "scenario_1_morphine.json",
        "alarm": {
            "alarm_id": "alm-s1-001",
            "parameter": "spo2",
            "triggered_value": 91.0,
            "alarm_threshold": 92.0,
            "alarm_type": "low",
        },
        "patient_context": {"age": 58, "primary_diagnosis": "Post-operative pain following abdominal surgery"},
        "expected_tier": "MONITOR",
        "label": "Morphine-linked SpO2 dip",
    },
    "scenario_2": {
        "bundle": "scenario_2_nuisance.json",
        "alarm": {
            "alarm_id": "alm-s2-001",
            "parameter": "heart_rate",
            "triggered_value": 103.0,
            "alarm_threshold": 100.0,
            "alarm_type": "high",
        },
        "patient_context": {"age": 33, "primary_diagnosis": "Anxiety"},
        "expected_tier": "LIKELY_ARTIFACT",
        "label": "Recurring nuisance HR alarm",
    },
    "scenario_3": {
        "bundle": "scenario_3_emergency.json",
        "alarm": {
            "alarm_id": "alm-s3-001",
            "parameter": "heart_rate",
            "triggered_value": 138.0,
            "alarm_threshold": 120.0,
            "alarm_type": "high",
        },
        "patient_context": {"age": 67, "primary_diagnosis": "Postoperative complication, immunocompromised"},
        "expected_tier": "URGENT",
        "label": "Sustained tachycardia + rising RR (possible sepsis)",
    },
}


def _trend_label(values: list[float]) -> str:
    if len(values) < 4:
        return "stable"
    head = statistics.mean(values[: max(2, len(values) // 4)])
    tail = statistics.mean(values[-max(2, len(values) // 4):])
    delta = tail - head
    rel = abs(delta) / head if head else 0
    if rel < 0.03:
        return "stable"
    if rel < 0.10:
        return "rising" if delta > 0 else "falling"
    return "rising" if delta > 0 else "falling"


def extract_vital_trend_from_bundle(bundle: dict, parameter: str) -> dict:
    vital = resolve_vital(parameter)
    obs = []
    for e in bundle.get("entry", []):
        r = e.get("resource", {})
        if r.get("resourceType") != "Observation":
            continue
        codes = [c.get("code") for c in r.get("code", {}).get("coding", [])]
        if vital.loinc not in codes:
            continue
        when = r.get("effectiveDateTime")
        val = r.get("valueQuantity", {}).get("value")
        if when and val is not None:
            obs.append((when, float(val)))
    obs.sort()
    values = [v for _, v in obs]
    if not values:
        return {"parameter": vital.key, "observation_count": 0, "observations": [], "summary": None}

    summary = {
        "mean": round(statistics.mean(values), 2),
        "min": round(min(values), 2),
        "max": round(max(values), 2),
        "first": round(values[0], 2),
        "latest": round(values[-1], 2),
        "trend": _trend_label(values),
        "alarm_breach_count": sum(
            1 for v in values
            if (vital.safety_floor is not None and v < vital.safety_floor)
            or (vital.safety_ceiling is not None and v > vital.safety_ceiling)
        ),
        "earliest_timestamp": obs[0][0],
        "latest_timestamp": obs[-1][0],
    }
    return {
        "parameter": vital.key,
        "loinc": vital.loinc,
        "display": vital.display,
        "unit": vital.unit,
        "lookback_hours": 4,
        "observation_count": len(values),
        "observations": [{"timestamp": t, "value": round(v, 2), "status": "final"} for t, v in obs],
        "summary": summary,
    }


def extract_medication_context_from_bundle(bundle: dict) -> dict:
    active, recent = [], []
    now = datetime.now(timezone.utc)
    for e in bundle.get("entry", []):
        r = e.get("resource", {})
        rt = r.get("resourceType")
        if rt not in ("MedicationRequest", "MedicationAdministration"):
            continue
        mcc = r.get("medicationCodeableConcept", {})
        display = mcc.get("text") or (mcc.get("coding") or [{}])[0].get("display")
        rxnorm = next((c["code"] for c in mcc.get("coding", []) if "rxnorm" in (c.get("system") or "").lower()), None)
        profile = lookup_med(rxnorm, display)
        drug_class = profile.drug_class if profile else None
        effects = (
            [{"parameter": e.parameter, "direction": e.direction, "description": e.description} for e in profile.effects]
            if profile else []
        )
        if rt == "MedicationRequest":
            dose_val, dose_unit = None, None
            for di in r.get("dosageInstruction") or []:
                for dr in di.get("doseAndRate") or []:
                    dq = dr.get("doseQuantity")
                    if dq:
                        dose_val, dose_unit = dq.get("value"), dq.get("unit")
            active.append({
                "name": display,
                "rxnorm_code": rxnorm,
                "drug_class": drug_class,
                "dose_value": dose_val,
                "dose_unit": dose_unit,
                "route": "IV",
                "frequency": "every 4 hours as needed for pain",
                "relevant_effects": effects,
            })
        else:
            when = r.get("effectiveDateTime")
            dq = (r.get("dosage") or {}).get("dose") or {}
            minutes_ago = None
            try:
                w = datetime.fromisoformat(when.replace("Z", "+00:00"))
                minutes_ago = max(0, int((now - w).total_seconds() // 60))
            except Exception:
                pass
            recent.append({
                "medication": display,
                "rxnorm_code": rxnorm,
                "drug_class": drug_class,
                "administered_at": when,
                "minutes_ago": minutes_ago,
                "dose_value": dq.get("value"),
                "dose_unit": dq.get("unit"),
                "known_vital_effects": effects,
            })
    return {
        "patient_id": "offline-test",
        "lookback_hours": 6,
        "active_medications_count": len(active),
        "active_medications": active,
        "recent_administrations_count": len(recent),
        "recent_administrations": recent,
    }


async def run_scenario(key: str) -> None:
    spec = SCENARIOS[key]
    bundle_path = Path(__file__).parent / spec["bundle"]
    bundle = json.loads(bundle_path.read_text())

    vital_trend = extract_vital_trend_from_bundle(bundle, spec["alarm"]["parameter"])
    med_context = extract_medication_context_from_bundle(bundle)

    alarm = dict(spec["alarm"])
    alarm["triggered_at"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")

    alarm_recurrence = _compute_alarm_recurrence(
        vital_trend.get("observations") or [],
        alarm["alarm_threshold"],
        alarm["alarm_type"],
    )

    user_prompt = build_triage_user_prompt(
        alarm_event=alarm,
        vital_trend=vital_trend,
        medication_context=med_context,
        patient_context=spec["patient_context"],
        alarm_recurrence=alarm_recurrence,
    )

    print("=" * 80)
    print(f"SCENARIO: {key}  —  {spec['label']}")
    print(f"Expected tier: {spec['expected_tier']}")
    print(f"Model: {GEMINI_MODEL}")
    print(f"Prompt tokens (approx char/4): ~{(len(TRIAGE_SYSTEM_PROMPT) + len(user_prompt)) // 4}")
    print("-" * 80)

    result = await generate_structured(
        system_prompt=TRIAGE_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        schema=TRIAGE_RESPONSE_SCHEMA,
        temperature=0.1,
        max_output_tokens=1500,
    )

    mark = "OK" if result['urgency_tier'] == spec['expected_tier'] else f"XX (expected {spec['expected_tier']})"
    print(f"urgency_tier        : {result['urgency_tier']}  [{mark}]")
    print(f"confidence          : {result.get('confidence')}")
    print(f"rationale           : {result['rationale']}")
    print(f"interpretation      : {result['interpretation']}")
    print(f"baseline_context    : {result['baseline_context']}")
    print(f"medication_link     : {result['medication_link']}")
    print(f"recommended_action  : {result['recommended_action']}")
    print(f"escalate_to_physician: {result['escalate_to_physician']}")
    print(f"reassess_in_minutes : {result['reassess_in_minutes']}")
    print(f"contributing_factors: {result['contributing_factors']}")
    print()


async def main() -> None:
    target = sys.argv[1] if len(sys.argv) > 1 else None
    if target == "all":
        for k in SCENARIOS:
            await run_scenario(k)
    elif target in SCENARIOS:
        await run_scenario(target)
    else:
        print("Usage: python fixtures/offline_triage_test.py [scenario_1|scenario_2|scenario_3|all]")
        print("Available scenarios:", list(SCENARIOS.keys()))


if __name__ == "__main__":
    asyncio.run(main())

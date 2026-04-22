"""Generate three FHIR transaction Bundles for AlarmIQ demo scenarios.

Run before recording the demo so timestamps are anchored to "now". Output JSONs
are uploaded via Po: Patient Data -> Import -> Upload a FHIR Bundle.

    python fixtures/generate_bundles.py

Three scenarios:
1. scenario_1_morphine.json    - Post-op patient, opioid-induced SpO2 dip (MONITOR)
2. scenario_2_nuisance.json    - Anxious patient, recurring nuisance HR alarm (LIKELY_ARTIFACT)
3. scenario_3_emergency.json   - Sustained tachycardia + rising RR (URGENT — possible sepsis)

The bundles use POST entries with `urn:uuid:` cross-references so the Po FHIR
server assigns final IDs at import time. Patients are tagged with a stable
identifier (`AlarmIQ-S1`, `AlarmIQ-S2`, `AlarmIQ-S3`) so we can locate them by
search after upload.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

# ---- LOINC codes for the vitals we use ---------------------------------------
LOINC = {
    "spo2": ("2708-6", "Oxygen saturation in Arterial blood", "%"),
    "hr":   ("8867-4", "Heart rate", "/min"),
    "rr":   ("9279-1", "Respiratory rate", "/min"),
    "temp": ("8310-5", "Body temperature", "Cel"),
    "map":  ("8478-0", "Mean blood pressure", "mm[Hg]"),
}


def _now() -> datetime:
    # Anchor in UTC; fractional seconds dropped for cleanliness.
    return datetime.now(timezone.utc).replace(microsecond=0)


def _iso(dt: datetime) -> str:
    return dt.isoformat().replace("+00:00", "Z")


def _urn() -> str:
    return f"urn:uuid:{uuid.uuid4()}"


# ---- Resource builders -------------------------------------------------------

def patient_resource(
    *,
    identifier_value: str,
    given: str,
    family: str,
    gender: str,
    birth_date: str,
) -> dict:
    return {
        "resourceType": "Patient",
        "identifier": [{
            "system": "https://alarmiq.dev/patient-id",
            "value": identifier_value,
        }],
        "name": [{"use": "official", "family": family, "given": [given]}],
        "gender": gender,
        "birthDate": birth_date,
    }


def encounter_resource(*, patient_urn: str, started: datetime) -> dict:
    return {
        "resourceType": "Encounter",
        "status": "in-progress",
        "class": {
            "system": "http://terminology.hl7.org/CodeSystem/v3-ActCode",
            "code": "ACUTE",
            "display": "inpatient acute",
        },
        "subject": {"reference": patient_urn},
        "period": {"start": _iso(started)},
        "serviceType": {"text": "ICU"},
    }


def condition_resource(*, patient_urn: str, code: str, display: str, onset: datetime) -> dict:
    return {
        "resourceType": "Condition",
        "clinicalStatus": {
            "coding": [{
                "system": "http://terminology.hl7.org/CodeSystem/condition-clinical",
                "code": "active",
            }]
        },
        "code": {
            "coding": [{"system": "http://snomed.info/sct", "code": code, "display": display}],
            "text": display,
        },
        "subject": {"reference": patient_urn},
        "onsetDateTime": _iso(onset),
    }


def observation_resource(
    *,
    patient_urn: str,
    encounter_urn: str,
    vital_key: str,
    value: float,
    when: datetime,
) -> dict:
    code, display, unit = LOINC[vital_key]
    return {
        "resourceType": "Observation",
        "status": "final",
        "category": [{
            "coding": [{
                "system": "http://terminology.hl7.org/CodeSystem/observation-category",
                "code": "vital-signs",
                "display": "Vital Signs",
            }],
        }],
        "code": {
            "coding": [{"system": "http://loinc.org", "code": code, "display": display}],
            "text": display,
        },
        "subject": {"reference": patient_urn},
        "encounter": {"reference": encounter_urn},
        "effectiveDateTime": _iso(when),
        "valueQuantity": {
            "value": round(value, 1),
            "unit": unit,
            "system": "http://unitsofmeasure.org",
            "code": unit,
        },
    }


def medication_request_resource(
    *,
    patient_urn: str,
    encounter_urn: str,
    rxnorm_code: str,
    display: str,
    dose_value: float,
    dose_unit: str,
    route_code: str,
    route_display: str,
    frequency_text: str,
    authored_on: datetime,
) -> dict:
    return {
        "resourceType": "MedicationRequest",
        "status": "active",
        "intent": "order",
        "medicationCodeableConcept": {
            "coding": [{
                "system": "http://www.nlm.nih.gov/research/umls/rxnorm",
                "code": rxnorm_code,
                "display": display,
            }],
            "text": display,
        },
        "subject": {"reference": patient_urn},
        "encounter": {"reference": encounter_urn},
        "authoredOn": _iso(authored_on),
        "dosageInstruction": [{
            "text": f"{display} {dose_value}{dose_unit} {route_display} — {frequency_text}",
            "route": {
                "coding": [{
                    "system": "http://snomed.info/sct",
                    "code": route_code,
                    "display": route_display,
                }],
            },
            "doseAndRate": [{
                "doseQuantity": {
                    "value": dose_value,
                    "unit": dose_unit,
                    "system": "http://unitsofmeasure.org",
                    "code": dose_unit,
                },
            }],
        }],
    }


def medication_administration_resource(
    *,
    patient_urn: str,
    encounter_urn: str,
    medication_request_urn: str,
    rxnorm_code: str,
    display: str,
    dose_value: float,
    dose_unit: str,
    when: datetime,
) -> dict:
    return {
        "resourceType": "MedicationAdministration",
        "status": "completed",
        "medicationCodeableConcept": {
            "coding": [{
                "system": "http://www.nlm.nih.gov/research/umls/rxnorm",
                "code": rxnorm_code,
                "display": display,
            }],
            "text": display,
        },
        "subject": {"reference": patient_urn},
        "context": {"reference": encounter_urn},
        "request": {"reference": medication_request_urn},
        "effectiveDateTime": _iso(when),
        "dosage": {
            "dose": {
                "value": dose_value,
                "unit": dose_unit,
                "system": "http://unitsofmeasure.org",
                "code": dose_unit,
            },
        },
    }


def bundle(entries: list[dict]) -> dict:
    return {
        "resourceType": "Bundle",
        "type": "transaction",
        "entry": [
            {
                "fullUrl": e["fullUrl"],
                "resource": e["resource"],
                "request": {"method": "POST", "url": e["resource"]["resourceType"]},
            }
            for e in entries
        ],
    }


def add_entry(entries: list[dict], resource: dict) -> str:
    """Append a resource as a transaction entry and return its urn:uuid: ref."""
    full_url = _urn()
    entries.append({"fullUrl": full_url, "resource": resource})
    return full_url


# ---- Scenario builders -------------------------------------------------------

@dataclass
class TimeSeries:
    """Generate a vital trend with optional segment overrides.

    Default produces a flat baseline; pass `segments=[(start_min, end_min, fn)]` to
    override a slice. `start_min`/`end_min` are minutes BEFORE `now` (positive ints),
    so segment `(60, 30)` means "from -60 min to -30 min". `fn(t_min, baseline)` returns
    the value at minute t (0..duration_min, where 0 is the start of the window).
    """

    baseline: float
    duration_min: int = 240
    interval_min: int = 5

    def points(self, *, now: datetime, segments: list[tuple] | None = None) -> list[tuple[datetime, float]]:
        out: list[tuple[datetime, float]] = []
        for offset in range(0, self.duration_min + 1, self.interval_min):
            # offset 0 = oldest; offset = duration_min = "now"
            when = now - timedelta(minutes=self.duration_min - offset)
            min_before_now = self.duration_min - offset
            value = self.baseline
            if segments:
                for (seg_start, seg_end, fn) in segments:
                    if seg_end <= min_before_now <= seg_start:
                        value = fn(min_before_now, self.baseline)
                        break
            out.append((when, value))
        return out


def build_scenario_1_morphine(now: datetime) -> dict:
    """Post-op patient, morphine 4mg IV 20 min ago, SpO2 drifting down."""
    entries: list[dict] = []

    pat = add_entry(entries, patient_resource(
        identifier_value="AlarmIQ-S1",
        given="Marcus", family="Reeves",
        gender="male", birth_date="1968-03-14",
    ))
    enc = add_entry(entries, encounter_resource(patient_urn=pat, started=now - timedelta(hours=18)))
    add_entry(entries, condition_resource(
        patient_urn=pat, code="386661006",
        display="Post-operative pain following abdominal surgery",
        onset=now - timedelta(hours=18),
    ))

    # SpO2: stable 96 +/- 1 for 220 min, then linear drop 96 -> 91 over last 20 min.
    def spo2_drop(t_min, baseline):
        # t_min counts down to now; at t=20 -> baseline; at t=0 -> 91
        return round(91 + (baseline - 91) * (t_min / 20.0), 1)

    spo2_series = TimeSeries(baseline=96.0).points(
        now=now,
        segments=[(20, 0, spo2_drop)],
    )
    for when, val in spo2_series:
        add_entry(entries, observation_resource(
            patient_urn=pat, encounter_urn=enc,
            vital_key="spo2", value=val, when=when,
        ))

    # HR: stable 78 +/- 2
    for when, val in TimeSeries(baseline=78.0, interval_min=15).points(now=now):
        add_entry(entries, observation_resource(
            patient_urn=pat, encounter_urn=enc,
            vital_key="hr", value=val, when=when,
        ))

    # RR: stable 14
    for when, val in TimeSeries(baseline=14.0, interval_min=15).points(now=now):
        add_entry(entries, observation_resource(
            patient_urn=pat, encounter_urn=enc,
            vital_key="rr", value=val, when=when,
        ))

    # Morphine 4mg IV ordered, administered 20 min before "now"
    morphine_req = add_entry(entries, medication_request_resource(
        patient_urn=pat, encounter_urn=enc,
        rxnorm_code="894378", display="morphine sulfate",
        dose_value=4, dose_unit="mg",
        route_code="47625008", route_display="Intravenous",
        frequency_text="every 4 hours as needed for pain",
        authored_on=now - timedelta(hours=4),
    ))
    add_entry(entries, medication_administration_resource(
        patient_urn=pat, encounter_urn=enc, medication_request_urn=morphine_req,
        rxnorm_code="894378", display="morphine sulfate",
        dose_value=4, dose_unit="mg",
        when=now - timedelta(minutes=20),
    ))

    return bundle(entries)


def build_scenario_2_nuisance(now: datetime) -> dict:
    """Anxious patient with 11 brief HR>100 episodes in 4h, currently 103 bpm."""
    entries: list[dict] = []

    pat = add_entry(entries, patient_resource(
        identifier_value="AlarmIQ-S2",
        given="Priya", family="Anand",
        gender="female", birth_date="1992-08-22",
    ))
    enc = add_entry(entries, encounter_resource(patient_urn=pat, started=now - timedelta(hours=12)))
    add_entry(entries, condition_resource(
        patient_urn=pat, code="48694002",
        display="Anxiety", onset=now - timedelta(days=2),
    ))

    # HR: baseline 88, with 11 transient spikes to ~104-108 spread over 4 hours.
    # The current reading (now) is one such spike (103 bpm).
    spike_minutes_before_now = [10, 35, 60, 85, 115, 140, 165, 195, 220, 235, 0]
    hr_points: list[tuple[datetime, float]] = []
    # Sample every 2 minutes for density
    for offset in range(0, 241, 2):
        min_before_now = 240 - offset
        when = now - timedelta(minutes=min_before_now)
        val = 88.0
        # Spike if within 1 min of any spike center
        for sp in spike_minutes_before_now:
            if abs(min_before_now - sp) <= 1:
                # Roughly 103-108 at the center
                val = 105 - abs(min_before_now - sp) * 2
                break
        hr_points.append((when, val))
    for when, val in hr_points:
        add_entry(entries, observation_resource(
            patient_urn=pat, encounter_urn=enc,
            vital_key="hr", value=val, when=when,
        ))

    # SpO2: stable 98
    for when, val in TimeSeries(baseline=98.0, interval_min=15).points(now=now):
        add_entry(entries, observation_resource(
            patient_urn=pat, encounter_urn=enc,
            vital_key="spo2", value=val, when=when,
        ))

    # No relevant medications. (Empty meds is part of the story.)
    return bundle(entries)


def build_scenario_3_emergency(now: datetime) -> dict:
    """Sustained new-onset tachycardia + rising RR over last 90 min — possible sepsis."""
    entries: list[dict] = []

    pat = add_entry(entries, patient_resource(
        identifier_value="AlarmIQ-S3",
        given="Eleanor", family="Whitman",
        gender="female", birth_date="1958-11-05",
    ))
    enc = add_entry(entries, encounter_resource(patient_urn=pat, started=now - timedelta(hours=36)))
    add_entry(entries, condition_resource(
        patient_urn=pat, code="116223007",
        display="Postoperative complication", onset=now - timedelta(hours=36),
    ))
    add_entry(entries, condition_resource(
        patient_urn=pat, code="86406008",
        display="Immunocompromised state", onset=now - timedelta(days=400),
    ))

    # HR: 75 baseline for first 150 min, then rises to 138 over last 90 min
    def hr_rising(t_min, baseline):
        # t_min counts down from 90 to 0 within the segment; map to 75 -> 138
        progress = (90 - t_min) / 90.0
        return round(75 + (138 - 75) * progress, 1)

    for when, val in TimeSeries(baseline=75.0, interval_min=2).points(
        now=now,
        segments=[(90, 0, hr_rising)],
    ):
        add_entry(entries, observation_resource(
            patient_urn=pat, encounter_urn=enc,
            vital_key="hr", value=val, when=when,
        ))

    # RR: 16 baseline, rising 18 -> 24 over last 90 min
    def rr_rising(t_min, baseline):
        progress = (90 - t_min) / 90.0
        return round(18 + (24 - 18) * progress, 1)

    for when, val in TimeSeries(baseline=16.0, interval_min=5).points(
        now=now,
        segments=[(90, 0, rr_rising)],
    ):
        add_entry(entries, observation_resource(
            patient_urn=pat, encounter_urn=enc,
            vital_key="rr", value=val, when=when,
        ))

    # SpO2: gentle drift 97 -> 94 over last 90 min
    def spo2_drift(t_min, baseline):
        progress = (90 - t_min) / 90.0
        return round(97 - 3 * progress, 1)

    for when, val in TimeSeries(baseline=97.0, interval_min=5).points(
        now=now,
        segments=[(90, 0, spo2_drift)],
    ):
        add_entry(entries, observation_resource(
            patient_urn=pat, encounter_urn=enc,
            vital_key="spo2", value=val, when=when,
        ))

    # Temp: 37.0 baseline, rising to 38.4 over last 90 min
    def temp_rising(t_min, baseline):
        progress = (90 - t_min) / 90.0
        return round(37.0 + (38.4 - 37.0) * progress, 2)

    for when, val in TimeSeries(baseline=37.0, interval_min=15).points(
        now=now,
        segments=[(90, 0, temp_rising)],
    ):
        add_entry(entries, observation_resource(
            patient_urn=pat, encounter_urn=enc,
            vital_key="temp", value=val, when=when,
        ))

    # No relevant medications that explain this pattern.
    return bundle(entries)


# ---- Entry point -------------------------------------------------------------

def main() -> None:
    out_dir = Path(__file__).parent
    now = _now()

    scenarios = {
        "scenario_1_morphine.json": build_scenario_1_morphine(now),
        "scenario_2_nuisance.json": build_scenario_2_nuisance(now),
        "scenario_3_emergency.json": build_scenario_3_emergency(now),
    }
    for name, b in scenarios.items():
        path = out_dir / name
        path.write_text(json.dumps(b, indent=2))
        n_obs = sum(1 for e in b["entry"] if e["resource"]["resourceType"] == "Observation")
        n_med = sum(1 for e in b["entry"] if e["resource"]["resourceType"] in ("MedicationRequest", "MedicationAdministration"))
        print(f"  {name:30s}  {len(b['entry']):4d} entries  ({n_obs} observations, {n_med} medication entries)")

    print(f"\nGenerated at: {_iso(now)}")
    print(f"Anchor: 'now' = {_iso(now)}")
    print("Upload each JSON via Po: Patient Data -> Import -> Upload a FHIR Bundle.")


if __name__ == "__main__":
    main()

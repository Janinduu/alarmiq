"""Tool 2 — get_medication_context.

Returns the patient's active medications and recent administrations from FHIR,
each enriched with known vital sign effects from our curated map. This is the
input Tool 3 (triage_alarm) uses to correlate vital trends to drugs the patient
just received.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Annotated

from mcp.server.fastmcp import Context
from pydantic import Field

from fhir_client import FhirClient
from fhir_utilities import get_fhir_context, get_patient_id_if_context_exists
from medication_effects import lookup as lookup_med


_DEFAULT_LOOKBACK_HOURS = 6
_MAX_LOOKBACK_HOURS = 48


def _extract_med_coding(med_codeable: dict | None) -> tuple[str | None, str | None]:
    """Return (rxnorm_code, display_text) from a FHIR CodeableConcept."""
    if not med_codeable:
        return None, None
    display = med_codeable.get("text")
    rxnorm = None
    for c in med_codeable.get("coding", []):
        sys = (c.get("system") or "").lower()
        if "rxnorm" in sys and c.get("code"):
            rxnorm = c["code"]
        if not display and c.get("display"):
            display = c["display"]
    return rxnorm, display


def _extract_dose(resource: dict, kind: str) -> tuple[float | None, str | None]:
    """Pull a dose value/unit from either MedicationRequest or MedicationAdministration."""
    if kind == "MedicationRequest":
        for di in resource.get("dosageInstruction") or []:
            for dr in di.get("doseAndRate") or []:
                dq = dr.get("doseQuantity")
                if dq and dq.get("value") is not None:
                    return dq.get("value"), dq.get("unit")
    elif kind == "MedicationAdministration":
        dq = (resource.get("dosage") or {}).get("dose")
        if dq and dq.get("value") is not None:
            return dq.get("value"), dq.get("unit")
    return None, None


def _extract_route(resource: dict) -> str | None:
    if resource["resourceType"] == "MedicationRequest":
        for di in resource.get("dosageInstruction") or []:
            r = di.get("route")
            if r:
                return r.get("text") or (r.get("coding") or [{}])[0].get("display")
    return None


def _extract_frequency(resource: dict) -> str | None:
    if resource["resourceType"] != "MedicationRequest":
        return None
    for di in resource.get("dosageInstruction") or []:
        # Prefer human text; fall back to a coarse summary of the timing.
        if di.get("text"):
            return di["text"]
    return None


def _effects_payload(rxnorm: str | None, display: str | None) -> tuple[str | None, list[dict]]:
    profile = lookup_med(rxnorm, display)
    if not profile:
        return None, []
    return profile.drug_class, [
        {"parameter": e.parameter, "direction": e.direction, "description": e.description}
        for e in profile.effects
    ]


async def fetch_medication_context(
    *,
    client: FhirClient,
    patient_id: str,
    lookback_hours: int = _DEFAULT_LOOKBACK_HOURS,
) -> dict:
    """In-process helper. Same logic as the MCP tool, returns a dict (not JSON string)."""
    active_meds_bundle = await client.search(
        resource_type="MedicationRequest",
        search_parameters={"patient": patient_id, "status": "active", "_count": "100"},
    )
    since = datetime.now(timezone.utc) - timedelta(hours=lookback_hours)
    admin_bundle = await client.search(
        resource_type="MedicationAdministration",
        search_parameters={
            "patient": patient_id,
            "effective-time": f"ge{since.isoformat().replace('+00:00', 'Z')}",
            "_sort": "-effective-time",
            "_count": "100",
        },
    )

    active_medications: list[dict] = []
    for e in (active_meds_bundle or {}).get("entry", []):
        r = e.get("resource") or {}
        if r.get("resourceType") != "MedicationRequest":
            continue
        rxnorm, display = _extract_med_coding(r.get("medicationCodeableConcept"))
        dose_val, dose_unit = _extract_dose(r, "MedicationRequest")
        drug_class, effects = _effects_payload(rxnorm, display)
        active_medications.append({
            "name": display or "(unknown medication)",
            "rxnorm_code": rxnorm,
            "drug_class": drug_class,
            "dose_value": dose_val,
            "dose_unit": dose_unit,
            "route": _extract_route(r),
            "frequency": _extract_frequency(r),
            "relevant_effects": effects,
        })

    now = datetime.now(timezone.utc)
    recent_administrations: list[dict] = []
    for e in (admin_bundle or {}).get("entry", []):
        r = e.get("resource") or {}
        if r.get("resourceType") != "MedicationAdministration":
            continue
        when_str = r.get("effectiveDateTime") or (r.get("effectivePeriod") or {}).get("start")
        if not when_str:
            continue
        rxnorm, display = _extract_med_coding(r.get("medicationCodeableConcept"))
        dose_val, dose_unit = _extract_dose(r, "MedicationAdministration")
        drug_class, effects = _effects_payload(rxnorm, display)
        try:
            when_dt = datetime.fromisoformat(when_str.replace("Z", "+00:00"))
            minutes_ago = max(0, int((now - when_dt).total_seconds() // 60))
        except ValueError:
            minutes_ago = None
        recent_administrations.append({
            "medication": display or "(unknown medication)",
            "rxnorm_code": rxnorm,
            "drug_class": drug_class,
            "administered_at": when_str,
            "minutes_ago": minutes_ago,
            "dose_value": dose_val,
            "dose_unit": dose_unit,
            "known_vital_effects": effects,
        })

    return {
        "patient_id": patient_id,
        "lookback_hours": lookback_hours,
        "active_medications_count": len(active_medications),
        "active_medications": active_medications,
        "recent_administrations_count": len(recent_administrations),
        "recent_administrations": recent_administrations,
    }


async def get_medication_context(
    lookback_hours: Annotated[
        int,
        Field(description=f"Hours back to scan for recent administrations. Default {_DEFAULT_LOOKBACK_HOURS}, max {_MAX_LOOKBACK_HOURS}.", ge=1, le=_MAX_LOOKBACK_HOURS),
    ] = _DEFAULT_LOOKBACK_HOURS,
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
    result = await fetch_medication_context(
        client=client,
        patient_id=patientId,
        lookback_hours=lookback_hours,
    )
    return json.dumps(result)

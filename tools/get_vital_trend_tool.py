"""Tool 1 — get_vital_trend.

Returns the recent observation history for one vital sign of the current patient,
plus a summary the LLM can reason over directly (mean, min, max, trend direction,
how many alarm-eligible breaches are in the window).

Designed to be cheap to call. Tool 3 (triage_alarm) consumes its output verbatim
via the `fetch_vital_trend()` helper below — so the same code path serves both
the public MCP tool and in-process callers.
"""

from __future__ import annotations

import json
import statistics
from datetime import datetime, timedelta, timezone
from typing import Annotated

from mcp.server.fastmcp import Context
from pydantic import Field

from fhir_client import FhirClient
from fhir_utilities import get_fhir_context, get_patient_id_if_context_exists
from loinc_map import resolve


_DEFAULT_LOOKBACK_HOURS = 4
_MAX_LOOKBACK_HOURS = 24
_MAX_OBSERVATIONS = 200
# When returning to an MCP caller (LLM agent), cap observations so a 4h
# minute-resolution trend doesn't blow past per-request token caps. The summary
# always carries the full statistical picture; the array is just for context.
_MAX_OBSERVATIONS_RETURNED = 30


def _trend_label(values: list[float]) -> str:
    """Coarse direction label from a value series (oldest -> newest)."""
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
    return "fluctuating" if _is_fluctuating(values) else ("rising" if delta > 0 else "falling")


def _is_fluctuating(values: list[float]) -> bool:
    """True if the signal swings up and down rather than monotonic drift."""
    if len(values) < 6:
        return False
    diffs = [b - a for a, b in zip(values, values[1:])]
    sign_changes = sum(1 for a, b in zip(diffs, diffs[1:]) if (a > 0) != (b > 0))
    return sign_changes >= len(diffs) // 3


def _alarm_breach_count(values: list[float], floor: float | None, ceiling: float | None) -> int:
    """Count how many readings would cross a typical threshold (floor/ceiling)."""
    n = 0
    for v in values:
        if floor is not None and v < floor:
            n += 1
        elif ceiling is not None and v > ceiling:
            n += 1
    return n


async def fetch_vital_trend(
    *,
    client: FhirClient,
    patient_id: str,
    parameter: str,
    lookback_hours: int = _DEFAULT_LOOKBACK_HOURS,
    downsample: bool = True,
) -> dict:
    """In-process helper. Same logic as the MCP tool, returns a dict (not JSON string).

    `downsample=True` (default) caps the `observations` array to ~30 points for the
    LLM caller's token budget. Internal callers that need the full series for
    statistical computations (e.g. alarm-recurrence detection in triage_alarm)
    should pass `downsample=False`.
    """
    vital = resolve(parameter)
    since = datetime.now(timezone.utc) - timedelta(hours=lookback_hours)
    bundle = await client.search(
        resource_type="Observation",
        search_parameters={
            "patient": patient_id,
            "code": f"http://loinc.org|{vital.loinc}",
            "date": f"ge{since.isoformat().replace('+00:00', 'Z')}",
            "_sort": "-date",
            "_count": str(_MAX_OBSERVATIONS),
        },
    )

    entries = (bundle or {}).get("entry", []) if bundle else []
    raw: list[tuple[str, float, str]] = []
    for e in entries:
        r = e.get("resource") or {}
        when = r.get("effectiveDateTime") or (r.get("effectivePeriod") or {}).get("start")
        vq = r.get("valueQuantity") or {}
        value = vq.get("value")
        if when is not None and value is not None:
            raw.append((when, float(value), r.get("status", "unknown")))
    raw.sort(key=lambda x: x[0])
    values = [v for _, v, _ in raw]

    if not values:
        return {
            "parameter": vital.key,
            "loinc": vital.loinc,
            "display": vital.display,
            "unit": vital.unit,
            "lookback_hours": lookback_hours,
            "observation_count": 0,
            "observations": [],
            "summary": None,
            "note": f"No {vital.display} observations found in the last {lookback_hours} hours for patient {patient_id}.",
        }

    summary = {
        "mean": round(statistics.mean(values), 2),
        "min": round(min(values), 2),
        "max": round(max(values), 2),
        "first": round(values[0], 2),
        "latest": round(values[-1], 2),
        "trend": _trend_label(values),
        "alarm_breach_count": _alarm_breach_count(values, vital.safety_floor, vital.safety_ceiling),
        "earliest_timestamp": raw[0][0],
        "latest_timestamp": raw[-1][0],
    }

    # Downsample observations for the public response — the summary already
    # carries the statistical picture; the array is only useful for showing the
    # shape of the trend and a few representative readings near "now".
    # Internal callers (triage_alarm) pass downsample=False because alarm-recurrence
    # detection needs every reading to count distinct threshold-crossing events.
    if not downsample or len(raw) <= _MAX_OBSERVATIONS_RETURNED:
        sampled = raw
        downsample_note = None
    else:
        step = max(1, len(raw) // (_MAX_OBSERVATIONS_RETURNED - 5))
        # Keep an evenly-spaced backbone of ~25 points...
        sampled = raw[::step][: _MAX_OBSERVATIONS_RETURNED - 5]
        # ...and append the 5 newest readings so the alarm moment is visible.
        sampled = sampled + raw[-5:]
        # De-dup any overlap.
        seen = set()
        sampled = [r for r in sampled if not (r[0] in seen or seen.add(r[0]))]
        downsample_note = (
            f"Returning {len(sampled)} of {len(raw)} observations (downsampled). "
            "The summary fields reflect the full series."
        )

    return {
        "parameter": vital.key,
        "loinc": vital.loinc,
        "display": vital.display,
        "unit": vital.unit,
        "lookback_hours": lookback_hours,
        "observation_count": len(values),
        "observations_returned": len(sampled),
        "observations": [
            {"timestamp": t, "value": round(v, 2), "status": s} for t, v, s in sampled
        ],
        "summary": summary,
        **({"downsample_note": downsample_note} if downsample_note else {}),
    }


async def get_vital_trend(
    parameter: Annotated[
        str,
        Field(description="Vital to fetch. Accepts: spo2, heart_rate, respiratory_rate, map, temperature (and common aliases like hr, rr, o2, temp)."),
    ],
    lookback_hours: Annotated[
        int,
        Field(description=f"How many hours back to query. Default {_DEFAULT_LOOKBACK_HOURS}, max {_MAX_LOOKBACK_HOURS}.", ge=1, le=_MAX_LOOKBACK_HOURS),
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
    result = await fetch_vital_trend(
        client=client,
        patient_id=patientId,
        parameter=parameter,
        lookback_hours=lookback_hours,
    )
    return json.dumps(result)

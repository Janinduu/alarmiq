"""Curated map: ICU-relevant medications -> known vital sign effects.

Used by `get_medication_context` to enrich each med with `relevant_effects`,
so Tool 3 (triage_alarm) can correlate vital changes to recent administrations
without re-deriving pharmacology.

Lookup is keyed on RxNorm code first, then a case-insensitive substring match
against the medication's display text. The substring fallback matters because
FHIR `MedicationRequest` resources do not always carry an RxNorm coding.

Effects are tagged with direction ("decrease" / "increase") and a `parameter`
that matches `loinc_map.VITALS` keys, so Tool 3 can structurally link a med
to a vital trend.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class MedEffect:
    parameter: str          # matches loinc_map.VITALS keys
    direction: str          # "decrease" or "increase"
    description: str        # human-readable explanation


@dataclass(frozen=True)
class MedProfile:
    rxnorm_codes: tuple[str, ...]
    name_substrings: tuple[str, ...]   # lowercased substrings to match display text
    drug_class: str
    effects: tuple[MedEffect, ...]


# Small curated set covering the drug classes most likely to confound ICU alarms.
# Add more as scenarios demand — do not balloon this map without a consuming tool.
PROFILES: tuple[MedProfile, ...] = (
    MedProfile(
        rxnorm_codes=("894378", "7052"),  # morphine sulfate
        name_substrings=("morphine",),
        drug_class="opioid analgesic",
        effects=(
            MedEffect("spo2", "decrease", "Opioid-induced respiratory depression can lower SpO2 within 10-30 min of IV administration."),
            MedEffect("respiratory_rate", "decrease", "Opioids reduce respiratory drive — RR may fall below baseline."),
            MedEffect("heart_rate", "decrease", "Opioids can cause mild bradycardia."),
        ),
    ),
    MedProfile(
        rxnorm_codes=("3423", "3322"),    # hydromorphone, fentanyl
        name_substrings=("hydromorphone", "fentanyl", "dilaudid"),
        drug_class="opioid analgesic",
        effects=(
            MedEffect("spo2", "decrease", "Opioid-induced respiratory depression can lower SpO2."),
            MedEffect("respiratory_rate", "decrease", "Opioids reduce respiratory drive."),
        ),
    ),
    MedProfile(
        rxnorm_codes=("19484",),          # propranolol — class proxy
        name_substrings=("propranolol", "metoprolol", "atenolol", "esmolol", "bisoprolol", "carvedilol"),
        drug_class="beta-blocker",
        effects=(
            MedEffect("heart_rate", "decrease", "Beta-blockade reduces heart rate; expect bradycardia after administration."),
            MedEffect("map", "decrease", "Beta-blockers can lower mean arterial pressure."),
        ),
    ),
    MedProfile(
        rxnorm_codes=("3616",),           # diltiazem
        name_substrings=("diltiazem", "verapamil"),
        drug_class="non-dihydropyridine calcium channel blocker",
        effects=(
            MedEffect("heart_rate", "decrease", "Slows AV node conduction — expect HR reduction."),
            MedEffect("map", "decrease", "Vasodilatory effect can lower MAP."),
        ),
    ),
    MedProfile(
        rxnorm_codes=("3992",),           # epinephrine — class proxy for vasopressors
        name_substrings=("epinephrine", "norepinephrine", "phenylephrine", "vasopressin", "dopamine", "dobutamine"),
        drug_class="vasopressor / inotrope",
        effects=(
            MedEffect("map", "increase", "Vasopressors raise MAP; an MAP rise during infusion is expected."),
            MedEffect("heart_rate", "increase", "Most vasopressors / inotropes increase heart rate."),
        ),
    ),
    MedProfile(
        rxnorm_codes=(),
        name_substrings=("midazolam", "lorazepam", "diazepam", "ativan", "versed"),
        drug_class="benzodiazepine",
        effects=(
            MedEffect("spo2", "decrease", "Benzodiazepines can mildly suppress respiration, especially with concurrent opioids."),
            MedEffect("respiratory_rate", "decrease", "Sedation reduces respiratory drive."),
        ),
    ),
    MedProfile(
        rxnorm_codes=(),
        name_substrings=("propofol", "diprivan"),
        drug_class="sedative-hypnotic",
        effects=(
            MedEffect("map", "decrease", "Propofol lowers vascular tone; expect MAP drop on bolus."),
            MedEffect("heart_rate", "decrease", "May cause mild HR reduction."),
        ),
    ),
    MedProfile(
        rxnorm_codes=(),
        name_substrings=("dexmedetomidine", "precedex"),
        drug_class="alpha-2 agonist sedative",
        effects=(
            MedEffect("heart_rate", "decrease", "Dexmedetomidine reliably lowers heart rate."),
            MedEffect("map", "decrease", "Tends to lower MAP at typical infusion rates."),
        ),
    ),
)


def lookup(rxnorm_code: str | None, display_text: str | None) -> MedProfile | None:
    """Return a MedProfile for a medication, or None if not in our curated set."""
    if rxnorm_code:
        for p in PROFILES:
            if rxnorm_code in p.rxnorm_codes:
                return p
    if display_text:
        lower = display_text.lower()
        for p in PROFILES:
            if any(s in lower for s in p.name_substrings):
                return p
    return None

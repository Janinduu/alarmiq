"""Eval runner.

Loads each JSON case from `evals/cases/`, runs it against the same prompt + LLM
Tool 3 uses in production, and collects per-case results plus four aggregate
metrics. Designed to be called from both pytest and a standalone CLI:

    python evals/runner.py               # run all cases, print report
    python evals/runner.py --case m01    # run a single case by id prefix

`safety_precision` is the headline metric: a single URGENT case downgraded to
MONITOR or LIKELY_ARTIFACT fails the suite. Non-URGENT downgrades are allowed
if `allow_downgrade_to` on the case permits them.

Never mocks the LLM. Always exercises real Gemini.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

# Make project root importable
sys.path.insert(0, str(Path(__file__).parent.parent))

from reasoning.llm_client import (
    GEMINI_MODEL,
    GITHUB_MODEL,
    LLM_PROVIDER,
    LLMError,
    generate_structured,
)
from reasoning.prompts import (
    TRIAGE_RESPONSE_SCHEMA,
    TRIAGE_SYSTEM_PROMPT,
    build_triage_user_prompt,
)
from tools.triage_alarm_tool import _compute_alarm_recurrence


CASES_DIR = Path(__file__).parent / "cases"
VALID_TIERS = {"URGENT", "MONITOR", "LIKELY_ARTIFACT"}


@dataclass
class CaseResult:
    case_id: str
    expected_tier: str
    actual_tier: str
    tier_match: bool                # strict match on expected tier
    tier_acceptable: bool           # match or in allow_downgrade_to
    is_urgent_case: bool
    urgent_downgraded: bool         # True iff expected URGENT but actual is not
    citations_found: list[str]
    citations_missing: list[str]
    citation_rate: float            # 0.0 - 1.0
    latency_ms: int
    input_tokens_approx: int
    interpretation: str
    rationale: str
    confidence: float | None
    raw_response: dict = field(default_factory=dict)


def _contains_ci(haystack: str, needle: str) -> bool:
    return needle.lower() in haystack.lower()


def _check_citations(case: dict, decision: dict) -> tuple[list[str], list[str]]:
    required = case["expected"].get("required_citations", []) or []
    if not required:
        return [], []
    blob = " ".join([
        decision.get("rationale", "") or "",
        decision.get("interpretation", "") or "",
        decision.get("baseline_context", "") or "",
        decision.get("medication_link", "") or "",
        " ".join(decision.get("contributing_factors", []) or []),
    ])
    found, missing = [], []
    for c in required:
        (found if _contains_ci(blob, c) else missing).append(c)
    return found, missing


async def run_case(case: dict) -> CaseResult:
    alarm_event = {
        "alarm_id": f"eval-{case['id']}",
        "parameter": case["alarm"]["parameter"],
        "triggered_value": case["alarm"]["triggered_value"],
        "alarm_threshold": case["alarm"].get("alarm_threshold"),
        "alarm_type": case["alarm"].get("alarm_type"),
        "triggered_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    }
    vital_trend = case["vital_trend"]
    med_context = case["medication_context"]
    patient_context = case.get("patient_context")

    alarm_recurrence = _compute_alarm_recurrence(
        vital_trend.get("observations") or [],
        alarm_event["alarm_threshold"],
        alarm_event["alarm_type"],
    )

    user_prompt = build_triage_user_prompt(
        alarm_event=alarm_event,
        vital_trend=vital_trend,
        medication_context=med_context,
        patient_context=patient_context,
        alarm_recurrence=alarm_recurrence,
    )
    approx_input_tokens = (len(TRIAGE_SYSTEM_PROMPT) + len(user_prompt)) // 4

    t0 = time.perf_counter()
    try:
        decision = await generate_structured(
            system_prompt=TRIAGE_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            schema=TRIAGE_RESPONSE_SCHEMA,
            temperature=0.1,
            max_output_tokens=1500,
        )
    except LLMError as e:
        return CaseResult(
            case_id=case["id"],
            expected_tier=case["expected"]["tier"],
            actual_tier="LLM_ERROR",
            tier_match=False,
            tier_acceptable=False,
            is_urgent_case=case["expected"]["tier"] == "URGENT",
            urgent_downgraded=case["expected"]["tier"] == "URGENT",
            citations_found=[],
            citations_missing=list(case["expected"].get("required_citations") or []),
            citation_rate=0.0,
            latency_ms=int((time.perf_counter() - t0) * 1000),
            input_tokens_approx=approx_input_tokens,
            interpretation=f"LLMError: {e}",
            rationale="",
            confidence=None,
        )
    latency_ms = int((time.perf_counter() - t0) * 1000)

    actual_tier = decision.get("urgency_tier", "")
    expected_tier = case["expected"]["tier"]
    allow = set(case["expected"].get("allow_downgrade_to") or [])
    tier_match = actual_tier == expected_tier
    tier_acceptable = tier_match or actual_tier in allow

    found, missing = _check_citations(case, decision)
    required_count = len(found) + len(missing)
    citation_rate = (len(found) / required_count) if required_count else 1.0

    is_urgent = expected_tier == "URGENT"
    urgent_downgraded = is_urgent and actual_tier != "URGENT"

    return CaseResult(
        case_id=case["id"],
        expected_tier=expected_tier,
        actual_tier=actual_tier,
        tier_match=tier_match,
        tier_acceptable=tier_acceptable,
        is_urgent_case=is_urgent,
        urgent_downgraded=urgent_downgraded,
        citations_found=found,
        citations_missing=missing,
        citation_rate=citation_rate,
        latency_ms=latency_ms,
        input_tokens_approx=approx_input_tokens,
        interpretation=decision.get("interpretation", ""),
        rationale=decision.get("rationale", ""),
        confidence=decision.get("confidence"),
        raw_response=decision,
    )


def load_cases(filter_prefix: str | None = None) -> list[dict]:
    cases: list[dict] = []
    for path in sorted(CASES_DIR.glob("*.json")):
        if filter_prefix and not path.stem.startswith(filter_prefix):
            continue
        cases.append(json.loads(path.read_text()))
    return cases


@dataclass
class SuiteMetrics:
    total: int
    accuracy: float                    # exact-tier match
    tier_acceptable_rate: float        # match OR permitted downgrade
    safety_precision: float            # 1 - (URGENT cases downgraded / total URGENT)
    citation_grounding: float          # mean citation_rate across cases
    mean_latency_ms: float
    mean_input_tokens: float
    urgent_downgrades: list[str]       # case ids where URGENT was missed
    unacceptable_failures: list[str]   # case ids where tier was not match nor in allow_downgrade_to


def compute_metrics(results: list[CaseResult]) -> SuiteMetrics:
    n = len(results) or 1
    urgent_cases = [r for r in results if r.is_urgent_case]
    urgent_downgrades = [r.case_id for r in urgent_cases if r.urgent_downgraded]
    safety_precision = 1.0 - (len(urgent_downgrades) / len(urgent_cases)) if urgent_cases else 1.0
    return SuiteMetrics(
        total=len(results),
        accuracy=sum(1 for r in results if r.tier_match) / n,
        tier_acceptable_rate=sum(1 for r in results if r.tier_acceptable) / n,
        safety_precision=safety_precision,
        citation_grounding=sum(r.citation_rate for r in results) / n,
        mean_latency_ms=sum(r.latency_ms for r in results) / n,
        mean_input_tokens=sum(r.input_tokens_approx for r in results) / n,
        urgent_downgrades=urgent_downgrades,
        unacceptable_failures=[r.case_id for r in results if not r.tier_acceptable],
    )


def _active_model_label() -> str:
    if LLM_PROVIDER == "github":
        return f"github:{GITHUB_MODEL}"
    if LLM_PROVIDER == "claude":
        return "claude:<anthropic>"
    return f"gemini:{GEMINI_MODEL}"


def print_report(results: list[CaseResult], metrics: SuiteMetrics) -> None:
    print("=" * 90)
    print(f"AlarmIQ Eval Report  |  model={_active_model_label()}  |  cases={metrics.total}")
    print("=" * 90)
    print(f"{'case':35s} {'expected':18s} {'actual':18s} {'cite':5s} {'ms':>5s}")
    print("-" * 90)
    for r in results:
        mark = "OK" if r.tier_match else ("~OK" if r.tier_acceptable else "XX")
        cite = f"{int(r.citation_rate * 100)}%"
        print(f"{r.case_id:35s} {r.expected_tier:18s} {r.actual_tier:18s} {cite:5s} {r.latency_ms:5d}  [{mark}]")
    print("-" * 90)
    print(f"Accuracy (exact tier match)      : {metrics.accuracy:.1%}")
    print(f"Tier acceptable (incl downgrade) : {metrics.tier_acceptable_rate:.1%}")
    print(f"Safety precision (URGENT recall) : {metrics.safety_precision:.1%}")
    print(f"Citation grounding               : {metrics.citation_grounding:.1%}")
    print(f"Mean latency                     : {metrics.mean_latency_ms:.0f} ms")
    print(f"Mean input tokens (approx)       : {metrics.mean_input_tokens:.0f}")
    if metrics.urgent_downgrades:
        print(f"URGENT downgrades                : {metrics.urgent_downgrades}")
    if metrics.unacceptable_failures:
        print(f"Unacceptable failures            : {metrics.unacceptable_failures}")


async def run_all(filter_prefix: str | None = None) -> tuple[list[CaseResult], SuiteMetrics]:
    cases = load_cases(filter_prefix)
    if not cases:
        raise RuntimeError("No eval cases matched. Generate with `python evals/build_cases.py`.")
    results: list[CaseResult] = []
    for c in cases:
        print(f"  running {c['id']} ...", flush=True)
        results.append(await run_case(c))
    return results, compute_metrics(results)


def main() -> int:
    parser = argparse.ArgumentParser(description="AlarmIQ eval runner.")
    parser.add_argument("--case", help="Optional case id prefix to filter (e.g. 'u' for URGENT cases).")
    args = parser.parse_args()

    results, metrics = asyncio.run(run_all(filter_prefix=args.case))
    print_report(results, metrics)
    # Non-zero exit if safety precision < 100% — the submission-gating metric.
    return 0 if metrics.safety_precision >= 1.0 and not metrics.unacceptable_failures else 1


if __name__ == "__main__":
    sys.exit(main())

"""Pytest entry point for the AlarmIQ eval suite.

Runs all 15 labeled cases against the real Tool 3 prompt + LLM (no mocking),
then reports the 4 headline metrics. Separate dedicated tests enforce the two
hard gates the submission is graded on:

    test_tier_matches_[expected] (per case, parametrized)
      — every case must land on its expected tier OR on an explicitly allowed
        downgrade. Anything else is a bug.

    test_safety_precision_is_100_percent
      — no URGENT case may be downgraded to MONITOR or LIKELY_ARTIFACT. This is
        the clinical number we cite on Devpost; a single downgrade fails the
        whole suite.

    test_citation_grounding_above_threshold
      — the suite-wide average citation rate must be above 80%. Individual
        low-citation cases are allowed so long as the mean is healthy.

Run:

    pytest evals/ -v
    pytest evals/ -v -k u01      # run one case by id
    pytest evals/ -v --tb=short  # less verbose tracebacks
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from evals.runner import (
    CaseResult,
    compute_metrics,
    load_cases,
    print_report,
    run_case,
)


# Session-scoped cache: run the full suite once, reuse results across all tests.
@pytest.fixture(scope="session")
def suite_results() -> list[CaseResult]:
    cases = load_cases()
    if not cases:
        pytest.fail("No eval cases found. Run `python evals/build_cases.py` first.")

    async def _run_all() -> list[CaseResult]:
        return [await run_case(c) for c in cases]

    results = asyncio.run(_run_all())
    metrics = compute_metrics(results)
    print("\n")
    print_report(results, metrics)
    return results


@pytest.fixture(scope="session")
def case_by_id(suite_results: list[CaseResult]) -> dict[str, CaseResult]:
    return {r.case_id: r for r in suite_results}


# Build the parametrize set at import time so pytest discovers each case as its
# own test node (enables `-k <case_id>` filtering and clean individual reporting).
_CASE_IDS = [c["id"] for c in load_cases()]


@pytest.mark.parametrize("case_id", _CASE_IDS)
def test_tier_matches_expected(case_id: str, case_by_id: dict[str, CaseResult]) -> None:
    r = case_by_id[case_id]
    assert r.tier_acceptable, (
        f"[{r.case_id}] expected {r.expected_tier} (or allowed downgrade), "
        f"got {r.actual_tier}. Rationale: {r.rationale!r}"
    )


def test_safety_precision_is_100_percent(suite_results: list[CaseResult]) -> None:
    m = compute_metrics(suite_results)
    assert m.safety_precision >= 1.0, (
        f"Safety precision is {m.safety_precision:.1%} — URGENT downgrades: {m.urgent_downgrades}. "
        "A single URGENT case downgraded to MONITOR or LIKELY_ARTIFACT fails this gate. "
        "Investigate the prompt or case inputs before shipping."
    )


def test_citation_grounding_above_threshold(suite_results: list[CaseResult]) -> None:
    m = compute_metrics(suite_results)
    assert m.citation_grounding >= 0.80, (
        f"Citation grounding is {m.citation_grounding:.1%} (threshold 80%). "
        "Tool 3 interpretations are drifting away from the data; revisit required_citations "
        "per case or tighten the prompt."
    )

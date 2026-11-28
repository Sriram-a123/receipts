"""Deciding which of aiohttp's past CI runs to copy, and what each one shows.

WHAT this file does
    Pure decisions (no network) used by proof/collect_failed_runs.py:
    - `needs_copy(run)`: is this CI run worth copying? Yes when it failed, or
      when it was re-run (a re-run means some attempt had a problem).
    - `failed_jobs(jobs)`: which jobs of one attempt failed or timed out, so
      only their logs are downloaded.
    - `classify_attempts(conclusions)`: what the attempts of one run show:
        "intermittent"  an attempt failed and a LATER attempt of the same run
                        passed. A re-run uses the same commit, so the code did
                        not change: this is a real flaky (intermittent) case.
        "failed"        the last attempt still failed.
        "passed"        no attempt failed.

WHY it exists
    The proof needs real failures whose true cause is already known, to check
    Receipts' verdicts against (step 5). "Failed, then passed on a re-run of the
    same commit" is the strongest record of a flaky failure that GitHub keeps.
    GitHub deletes run logs after at most 90 days, so they are copied first.

WHY this particular way
    - "cancelled" jobs are not treated as failures: aiohttp's test matrix uses
      fail-fast, so when one job fails GitHub cancels the others. Their logs
      say nothing about the failure.
    - Only the run's own attempt record decides "intermittent". Reading the
      logs is left to the later steps, which name environment problems by
      their signature.

EXAMPLE
    classify_attempts(["failure", "success"])  -> "intermittent"
    classify_attempts(["failure", "failure"])  -> "failed"
    classify_attempts(["success"])             -> "passed"
"""

from __future__ import annotations

from typing import Any

FAILED_CONCLUSIONS = {"failure", "timed_out"}


def needs_copy(run: dict[str, Any]) -> bool:
    """True when the run failed in its latest attempt, or was re-run at least once."""
    return run.get("conclusion") in FAILED_CONCLUSIONS or run.get("run_attempt", 1) > 1


def failed_jobs(jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The jobs of one attempt whose own conclusion is a failure or a timeout."""
    return [job for job in jobs if job.get("conclusion") in FAILED_CONCLUSIONS]


def classify_attempts(conclusions: list[str | None]) -> str:
    """Classify one run from the conclusions of its attempts, oldest first."""
    for index, conclusion in enumerate(conclusions):
        # A failed attempt followed by any passing attempt of the same run (same commit).
        if conclusion in FAILED_CONCLUSIONS and any(later == "success" for later in conclusions[index + 1 :]):
            return "intermittent"
    if conclusions and conclusions[-1] in FAILED_CONCLUSIONS:
        return "failed"
    return "passed"

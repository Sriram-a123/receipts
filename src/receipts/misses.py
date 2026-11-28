"""Step 10.2, "Count the misses" (trial period): did step 3 leave out a test the change broke?

WHAT this file does
    `find_misses(full_failures, choice, run_new, run_old)` takes the tests that
    failed in the trial period's full run, keeps those step 3 did NOT choose,
    and confirms each one is a real miss. A miss is a test for which all four
    are true (page 02, step 10.2):
      1. it failed in the full run;
      2. step 3 had not chosen it;
      3. it fails again when run again, alone, on the new code;
      4. it passes on the old code.

WHY it exists
    A choice of tests that is never checked against a full run is a belief.
    A team should let Receipts skip tests for real only on the strength of its
    own record of misses, so every miss must be found and counted.

WHY this particular way
    - Checks 3 and 4 keep flaky tests and tests that were already broken out of
      the count: neither is step 3's mistake.
    - The reruns use the same fresh-box runner as step 5.
    - "Chosen" includes tests chosen through a file or a folder target, so a
      test inside a chosen test file is never counted as left out.

EXAMPLE
    misses = find_misses(["tests/test_x.py::test_y"], choice, run_new, run_old)
    misses -> [{"test": "tests/test_x.py::test_y", "fails_again_on_new": True, "passes_on_old": True, "miss": True}]
"""

from __future__ import annotations

from typing import Any

from receipts.investigate import RunOne


def was_chosen(test: str, choice: dict[str, Any]) -> bool:
    """True when step 3 chose the test, directly or through its file or folder."""
    if choice.get("everything"):
        return True
    targets = choice.get("targets", {})
    if test in targets:
        return True
    return any(test.startswith((target.rstrip("/") + "/", target + "::")) for target in targets)


def find_misses(
    full_failures: list[str], choice: dict[str, Any], run_new: RunOne, run_old: RunOne | None
) -> list[dict[str, Any]]:
    """Every full-run failure that step 3 left out, with the two confirming checks."""
    results = []
    for test in full_failures:
        if was_chosen(test, choice):
            continue
        fails_again, _ = run_new(test)
        fails_again = not fails_again
        passes_old = run_old(test)[0] if run_old is not None else None
        results.append(
            {
                "test": test,
                "fails_again_on_new": fails_again,
                "passes_on_old": passes_old,
                "miss": bool(fails_again and passes_old),
            }
        )
    return results

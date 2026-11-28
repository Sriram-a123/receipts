"""Step 10.3, "What a miss does": the record of misses, and widening the choice after one.

WHAT this file does
    - `after_merge_misses(results, choice, history)`: after a pull request is
      merged, the recorder's full run is compared with the tests step 3 chose
      for that pull request. A test that fails now, was not chosen, and has no
      earlier failure on the main code is a miss.
    - `add_entry(ledger, entry)`: keeps the record of the last 50 merges, each
      with its pull request, its misses found in the trial period (in the pull
      request's own run) and its misses found after the merge.
    - `widen_level(ledger, reviewed_through)`: how far step 3 must widen its
      choice: one level for each recent merge with a miss, at most two (level 1:
      the tests of every changed file; level 2: every test), until a person
      records that they have looked, by setting `misses_reviewed_through` to a
      commit in the project's settings file.

WHY it exists
    A miss means step 3 left out a test the change broke. The answer is
    automatic and cautious (page 02, step 10.3): run more, by itself, until a
    person has looked. And the record is what a team reads before trusting
    Receipts to skip tests for real.

WHY this particular way
    - After the merge, a failure with an earlier failure on the main code in the
      history is not counted: it is flaky or was already broken, which is not
      step 3's mistake (the trial period's checks in receipts.misses cover the
      same ground with reruns; after the merge, the history stands in for them).
    - The widening stays until a person records the review in the settings file,
      which is itself a change reviewed like code: nobody can switch it off by
      accident, and the record shows who did.
    - If the merged pull request or its run cannot be found (for example a direct
      push to the main code), the entry says so and nothing is guessed.

EXAMPLE
    ledger = add_entry(ledger, {"commit": sha, "pull_request": 2, "trial_misses": [], "after_merge_misses": ["t"]})
    widen_level(ledger, reviewed_through=None) -> 1
"""

from __future__ import annotations

from typing import Any

from receipts.misses import was_chosen

LEDGER_LENGTH = 50
MAX_WIDEN = 2


def after_merge_misses(
    results: dict[str, str], choice: dict[str, Any], history: list[dict[str, Any]]
) -> list[str]:
    """Tests that fail in the after-merge full run, were not chosen, and never failed on main before."""
    failed_before = {test for run in history for test in run.get("not_passed", {})}
    return sorted(
        test
        for test, outcome in results.items()
        if outcome in ("failed", "error") and not was_chosen(test, choice) and test not in failed_before
    )


def add_entry(ledger: list[dict[str, Any]], entry: dict[str, Any]) -> list[dict[str, Any]]:
    return (ledger + [entry])[-LEDGER_LENGTH:]


def _has_miss(entry: dict[str, Any]) -> bool:
    return bool(entry.get("trial_misses") or entry.get("after_merge_misses"))


def widen_level(ledger: list[dict[str, Any]], reviewed_through: str | None) -> int:
    """One level per recent merge with a miss after the last reviewed commit, at most two."""
    start = 0
    if reviewed_through:
        for index, entry in enumerate(ledger):
            if str(entry.get("commit", "")).startswith(reviewed_through):
                start = index + 1
    return min(MAX_WIDEN, sum(1 for entry in ledger[start:] if _has_miss(entry)))

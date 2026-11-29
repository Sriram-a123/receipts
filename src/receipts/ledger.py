"""Step 10.3, "What a miss does": the record of misses, and widening the choice after one.

WHAT this file does
    - `after_merge_misses(results, choice, history)`: after a pull request is
      merged, the recorder's full run is compared with the tests step 3 chose
      for that pull request. A test that fails now, was not chosen, and has no
      earlier failure on the main code is a miss.
    - `add_entry(ledger, entry)`: keeps the record of the last 50 merges, each
      with its pull request, its misses found in the trial period (in the pull
      request's own run) and its misses found after the merge.
    - `objections(comments)` and `applied(think, exists, read)` (10.4): the
      replies that said a part of Receipts' comment was wrong, and whether the
      suggested tests and note were taken into the merged code; with the AI's
      cost they make the team's record ("scoreboard") the comment shows.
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

import re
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


_OBJECTION = re.compile(r"^\s*/receipts\s+wrong\s+(\w+)", re.IGNORECASE | re.MULTILINE)
PARTS = ("tests", "existing", "failures", "note", "question")  # the words the comment's footer offers


def objections(comments: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Replies of the form "/receipts wrong <part>", from people who can write to the repository.

    Only the part is kept: never a name, never the rest of the text. Replies from
    people who cannot write to the repository are not counted, so a stranger
    cannot change a team's record.
    """
    from receipts.start import WRITERS

    found = []
    for comment in comments:
        if str(comment.get("author_association", "")).upper() not in WRITERS:
            continue
        for match in _OBJECTION.finditer(str(comment.get("body", ""))):
            part = match.group(1).lower()
            if part in PARTS:
                found.append({"part": part})
    return found


def applied(think: dict[str, Any], exists: Any, read: Any) -> dict[str, Any]:
    """Whether the merged code took Receipts' suggestions: each kept test by name, the drafted note by file."""
    writing = think.get("writing") or {}
    kept = writing.get("kept", []) if writing.get("status") == "ran" else []
    taken = 0
    for test in kept:
        text = read(str(test.get("file", ""))) or ""
        if re.search(rf"\bdef {re.escape(str(test.get('test', '')))}\(", text):
            taken += 1
    note = think.get("note") or {}
    drafted = note.get("status") == "drafted"
    return {
        "tests_suggested": len(kept),
        "tests_applied": taken,
        "questions": len(writing.get("questions", [])),
        "note_suggested": drafted,
        "note_applied": bool(drafted and note.get("path") and exists(str(note["path"]))),
        "ai_cost_usd": float(think.get("cost_usd") or 0.0),
    }

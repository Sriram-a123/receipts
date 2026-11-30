"""The side-by-side of the proof: the author's tests, Receipts' tests and plain Claude's tests on the same pull requests.

WHAT this script does
    For each pull request of the plain-AI comparison (proof/data/split.json, "plain_ai_comparison"), it reads
    the three replays proof/replay.py saved:
      <number>-hidden    Receipts on the change alone (the author's tests and note held back)
      <number>-merged    the change with the author's own tests
      <number>-plain-ai  the change with the tests plain Claude wrote (proof/plain_ai.py)
    and reports, on the SAME planted bugs (those of the hidden replay):
      how many the existing tests catch; how many with Receipts' kept tests; how many with the author's
      tests; how many with plain Claude's tests
    then the release note (the author's real one and Receipts' draft), the AI's cost (Receipts and plain Claude),
    the tests Receipts chose to run and any it missed, and the minutes until the comment.
    It writes proof/results/comparison.json and prints the table in Markdown.

WHY it exists
    proof/score.py scores the whole proof by group. The comparison of the three sets of tests on five pull requests
    is the proof's quick form, and every number in its table must be worked out again by anyone from the saved files.

WHY this particular way
    - It only reads files: no run, no AI call, no network.
    - A planted bug counts for a set of tests when one of THAT set's own tests catches it in its replay, or the
      existing tests already catch it. So the three are counted on one list of bugs, the hidden replay's.
    - A pull request on which Receipts wrote no tests because the change itself broke a test is reported as that,
      never as a zero.
    - A replay that is missing is reported as missing, never left out.
    - A pull request being replayed again (its earlier results moved to results/earlier-version-<version>/ while
      the new ones are made) is reported from the earlier results until ALL its new replays are finished: the
      table never shows a gap, and never mixes replays of two versions in one row.

EXAMPLE
    uv run python proof/compare.py      # writes proof/results/comparison.json and prints the table
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from score import RESULTS, SPLIT, _failed, _json, choice_numbers, note_numbers, timing_and_reliability

COUNTED = ("caught", "not caught", "timed out", "no test runs this line")
CAUGHT = ("caught", "timed out")


def caught_with(hidden_planted: list[dict[str, Any]], other: Path) -> dict[str, Any] | None:
    """The hidden replay's bugs that the other replay's own tests catch, or the existing tests already catch."""
    measure = _json(other / "receipts-run" / "measure.json")
    if measure is None:
        return None
    own = {o["test"] for o in measure.get("own_tests", [])}
    twins = {(p["path"], p["line"]): p for p in measure.get("planted", [])}
    caught = 0
    for bug in hidden_planted:
        twin = twins.get((bug["path"], bug["line"]), {})
        by_own = bool(own & {t.split("[")[0] for t in twin.get("caught_by", [])})
        if by_own or bug["outcome"] in CAUGHT:
            caught += 1
    return {"tests": len(own), "caught": caught,
            "fail_before_pass_after": sum(1 for o in measure.get("own_tests", []) if o.get("proof"))}  # fmt: skip


def finished(replays: Path, results: Path, number: int) -> bool:
    """All the replays of one pull request are finished in `replays`: each wrote its replay.json, its last file."""
    patch = results / "plain-ai" / str(number) / "tests.patch"
    modes = ["hidden", "merged"] + (["plain-ai"] if patch.exists() and patch.read_text().strip() else [])
    return (replays / f"{number}-hidden" / "receipts-run" / "measure.json").exists() and all(
        (replays / f"{number}-{mode}" / "replay.json").exists() for mode in modes
    )


def replays_of(results: Path, number: int) -> Path:
    """Where to read this pull request's replays: `results`, or the newest earlier-version folder that has them all."""
    if finished(results, results, number):
        return results
    for earlier in sorted(
        results.glob("earlier-version-*"), key=lambda folder: folder.stat().st_mtime, reverse=True
    ):
        if finished(earlier, results, number):
            return earlier
    return results


def one(results: Path, number: int) -> dict[str, Any]:
    replays = replays_of(results, number)
    row = _one(replays, results, number)
    row["replays"] = "." if replays == results else replays.name
    return row


def _one(replays: Path, results: Path, number: int) -> dict[str, Any]:
    hidden = replays / f"{number}-hidden"
    row: dict[str, Any] = {"pull": number}
    measure = _json(hidden / "receipts-run" / "measure.json")
    if measure is None:
        return {**row, "status": "the hidden replay is missing"}
    think = _json(hidden / "receipts-think" / "think.json", {}) or {}
    writing = think.get("writing") or {}
    planted = [p for p in measure.get("planted", []) if p.get("outcome") in COUNTED]
    existing = sum(1 for p in planted if p["outcome"] in CAUGHT)
    wrote = writing.get("status") == "ran"
    # When the AI job itself did not end well (stopped, timed out, failed), say that, not just "did not run".
    ended = (_json(hidden / "replay.json", {}) or {}).get("ai_conclusion")
    not_run = f"the AI job ended as {ended}" if ended not in (None, "success", "skipped") else "did not run"
    row["planted"] = {
        "total": len(planted),
        "existing": existing,
        "receipts": {
            "status": "wrote tests" if wrote else (writing.get("reason") or think.get("reason") or not_run),
            "written": writing.get("written") if wrote else None,
            "kept": len(writing.get("kept", [])) if wrote else None,
            "caught": (writing.get("planted") or {}).get("after", existing) if wrote else None,
            # why each written test that was not kept was dropped (the gates' own words), for the reader of the table
            "dropped": [str(d.get("reason", "")) for d in writing.get("dropped", [])] if wrote else [],
        },
        "author": caught_with(planted, replays / f"{number}-merged"),
        "plain_claude": caught_with(planted, replays / f"{number}-plain-ai"),
    }
    plain_run = _json(results / "plain-ai" / str(number) / "run.json")
    patch = results / "plain-ai" / str(number) / "tests.patch"
    row["plain_claude_wrote_tests"] = patch.exists() and bool(patch.read_text().strip())
    note = (think.get("note") or {}) if isinstance(think, dict) else {}
    key = hidden / "answer-key" / "CHANGES"
    row["note"] = {**note_numbers(hidden),
                   "authors_files": sorted(p.name for p in key.glob("*.rst")) if key.exists() else [],
                   "receipts_type": note.get("type"), "receipts_text": note.get("text")}  # fmt: skip
    row["cost_usd"] = {"receipts": think.get("cost_usd"),
                       "plain_claude": (plain_run or {}).get("total_cost_usd")}  # fmt: skip
    # Failing tests in files the author's pull request also changed: those changes are held back with the answer
    # key, so the old tests can fail on the change, and Receipts then reports the failure and writes no tests.
    kept_aside = {path for _status, path in (_json(hidden / "replay.json", {}) or {}).get("kept_aside", [])}
    failing_files = {test.split("::")[0] for test in _failed(hidden / "receipts-run" / "chosen.xml")}
    row["failures_in_files_the_author_changed"] = sorted(failing_files & kept_aside)
    row["choice"] = choice_numbers(hidden / "receipts-run")
    row["timing"] = timing_and_reliability(hidden)
    row["status"] = "replayed"
    return row


def compare(results: Path = RESULTS, split_file: Path = SPLIT) -> dict[str, Any]:
    numbers = _json(split_file, {}).get("plain_ai_comparison") or []
    return {"rows": [one(results, n) for n in numbers]}


def _cell(part: dict[str, Any] | None, total: int) -> str:
    if part is None:
        return "not run"
    return f"{part['caught']} of {total} ({part['tests']} test(s))"


def markdown(rows: list[dict[str, Any]]) -> str:
    heading = (
        "| Pull request | Planted bugs | Existing tests alone | With the author's tests | With Receipts' tests |"
        " With plain Claude's tests |"
    )
    lines = [heading, "|---|---|---|---|---|---|"]
    for row in rows:
        if row["status"] != "replayed":
            lines.append(f"| {row['pull']} | {row['status']} | | | | |")
            continue
        p = row["planted"]
        r = p["receipts"]
        receipts = (f"{r['caught']} of {p['total']} (wrote {r['written']}, kept {r['kept']})" if r["written"] is not None
                    else f"no tests: {r['status']}")  # fmt: skip
        plain = (_cell(p["plain_claude"], p["total"]) if row["plain_claude_wrote_tests"]
                 else f"{p['existing']} of {p['total']} (it wrote no tests)")  # fmt: skip
        lines.append(f"| {row['pull']} | {p['total']} | {p['existing']} of {p['total']} |"
                     f" {_cell(p['author'], p['total'])} | {receipts} | {plain} |")  # fmt: skip
    return "\n".join(lines)


def why_no_tests(rows: list[dict[str, Any]]) -> str:
    """One paragraph on the pull requests where Receipts wrote no tests because the change broke a held-back test."""
    held = [r for r in rows if r["status"] == "replayed" and r["planted"]["receipts"]["written"] is None
            and r.get("failures_in_files_the_author_changed")]  # fmt: skip
    if not held:
        return ""
    named = "; ".join(f"{r['pull']} ({', '.join(r['failures_in_files_the_author_changed'])})" for r in held)
    return (
        f"Why Receipts wrote no tests on {' and '.join(str(r['pull']) for r in held)}: there the author's pull request"
        f" also changed existing tests, in the same files as the tests that failed: {named}. Those changes are held"
        " back with the author's other tests, so the old tests fail on the change. Receipts reported the failure"
        " and, by its rule that a failure caused by the change comes first, wrote no tests."
    )


def _money(value: Any) -> str:
    return "-" if value is None else f"${float(value):.2f}"


def details_markdown(rows: list[dict[str, Any]]) -> str:
    """The other measures of the same pull requests: the note, the AI's cost, the tests chosen, the time."""
    heading = (
        "| Pull request | The author's note | Receipts' note | AI cost: Receipts | AI cost: plain Claude |"
        " Tests Receipts ran | Failures it missed | Minutes to its comment |"
    )
    lines = [heading, "|---|---|---|---|---|---|---|---|"]
    for row in rows:
        if row["status"] != "replayed":
            continue
        note, choice = row["note"], row["choice"]
        authors = ", ".join(
            sorted({name.split(".")[1] for name in note["authors_files"] if name.count(".") >= 2})
        )
        drafted = f"drafted ({note['receipts_type']})" if note["receipts_drafted"] else "none drafted"
        ran = (f"{choice['tests_chosen']:,} of {choice['tests_total']:,}" if choice["tests_total"]
               else "-")  # fmt: skip
        minutes = row["timing"]["minutes_to_comment"]
        lines.append(f"| {row['pull']} | {authors or 'none'} | {drafted} | {_money(row['cost_usd']['receipts'])} |"
                     f" {_money(row['cost_usd']['plain_claude'])} | {ran} | {len(choice['misses'])} |"
                     f" {'-' if minutes is None else round(minutes)} |")  # fmt: skip
    return "\n".join(lines)


def main() -> int:
    result = compare()
    (RESULTS / "comparison.json").write_text(json.dumps(result, indent=1) + "\n")
    print(markdown(result["rows"]))
    print()
    print(details_markdown(result["rows"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())

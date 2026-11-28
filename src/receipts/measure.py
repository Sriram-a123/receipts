"""Step 6, "Measure how well the change is tested": plant small bugs in the changed lines (no AI).

WHAT this file does
    - `own_test_ids(...)`: the tests the pull request itself added or changed
      (test functions with a changed line).
    - `own_test_results(...)` (6.1): each of those tests, run on the old code and
      on the new code. "Fails at its own check before, passes after" proves the
      test checks exactly this change.
    - `plan_planted_bugs(...)` (6.2): every small edit cosmic-ray can make that
      starts on a changed line; at most one per line and 40 per pull request,
      picked the same way every time.
    - `run_planted_bugs(...)` (6.3): each planted bug, one at a time: put it in,
      run only the tests that ran that line (from step 4's per-test coverage),
      note which tests fail, take it out again.
    - `gaps_and_grade(...)` (6.4, 6.5): the changed lines no test runs, the
      planted bugs no test catches, and one sentence a reviewer can act on.

WHY it exists
    "The lines ran" is not "the lines were checked". A planted bug asks the real
    question: if this line were wrong, would any test notice? The answer is the
    yardstick for step 7, and it comes from a rule-based tool, never from the AI
    that writes the tests.

WHY this particular way
    - cosmic-ray only PARSES the code (with parso) to list and make its edits:
      nothing of the pull request is imported or run outside the sealed box.
    - Positions are counted exactly as cosmic-ray counts them (every node in
      order, for each operator), so "operator X, occurrence N" names one edit.
    - The pick is seeded by the file and the line, so the same pull request
      always gets the same planted bugs, and adding a line elsewhere does not
      change the pick for this one.
    - Python's cached bytecode for the edited file is deleted before and after
      each planted bug: an edit of the same size made within the same second
      (">" to "<") would otherwise let Python run the cached, unedited code.
    - A run that hits its time limit counts as caught ("the tests did not
      finish"), as is usual in mutation testing.

EXAMPLE (page 02's example)
    planted = plan_planted_bugs({"aiohttp/web_response.py": source}, {"aiohttp/web_response.py": [612]})
    planted[0].after -> "            if value.tzinfo is not None:"
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from coverage import CoverageData

from receipts.code_map import function_spans
from receipts.record import context_to_node_id

MAX_PLANTED = 40  # page 02, 6.2: at most 40 for the whole pull request
SEED = "receipts-step-6"  # page 02: the same pull request always gets the same planted bugs
SECONDS_PER_BUG = 120  # the time limit for one planted bug's run
SECONDS_IN_ALL = 900  # the limit for all of them together

CAUGHT = "caught"
NOT_CAUGHT = "not caught"
TIMED_OUT = "timed out"  # counts as caught
NOT_RUN_NO_TEST = "no test runs this line"
NOT_RUN_LIMIT = "not run: time limit"
BOX_ERROR = "not run: the box failed"  # never counted as caught or as not caught

# Failure texts that mean a test never reached its own check (it could not load, or a name is missing).
_CANNOT_LOAD = ("ImportError", "ModuleNotFoundError", "AttributeError", "NameError", "collection failure",
                "SyntaxError", "fixture '")  # fmt: skip


@dataclass(frozen=True)
class PlantedBug:
    path: str
    line: int
    operator: str  # cosmic-ray's name, e.g. "core/ReplaceComparisonOperator_IsNot_Is"
    occurrence: int  # which position of that operator in the file
    before: str  # the line as written
    after: str  # the line with the bug planted


# ---------------------------------------------------------------- 6.1 the pull request's own tests


def own_test_ids(changed_files: list[dict[str, Any]], read_source: Callable[[str], str | None]) -> list[str]:
    """Test functions in changed test files that contain an added line, as pytest node ids."""
    ids = []
    for item in changed_files:
        if item.get("kind") != "test" or item.get("status") == "D":
            continue
        source = read_source(item["path"])
        if source is None:
            continue
        added = set(item.get("added_lines", []))
        for span in function_spans(source):
            last = span.name.split(".")[-1]
            if "<locals>" in span.name or not last.startswith("test"):
                continue
            if added & set(range(span.start, span.end + 1)):
                ids.append(f"{item['path']}::{span.name.replace('.', '::')}")
    return sorted(set(ids))


NO_REPORT = "the box produced no report"
# Texts that mean there is no result at all: the box failed, or the old code could not be set up.
_NO_RESULT = ("no result", NO_REPORT, "the old code could not be set up", "the call did not finish")


def outcome_of(text: str | None) -> str:
    """How a single test ended: "passes", "fails at its own check", "cannot load", or "no result".

    "no result" (the box failed) is never read as a failure: a broken box must
    not look like a test that caught something, or like a change receipt.
    """
    if text is None:
        return "passes"
    if text.startswith(_NO_RESULT):
        return "no result"
    if any(marker in text for marker in _CANNOT_LOAD):
        return "cannot load"
    return "fails at its own check"


def own_test_results(
    ids: list[str],
    new_results: dict[str, str | None],
    run_on_old: Callable[[list[str]], dict[str, str | None]],
) -> list[dict[str, str]]:
    """Each own test on the old and the new code (None in the results means it passed)."""
    if not ids:
        return []
    old_results = run_on_old(ids)
    results = []
    for test in ids:
        old = outcome_of(old_results.get(test, "no result"))
        new = outcome_of(new_results.get(test, "no result"))
        proof = "fails before, passes after" if (old == "fails at its own check" and new == "passes") else ""
        results.append({"test": test, "old": old, "new": new, "proof": proof})
    return results


# ---------------------------------------------------------------- 6.2 plant bugs in the changed lines


def _candidates(source: str, lines: set[int]) -> list[tuple[str, int, int]]:
    """(operator, occurrence, line) for every edit cosmic-ray can make that starts on one of the lines."""
    import cosmic_ray.plugins  # the optional "measure" group
    from cosmic_ray.ast import ast_nodes, get_ast

    module = get_ast(source)
    nodes = list(ast_nodes(module))
    found = []
    for name in sorted(cosmic_ray.plugins.operator_names()):
        operator_class = cosmic_ray.plugins.get_operator(name)
        if operator_class.arguments():  # operators that need settings are not used
            continue
        operator = operator_class()
        occurrence = 0
        for node in nodes:
            for start, _end in operator.mutation_positions(node):
                if start[0] in lines:
                    found.append((name, occurrence, start[0]))
                occurrence += 1
    return found


def planted_source(source: str, operator_name: str, occurrence: int) -> str | None:
    """The file's text with one planted bug, or None if cosmic-ray cannot make that edit."""
    import cosmic_ray.plugins
    from cosmic_ray.mutating import mutate_code

    operator = cosmic_ray.plugins.get_operator(operator_name)()
    return mutate_code(source, operator, occurrence)


def plan_planted_bugs(
    sources: dict[str, str], changed_lines: dict[str, list[int]]
) -> tuple[list[PlantedBug], int, bool]:
    """At most one planted bug per changed line and MAX_PLANTED in all; returns (bugs, candidates, sampled)."""
    by_line: dict[tuple[str, int], list[tuple[str, int]]] = {}
    total = 0
    for path, lines in sorted(changed_lines.items()):
        if path not in sources or not lines:
            continue
        for operator, occurrence, line in _candidates(sources[path], set(lines)):
            by_line.setdefault((path, line), []).append((operator, occurrence))
            total += 1
    keys = sorted(by_line)
    sampled = len(keys) > MAX_PLANTED
    if sampled:
        keys = sorted(random.Random(SEED).sample(keys, MAX_PLANTED))
    bugs = []
    for path, line in keys:
        options = sorted(by_line[(path, line)])
        random.Random(f"{SEED}:{path}:{line}").shuffle(options)
        for operator, occurrence in options:  # the first option cosmic-ray can really apply
            mutated = planted_source(sources[path], operator, occurrence)
            if mutated is None or mutated == sources[path]:
                continue
            before = sources[path].splitlines()[line - 1]
            after_lines = mutated.splitlines()
            after = after_lines[line - 1] if line <= len(after_lines) else ""
            bugs.append(PlantedBug(path, line, operator, occurrence, before.rstrip(), after.rstrip()))
            break
    return bugs, total, sampled


# ---------------------------------------------------------------- 6.3 run the tests against each bug


def runners_by_line(
    coverage_file: Path, changed_lines: dict[str, list[int]]
) -> dict[str, dict[int, set[str]]]:
    """For each changed line, the tests that ran it (from step 4's per-test coverage)."""
    found: dict[str, dict[int, set[str]]] = {path: {} for path in changed_lines}
    if not coverage_file.exists():
        return found
    data = CoverageData(str(coverage_file))
    data.read()
    measured = set(data.measured_files())
    for path, lines in changed_lines.items():
        if path not in measured:
            continue
        wanted = set(lines)
        for line, contexts in data.contexts_by_lineno(path).items():
            if line in wanted:
                tests = {t for t in map(context_to_node_id, contexts) if t}
                if tests:
                    found[path].setdefault(line, set()).update(tests)
    return found


# RunTests: run these tests on the code as it is now; returns {"failed": [ids], "timed_out": bool}.
RunTests = Callable[[list[str]], dict[str, Any]]


def clear_bytecode(file: Path) -> None:
    """Delete Python's cached bytecode of one source file, so the next run compiles the text on disk."""
    for cached in (file.parent / "__pycache__").glob(f"{file.stem}.*.pyc"):
        cached.unlink(missing_ok=True)


def run_planted_bugs(
    bugs: list[PlantedBug],
    workdir: Path,
    lines_to_tests: dict[str, dict[int, set[str]]],
    run_tests: RunTests,
    *,
    seconds_in_all: float = SECONDS_IN_ALL,
    clock: Callable[[], float] = time.monotonic,
) -> list[dict[str, Any]]:
    """Each bug, one at a time, in the checked-out code; the original text is always put back."""
    started = clock()
    results = []
    for bug in bugs:
        entry = asdict(bug)
        tests = sorted(lines_to_tests.get(bug.path, {}).get(bug.line, set()))
        entry["tests"] = tests
        if not tests:
            entry.update(outcome=NOT_RUN_NO_TEST, caught_by=[])
        elif clock() - started > seconds_in_all:
            entry.update(outcome=NOT_RUN_LIMIT, caught_by=[])
        else:
            file = workdir / bug.path
            original = file.read_text()
            mutated = planted_source(original, bug.operator, bug.occurrence)
            try:
                file.write_text(mutated or original)
                clear_bytecode(file)
                run = run_tests(tests)
            finally:
                file.write_text(original)
                clear_bytecode(file)
            entry["seconds"] = run.get("seconds")
            if run.get("box_error") is not None:
                entry.update(outcome=BOX_ERROR, caught_by=[], box_error=str(run["box_error"])[-500:])
            elif run.get("timed_out"):
                entry.update(outcome=TIMED_OUT, caught_by=[])
            else:
                failed = sorted(run.get("failed", []))
                entry.update(outcome=CAUGHT if failed else NOT_CAUGHT, caught_by=failed)
        results.append(entry)
    return results


# ---------------------------------------------------------------- 6.4 and 6.5 the gaps and the grade


def gaps_and_grade(
    changed_lines: dict[str, list[int]],
    lines_to_tests: dict[str, dict[int, set[str]]],
    planted: list[dict[str, Any]],
    own: list[dict[str, str]],
    sources: dict[str, str],
) -> tuple[list[dict[str, Any]], str]:
    """The two kinds of gap of step 6, and the one-sentence grade."""
    gaps: list[dict[str, Any]] = []
    for path, lines in sorted(changed_lines.items()):
        text = sources.get(path, "").splitlines()
        for line in sorted(lines):
            if not lines_to_tests.get(path, {}).get(line) and line <= len(text) and text[line - 1].strip():
                gaps.append({"kind": "no test runs this line", "path": path, "line": line,
                             "code": text[line - 1].strip()[:200]})  # fmt: skip
    # A planted bug on a line no test runs is not caught either: step 7 may write a test that catches it.
    for bug in planted:
        if bug["outcome"] in (NOT_CAUGHT, NOT_RUN_NO_TEST):
            gaps.append({"kind": "planted bug not caught", "path": bug["path"], "line": bug["line"],
                         "operator": bug["operator"], "occurrence": bug["occurrence"],
                         "before": bug["before"].strip(), "after": bug["after"].strip(),
                         "outcome": bug["outcome"]})  # fmt: skip

    counted = [b for b in planted if b["outcome"] in (CAUGHT, NOT_CAUGHT, TIMED_OUT, NOT_RUN_NO_TEST)]
    caught = [b for b in counted if b["outcome"] in (CAUGHT, TIMED_OUT)]
    parts = []
    if own:
        proven = sum(1 for o in own if o["proof"])
        own_ids = {o["test"] for o in own}
        by_own = sum(1 for b in caught if own_ids & {t.split("[")[0] for t in b.get("caught_by", [])})
        parts.append(
            f"your {len(own)} test(s): {proven} fail before and pass after, and catch {by_own} of"
            f" {len(counted)} planted bugs"
        )
    if counted:
        parts.append(f"all the tests together catch {len(caught)} of {len(counted)} planted bugs")
    else:
        parts.append("no small bug could be planted in the changed lines")
    unrun = sum(1 for g in gaps if g["kind"] == "no test runs this line")
    if unrun:
        parts.append(f"{unrun} changed line(s) are run by no test")
    broken = sum(1 for b in planted if b["outcome"] == BOX_ERROR)
    if broken:
        parts.append(f"{broken} planted bug(s) could not be run: the box failed")
    return gaps, "; ".join(parts)

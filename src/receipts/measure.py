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

import ast
import math
import random
import re
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from coverage import CoverageData

from receipts.code_map import function_spans
from receipts.record import context_to_node_id, relative_measured

MAX_PLANTED = 40  # page 02, 6.2: at most 40 for the whole pull request (settings [limits] planted_bugs)
SEED = "receipts-step-6"  # page 02: the same pull request always gets the same planted bugs
# One box run's time limit = START_ALLOWANCE + SLOWER_BY x the tests' own time in step 4. Basis: on the copy
# of aiohttp a box run of the 4 tests of one line took 1.2 s in all (29 Nov 2026), so 60 s only ever stops a
# run that hangs; and a correct planted bug may make the code slower, so its tests get 3 times their
# measured time on top. A run that hits the limit counts as caught ("the tests did not finish").
START_ALLOWANCE = 60
SLOWER_BY = 3
SECONDS_PER_BUG = START_ALLOWANCE  # used where no measured time is at hand (a written test's first runs)
# All planted bugs together: 15 minutes. Basis: aiohttp's own checks take 10 to 13 minutes (page 02), so
# step 6 never takes longer than the project's own checks; past it, the rest is "sampled".
SECONDS_IN_ALL = 900

CAUGHT = "caught"
NOT_CAUGHT = "not caught"
TIMED_OUT = "timed out"  # counts as caught
NOT_RUN_NO_TEST = "no test runs this line"
NOT_RUN_LIMIT = "not run: time limit"
BOX_ERROR = "not run: the box failed"  # never counted as caught or as not caught
NOT_PLANTED = "not run: could not be planted"  # the file changed since the plan; never counted either way

# How a single test ended (receipts.measure.outcome_of).
PASSES = "passes"
OWN_CHECK = "fails at its own check"  # an assert, or pytest.raises / pytest.warns / pytest.fail
ERROR = "fails with an error"  # raised something else, in the test or in the code it calls
CANNOT_LOAD = "cannot load"  # its file could not be collected, or a fixture it needs failed
NO_RESULT = "no result"  # the box failed: there is no result at all
# pytest names a test's own check failing with these two exception types: AssertionError for an assert,
# and Failed for pytest.raises / pytest.warns / pytest.fail. Anything else is an error, not the check.
OWN_CHECK_TYPES = frozenset({"AssertionError", "Failed"})
_CRASH_LINE = re.compile(
    r"^\S.*:\d+: ([A-Za-z_][\w.]*)$"
)  # pytest's last report line: "path:line: ErrorType"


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
    """How a single test ended, read from its JUnit report (message first line, then pytest's report).

    - None (no failure)                              -> "passes"
    - no report at all (the box failed)              -> "no result", never a failure
    - JUnit's "collection failure" / "failed on setup" -> "cannot load"
    - pytest's last report line names AssertionError or Failed -> "fails at its own check"
    - anything else                                  -> "fails with an error"
    pytest ends every failure report with "path:line: ErrorType" (seen in the
    real reports of aiohttp's tests), so the type is read, never guessed from words.
    """
    if text is None:
        return PASSES
    if text.startswith(_NO_RESULT):
        return NO_RESULT
    if text.startswith(("collection failure", "failed on setup with")):
        return CANNOT_LOAD
    error_type = crash_type(text)
    return OWN_CHECK if error_type in OWN_CHECK_TYPES else ERROR


def crash_type(text: str) -> str | None:
    """The type of the error a failure ended with, from pytest's last report line "path:line: ErrorType"."""
    for line in reversed(text.strip().splitlines()):
        crash = _CRASH_LINE.match(line.strip())
        if crash:
            return crash.group(1).split(".")[-1]
    return None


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
        old = outcome_of(old_results.get(test, NO_RESULT))
        new = outcome_of(new_results.get(test, NO_RESULT))
        proof = "fails before, passes after" if (old == OWN_CHECK and new == PASSES) else ""
        results.append({"test": test, "old": old, "new": new, "proof": proof})
    return results


# ---------------------------------------------------------------- 6.2 plant bugs in the changed lines


def annotation_spans(source: str) -> list[tuple[tuple[int, int], tuple[int, int]]]:
    """Where the file's type annotations are: ((line, column), (end line, end column)) of each, lines from 1.

    The annotations of a function's parameters and of its result, and of an annotated assignment. An edit there
    changes what a type checker reads, not what the code does when it runs, so no test can be expected to notice it.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return []
    found: list[ast.expr] = []
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            arguments = node.args
            every = [
                *arguments.posonlyargs,
                *arguments.args,
                *arguments.kwonlyargs,
                arguments.vararg,
                arguments.kwarg,
            ]
            found += [a.annotation for a in every if a is not None and a.annotation is not None]
            if node.returns is not None:
                found.append(node.returns)
        elif isinstance(node, ast.AnnAssign):
            found.append(node.annotation)
    return [((n.lineno, n.col_offset), (n.end_lineno or n.lineno, n.end_col_offset or 0)) for n in found]


def candidate_edits(source: str, lines: set[int]) -> list[tuple[str, int, int]]:
    """(operator, occurrence, line) for every edit cosmic-ray can make that starts on one of the lines.

    Edits inside a type annotation are left out (annotation_spans): on the demo copy's pull request 4 (30 Nov 2026)
    one of two planted bugs turned "| None" into "// None" in a parameter's annotation, which no test can catch.
    """
    import cosmic_ray.plugins  # the optional "measure" group
    from cosmic_ray.ast import ast_nodes, get_ast

    module = get_ast(source)
    nodes = list(ast_nodes(module))
    annotations = annotation_spans(source)
    found = []
    for name in sorted(cosmic_ray.plugins.operator_names()):
        operator_class = cosmic_ray.plugins.get_operator(name)
        if operator_class.arguments():  # operators that need settings are not used
            continue
        operator = operator_class()
        occurrence = 0
        for node in nodes:
            for start, _end in operator.mutation_positions(node):
                position = (start[0], start[1])
                if start[0] in lines and not any(first <= position < last for first, last in annotations):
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
    sources: dict[str, str], changed_lines: dict[str, list[int]], limit: int = MAX_PLANTED
) -> tuple[list[PlantedBug], int, bool]:
    """At most one planted bug per changed line and `limit` in all; returns (bugs, candidates, sampled)."""
    by_line: dict[tuple[str, int], list[tuple[str, int]]] = {}
    total = 0
    for path, lines in sorted(changed_lines.items()):
        if path not in sources or not lines:
            continue
        for operator, occurrence, line in candidate_edits(sources[path], set(lines)):
            by_line.setdefault((path, line), []).append((operator, occurrence))
            total += 1
    keys = sorted(by_line)
    sampled = len(keys) > limit
    if sampled:
        keys = sorted(random.Random(SEED).sample(keys, limit))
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


@dataclass
class LineRuns:
    """What step 4's per-test coverage says about the changed lines.

    by_line: for each changed line, the tests that ran it.
    at_load: the changed lines that ran, but in no test: they ran while the file was being loaded (a decorator, a
             class's or a module's own statement, a default value). Every test that uses the file depends on them.
    by_file: for each changed file, every test that ran any line of it.
    per_test: whether the coverage was recorded per test at all (False: the run kept no test names).
    """

    by_line: dict[str, dict[int, set[str]]]
    at_load: dict[str, set[int]]
    by_file: dict[str, set[str]]
    per_test: bool


def line_runs(coverage_file: Path, changed_lines: dict[str, list[int]], root: Path | None = None) -> LineRuns:
    """Read step 4's per-test coverage for the changed lines (see LineRuns)."""
    runs = LineRuns({path: {} for path in changed_lines}, {path: set() for path in changed_lines},
                    {path: set() for path in changed_lines}, per_test=False)  # fmt: skip
    if not coverage_file.exists():
        return runs
    data = CoverageData(str(coverage_file))
    data.read()
    runs.per_test = any(context_to_node_id(context) for context in data.measured_contexts())
    measured = relative_measured(data, root or Path.cwd())
    for path, lines in changed_lines.items():
        if path not in measured:
            continue
        wanted = set(lines)
        for line, contexts in data.contexts_by_lineno(measured[path]).items():
            tests = {t for t in map(context_to_node_id, contexts) if t}
            runs.by_file[path].update(tests)
            if line not in wanted:
                continue
            if tests:
                runs.by_line[path].setdefault(line, set()).update(tests)
            elif contexts:
                runs.at_load[path].add(line)
    return runs


def runners_by_line(
    coverage_file: Path, changed_lines: dict[str, list[int]], root: Path | None = None
) -> dict[str, dict[int, set[str]]]:
    """For each changed line, the tests that ran it (from step 4's per-test coverage)."""
    return line_runs(coverage_file, changed_lines, root).by_line


# RunTests: run these tests on the code as it is now, within a time limit in seconds;
# returns {"failed": [ids], "timed_out": bool, "seconds": float} and "box_error" when the box failed.
RunTests = Callable[[list[str], int], dict[str, Any]]


def time_limit(tests: list[str], durations: dict[str, float]) -> int:
    """The time limit of one run of these tests (see START_ALLOWANCE): measured, never guessed per test."""
    measured = sum(durations.get(test, 0.0) for test in tests)
    return math.ceil(START_ALLOWANCE + SLOWER_BY * measured)  # rounded up: never shorter than the rule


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
    durations: dict[str, float] | None = None,
    seconds_in_all: float = SECONDS_IN_ALL,
    clock: Callable[[], float] = time.monotonic,
    at_load: dict[str, set[int]] | None = None,
    tests_of_file: dict[str, set[str]] | None = None,
    already_failing: frozenset[str] | set[str] = frozenset(),
) -> list[dict[str, Any]]:
    """Each bug, one at a time, in the checked-out code; the original text is always put back.

    Which tests a bug is run against:
    - the tests that ran its line (lines_to_tests);
    - for a line that ran only while its file was being loaded (`at_load`: a decorator, a module's own statement),
      every test that ran any line of that file (`tests_of_file`): they all depend on it. 30 Nov 2026: such a bug
      was reported as "no test runs this line" (aiohttp's pull request 13176: its one planted bug removed a
      "@property"), so no test could ever be credited with catching it;
    - never a test that already fails without the bug (`already_failing`, step 4's failures): it fails with the
      bug too, and that says nothing about the bug. 30 Nov 2026: on a pull request whose change broke 4 tests, those
      4 "caught" its planted bug.
    """
    started = clock()
    results = []
    for bug in bugs:
        entry = asdict(bug)
        runners = set(lines_to_tests.get(bug.path, {}).get(bug.line, set()))
        if not runners and bug.line in (at_load or {}).get(bug.path, set()):
            runners = set((tests_of_file or {}).get(bug.path, set()))
            entry["ran_at_load"] = True
        failing = sorted(runners & set(already_failing))
        tests = sorted(runners - set(already_failing))
        entry["tests"] = tests
        if failing:
            entry["already_failing"] = failing
        if not runners:
            entry.update(outcome=NOT_RUN_NO_TEST, caught_by=[])
        elif not tests:  # only tests that already fail run this line: no test can show the bug
            entry.update(outcome=NOT_CAUGHT, caught_by=[])
        elif clock() - started > seconds_in_all:
            entry.update(outcome=NOT_RUN_LIMIT, caught_by=[])
        else:
            file = workdir / bug.path
            original = file.read_text()
            mutated = planted_source(original, bug.operator, bug.occurrence)
            if mutated is None or mutated == original:
                # Running the tests on the unchanged file would report a bug "not caught" that was never there.
                entry.update(outcome=NOT_PLANTED, caught_by=[])
                results.append(entry)
                continue
            try:
                file.write_text(mutated)
                clear_bytecode(file)
                run = run_tests(tests, time_limit(tests, durations or {}))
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


def lines_that_can_run(source: str) -> set[int] | None:
    """The lines a run can ever report: the first line of each statement, a docstring left out. None: not Python.

    A comment, a blank line, a closing bracket or the later lines of a statement that spans several lines hold
    nothing that runs by itself, so "no test runs this line" says nothing about them.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    docstrings = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if (
                isinstance(first, ast.Expr)
                and isinstance(first.value, ast.Constant)
                and isinstance(first.value.value, str)
            ):
                docstrings.add(first.lineno)
    return {node.lineno for node in ast.walk(tree) if isinstance(node, ast.stmt)} - docstrings


def gaps_and_grade(
    changed_lines: dict[str, list[int]],
    lines_to_tests: dict[str, dict[int, set[str]]],
    planted: list[dict[str, Any]],
    own: list[dict[str, str]],
    sources: dict[str, str],
    at_load: dict[str, set[int]] | None = None,
) -> tuple[list[dict[str, Any]], str]:
    """The two kinds of gap of step 6, and the one-sentence grade.

    A changed line is a gap of the first kind only when it can run at all (lines_that_can_run) and did not already
    run while its file was loaded (`at_load`: a "def" line, a decorator). 30 Nov 2026: two comment lines and a
    closing bracket were listed as lines "no test runs", and stayed listed under the tests written for the change.
    """
    gaps: list[dict[str, Any]] = []
    for path, lines in sorted(changed_lines.items()):
        text = sources.get(path, "").splitlines()
        can_run = lines_that_can_run(sources.get(path, ""))
        loaded = (at_load or {}).get(path, set())
        for line in sorted(lines):
            runs = line <= len(text) and bool(text[line - 1].strip()) and (can_run is None or line in can_run)
            if runs and line not in loaded and not lines_to_tests.get(path, {}).get(line):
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

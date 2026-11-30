"""Step 7.3, "Decide what is kept": the four gates for a written test, and the ready-to-apply patch (no AI).

WHAT this file does
    - `Candidate`: one test the agent wrote (its name, the test file it extends,
      its code, and the one sentence saying what it pins down).
    - `parse_candidate(code)`: the code must be exactly one test function.
    - `clean_problems(candidate, changed_functions)`: the "Clean" gate, read
      from the test's code without running it: it checks something (an assert,
      pytest.raises/warns, or an assert method); no waiting; no clock; no
      randomness; no reaching into private parts of the code; no fake put in
      place of the very function the change touched.
    - `decide(...)`: all four gates for every candidate, from the runs:
        Stable          loads, and passes 5 fresh runs out of 5 alone, and
                        passes together with the chosen tests (these runs
                        are made only for a test that could have a receipt;
                        any other test is dropped for its own reason, and a
                        test without them is never kept)
        Clean           as above
        Has a receipt   a change receipt (fails at its own check on the old
                        code, passes on the new) or a guard receipt (catches a
                        planted bug that no existing test catches); a test of a
                        brand-new function needs a guard receipt
        Not a duplicate no earlier kept test has the same receipts
    - `behaviour_rows(...)` (7.4): every proven difference between old and new.
    - `both_fail(...)` (7.5): candidates that fail at their own check on both.
    - `patch_for(...)` (7.6): the kept tests as a unified diff of the original
      test files, for the developer to apply or ignore.

WHY it exists
    Passing is not proof: a tool that keeps every AI-written test that passes
    also keeps tests that lock a bug in. The gates sit outside the agent and are
    applied after it has stopped, so the agent cannot argue its way past them.

WHY this particular way
    - Every rule is either a run's result or a fact read from the test's syntax
      tree, so the same candidate gets the same decision every time.
    - "Checks one behaviour" cannot be decided by a fixed rule; the agent must
      state, in one sentence, what each test pins down, and that sentence is
      shown next to the test so the reviewer judges it (page 02, 7.6).
    - A test of a function that did not exist before fails on the old code only
      because the function is missing: that is not a change receipt.

EXAMPLE (page 02's example)
    decided = decide(candidates, runs, changed_functions={"last_modified"}, new_functions=set())
    decided["test_last_modified_naive_datetime_warns"]["receipt"] -> "change"
"""

from __future__ import annotations

import ast
import difflib
from collections.abc import Collection
from dataclasses import dataclass
from typing import Any

from receipts.measure import CANNOT_LOAD, ERROR, NO_RESULT, OWN_CHECK, PASSES, outcome_of

STABLE_RUNS = 5  # page 02, 7.3: passes in 5 fresh runs out of 5

# The Clean gate's three rules (page 02, 7.3: no waiting, no clock, no chance) are about Python's standard
# library, a closed set: these are ITS functions for each, in full (Python 3.13's time, datetime, random,
# secrets, uuid and os modules), named the way a test reaches them once its own imports are resolved
# (`from time import monotonic` makes "monotonic" mean "time.monotonic"). Any function named "sleep", from any
# library, is waiting (asyncio.sleep(0) only yields, and is allowed).
_CLOCK = {f"time.{name}" for name in ("time", "time_ns", "monotonic", "monotonic_ns", "perf_counter", "perf_counter_ns",
          "process_time", "process_time_ns", "thread_time", "thread_time_ns", "localtime", "gmtime", "ctime",
          "asctime", "strftime")} | {f"datetime.{kind}.{name}" for kind in ("datetime", "date")
          for name in ("now", "today", "utcnow")}  # fmt: skip
_CHANCE_MODULES = {"random", "secrets"}  # every function of these two is chance
_CHANCE = {
    "uuid.uuid1",
    "uuid.uuid4",
    "os.urandom",
    "os.getrandom",
}  # uuid3 and uuid5 are fixed by their input
_CHECK_CALLS = {"pytest.raises", "pytest.warns", "pytest.deprecated_call"}  # pytest's own checks
# Putting a fake in place of a function: unittest.mock's patch in its forms (more below, by their names).
_FAKES = {"unittest.mock.patch", "unittest.mock.patch.object", "patch"}


@dataclass(frozen=True)
class Candidate:
    name: str  # the test function's name
    source_file: str  # the existing test file it extends, e.g. tests/test_web_response.py
    code: str  # the function's code
    pins_down: str  # one sentence: what it pins down
    target: str = ""  # the gap or claim it was written for
    round: int = 1

    @property
    def copy_file(self) -> str:
        """The copy of the source file the candidate lives in while it is checked."""
        stem = self.source_file.rsplit(".py", 1)[0]
        return f"{stem}_receipts.py"

    @property
    def node_id(self) -> str:
        return f"{self.copy_file}::{self.name}"


def parse_candidate(code: str) -> ast.FunctionDef | ast.AsyncFunctionDef:
    """The one test function the code must consist of; ValueError otherwise."""
    try:
        module = ast.parse(code)
    except SyntaxError as error:
        raise ValueError(f"the code does not parse: {error.msg} (line {error.lineno})") from error
    if len(module.body) != 1 or not isinstance(module.body[0], (ast.FunctionDef, ast.AsyncFunctionDef)):
        raise ValueError("the code must be exactly one test function, with its imports inside it")
    function = module.body[0]
    if not function.name.startswith("test_"):
        raise ValueError("the function's name must start with test_")
    return function


def _dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        inner = _dotted(node.value)
        return f"{inner}.{node.attr}" if inner else node.attr
    if isinstance(node, ast.Call):
        return _dotted(node.func)
    return ""


def _imports(function: ast.AST) -> dict[str, str]:
    """The test's own imports (they sit inside it): local name -> full name ("monotonic" -> "time.monotonic")."""
    names: dict[str, str] = {}
    for node in ast.walk(function):
        if isinstance(node, ast.Import):
            for alias in node.names:
                names[alias.asname or alias.name.split(".")[0]] = (
                    alias.name if alias.asname else alias.name.split(".")[0]
                )
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            for alias in node.names:
                names[alias.asname or alias.name] = f"{node.module}.{alias.name}"
    return names


def _resolved(name: str, imports: dict[str, str]) -> str:
    """A dotted name as the test wrote it, with its first part replaced by what the test imported under it."""
    first, _, rest = name.partition(".")
    full = imports.get(first, first)
    return f"{full}.{rest}" if rest else full


def clean_problems(candidate: Candidate, changed_functions: set[str]) -> list[str]:
    """The "Clean" gate: what is wrong with the test's code, read without running it."""
    function = parse_candidate(candidate.code)
    imports = _imports(function)
    problems = []
    has_check = False
    for node in ast.walk(function):
        if isinstance(node, ast.Assert):
            has_check = True
        if isinstance(node, ast.Call):
            name = _resolved(_dotted(node.func), imports)
            last = name.split(".")[-1]
            if name in _CHECK_CALLS or last.startswith("assert"):
                has_check = True
            if last == "sleep" and not (name == "asyncio.sleep" and _is_zero(node)):
                problems.append(f"it waits ({name})")
            if name in _CLOCK or (
                name.startswith(("datetime.", "date.")) and last in ("now", "today", "utcnow")
            ):
                problems.append(f"it reads the clock ({name})")
            if name.split(".")[0] in _CHANCE_MODULES or name in _CHANCE:
                problems.append(f"it depends on chance ({name})")
            # unittest.mock's patch and pytest-mock's mocker.patch; pytest's monkeypatch.setattr and Python's setattr.
            if name in _FAKES or name.endswith((".patch", ".patch.object")) or last == "setattr":
                target = " ".join(_literal_text(a) for a in node.args)
                if any(function_name and function_name in target for function_name in changed_functions):
                    problems.append("it replaces the very code the change touched with a fake")
        if (
            isinstance(node, ast.Attribute)
            and node.attr.startswith("_")
            and not node.attr.startswith("__")
            and not (isinstance(node.value, ast.Name) and node.value.id in ("self", "cls"))
        ):
            problems.append(f"it reaches into a private part of the code (.{node.attr})")
    if not has_check:
        problems.append("it checks nothing (no assert, pytest.raises or pytest.warns)")
    pins = candidate.pins_down.strip()
    if not pins or pins.count(". ") > 0 or len(pins) > 240:
        problems.append("it must come with exactly one short sentence saying what it pins down")
    return sorted(set(problems))


def _is_zero(call: ast.Call) -> bool:
    return bool(call.args) and isinstance(call.args[0], ast.Constant) and call.args[0].value == 0


def _literal_text(node: ast.AST) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return _dotted(node)


def calls_new_function(candidate: Candidate, new_functions: set[str]) -> bool:
    """Whether the test uses a function that did not exist before the change."""
    short = {name.split(".")[-1].split("#")[0] for name in new_functions}
    for node in ast.walk(parse_candidate(candidate.code)):
        if isinstance(node, (ast.Name, ast.Attribute)):
            word = node.id if isinstance(node, ast.Name) else node.attr
            if word in short:
                return True
    return False


def decide(
    candidates: list[Candidate],
    runs: dict[str, dict[str, Any]],
    *,
    changed_functions: set[str],
    new_functions: set[str],
) -> dict[str, dict[str, Any]]:
    """The four gates for every candidate. `runs[name]` holds what the checks found:

    new: failure text on the new code (None = passed); old: on the old code;
    stable: list of 5 alone runs (True = passed); together: passed with the chosen tests;
    caught: ids of planted bugs (from step 6's uncaught ones) this test catches.

    No `stable` means the 5 runs alone (and the run with the chosen tests) were not made: step 7 makes these
    costly runs only for a test that could have a receipt. Such a test is then judged by the other gates, so
    it is dropped for its real reason (usually "it has no receipt"), and it is never kept.
    """
    decisions: dict[str, dict[str, Any]] = {}
    kept_receipts: list[tuple[bool, frozenset[str]]] = []
    for candidate in sorted(candidates, key=lambda c: (c.round, c.name)):
        run = runs.get(candidate.name, {})
        new, old = outcome_of(run.get("new", NO_RESULT)), outcome_of(run.get("old", NO_RESULT))
        decision: dict[str, Any] = {"new": new, "old": old, "receipt": None, "kept": False}
        problems = clean_problems(candidate, changed_functions)
        # None: not run 5 times. 30 Nov 2026: read as an empty list, a test that passed before and after the change
        # (never run 5 times, as it can have no receipt) was reported as "it passed only 0 runs out of 5".
        stable_runs = run.get("stable")
        if new == NO_RESULT:
            decision["dropped"] = "the box gave no result for it"
        elif new == CANNOT_LOAD:
            decision["dropped"] = "it did not load"
        elif new != PASSES:
            decision["dropped"] = "it fails on the new code"
        elif stable_runs is not None and (len(stable_runs) < STABLE_RUNS or not all(stable_runs)):
            decision["dropped"] = f"it passed only {sum(stable_runs)} runs out of {STABLE_RUNS}"
        elif stable_runs is not None and not run.get("together", False):
            decision["dropped"] = "it fails when run together with the chosen tests"
        elif problems:
            decision["dropped"] = "; ".join(problems)
        else:
            change = old == OWN_CHECK and not calls_new_function(candidate, new_functions)
            caught = frozenset(run.get("caught", []))
            if change:
                decision["receipt"] = "change"
            elif caught:
                decision["receipt"] = "guard"
            if decision["receipt"] is None:
                decision["dropped"] = (
                    "it has no receipt: it neither fails on the old code nor catches a new bug"
                )
            elif (
                stable_runs is None
            ):  # a test is kept only after its 5 runs alone and its run with the others
                decision["dropped"] = f"it was not run {STABLE_RUNS} times alone"
            elif (change, caught) in kept_receipts:
                decision["dropped"] = "another kept test has the same receipts"
            else:
                kept_receipts.append((change, caught))
                decision["kept"] = True
                decision["caught"] = sorted(caught)
        decisions[candidate.name] = decision
    return decisions


def _first_line(text: str | None) -> str:
    if text is None:
        return "passes"
    return next((line.strip() for line in text.splitlines() if line.strip()), "fails")[:200]


def behaviour_rows(
    candidates: list[Candidate], runs: dict[str, dict[str, Any]], kept_names: Collection[str] = ()
) -> list[dict[str, str]]:
    """7.4: every proven difference between the old and the new code, from the candidates' runs.

    Two kinds of proof: it fails at its own check on the old code and passes on
    the new (a change receipt's evidence); or it passes on the old code and fails
    on the new, at its check or with an error (the code now behaves
    differently; page 02: such a test is never deleted or quietly rewritten).

    One row for each difference: two tests with the same "before" and the same
    "after" prove the same thing, so one row stays, a kept test's (`kept_names`)
    first. On aiohttp's pull request 5313 (30 Nov 2026) a kept test and a test
    dropped as its duplicate each gave a row, and the developer was asked the
    same question twice.
    """
    rows: list[dict[str, str]] = []
    for candidate in sorted(candidates, key=lambda c: c.name):
        run = runs.get(candidate.name, {})
        new, old = outcome_of(run.get("new", NO_RESULT)), outcome_of(run.get("old", NO_RESULT))
        if (old == OWN_CHECK and new == PASSES) or (old == PASSES and new in (OWN_CHECK, ERROR)):
            rows.append({
                "test": candidate.name,
                "pins_down": candidate.pins_down,
                "before": _first_line(run.get("old")),
                "after": _first_line(run.get("new")),
            })  # fmt: skip
    first: dict[tuple[str, str], dict[str, str]] = {}
    for row in sorted(
        rows, key=lambda r: r["test"] not in kept_names
    ):  # kept tests' rows first; the order kept
        first.setdefault((row["before"], row["after"]), row)
    return [row for row in rows if first[(row["before"], row["after"])] is row]


def both_fail(candidates: list[Candidate], runs: dict[str, dict[str, Any]]) -> list[Candidate]:
    """7.5: candidates that fail at their own check on both versions (usually simply wrong)."""
    found = []
    for candidate in candidates:
        run = runs.get(candidate.name, {})
        old, new = outcome_of(run.get("old", NO_RESULT)), outcome_of(run.get("new", NO_RESULT))
        if old == new == OWN_CHECK:
            found.append(candidate)
    return found


def patch_for(kept: list[Candidate], read_source: Any, *, disclosure: str = "") -> str:
    """7.6: the kept tests added to the end of their original test files, as one unified diff.

    Where the project asks contributors to say when AI was used (settings [ai]
    disclosure), its line goes above the added tests, as a comment, in each file.
    """
    by_file: dict[str, list[Candidate]] = {}
    for candidate in kept:
        by_file.setdefault(candidate.source_file, []).append(candidate)
    chunks = []
    for path in sorted(by_file):
        original = read_source(path) or ""
        note = (
            "".join(f"\n\n# {line}" for line in disclosure.strip().splitlines()) if disclosure.strip() else ""
        )
        added = note + "".join(f"\n\n{c.code.strip()}\n" for c in sorted(by_file[path], key=lambda c: c.name))
        new = original.rstrip("\n") + "\n" + added
        chunks.extend(
            difflib.unified_diff(
                original.splitlines(keepends=True), new.splitlines(keepends=True), f"a/{path}", f"b/{path}"
            )
        )
    return "".join(chunks)

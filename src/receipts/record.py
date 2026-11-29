"""Step 1, "Record": build the test map and the history from one full run.

WHAT this file does
    After every merge, the recorder runs ALL of the project's tests once, with
    coverage switched on for each test (aiohttp's own settings already do this).
    That run leaves two files, and this module turns them into Receipts' memory:

    1. `build_test_map(coverage_file, root)`: reads the coverage file and
       answers "which tests run which function". Coverage records, for every
       line, which tests ran it, as labels like
       "tests/test_web_response.py::test_last_modified_string|run". Each line
       is turned into its function (receipts.code_map), and each label into the
       test's name, giving for example:
           "aiohttp/web_response.py::StreamResponse.last_modified#setter"
               -> ["tests/test_web_response.py::test_last_modified_string", ...]
    2. `read_junit(junit_file)`: reads the test report and gives each test's
       result: "passed", "failed", "error" or "skipped".
       `add_to_history(history, run)` keeps the last 50 full runs, storing only
       the tests that did not pass (a passing test needs no entry).

WHY it exists
    Step 3 chooses tests by looking the changed functions up in the test map.
    Step 5 asks "has this test failed before?" by looking in the history.
    Both read what this module writes.

WHY this particular way
    - The test is named by its pytest node id, built the same way from both
      files, so a name in the map and a name in the history always match. The
      label's last part ("|setup", "|run", "|teardown") is dropped: a line run
      while setting up a test's fixtures is still run because of that test.
    - Lines with an empty label ran while the package was being imported,
      outside any test; they say nothing about which test uses them.
    - Only files of the package itself are mapped (for aiohttp, "aiohttp/"):
      a change to a test file is handled by step 3's rule "changed tests always
      run", not by the map.
    - A file listed in the coverage data but missing from `root` is counted and
      skipped instead of stopping the recorder; the count is kept in the map.
    - Tests are stored once in a list and the map refers to them by position,
      so the map stays small (aiohttp has over 5,000 tests, and a common
      function is run by thousands of them).

EXAMPLE
    test_map = build_test_map(Path(".coverage"), Path("."), package_prefix="aiohttp/")
    results = read_junit(Path("junit.xml"))
    history = add_to_history(previous_history, {"commit": sha, "results": results})
"""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from coverage import CoverageData

from receipts.code_map import enclosing_function, function_spans

HISTORY_LENGTH = 50
TEST_PHASES = ("setup", "run", "teardown")


def context_to_node_id(context: str) -> str | None:
    """The test's node id from a coverage label, or None for code run outside any test.

    "tests/test_x.py::test_y[a]|run" -> "tests/test_x.py::test_y[a]"
    ""                              -> None (run while importing, before any test)
    """
    if not context:
        return None
    test, _, phase = context.rpartition("|")
    if test and phase in TEST_PHASES:
        return test
    return context


def build_test_map(coverage_file: Path, root: Path, *, package_prefix: str) -> dict[str, Any]:
    """Which tests run which function, from one coverage file recorded per test."""
    data = CoverageData(str(coverage_file))
    data.read()
    test_names: set[str] = set()
    functions: dict[str, set[str]] = defaultdict(set)
    missing_sources: list[str] = []

    for measured in sorted(data.measured_files()):
        relative = _relative(measured, root)
        if not (relative.startswith(package_prefix) and relative.endswith(".py")):
            continue
        source_path = root / relative
        if not source_path.exists():
            missing_sources.append(relative)
            continue
        spans = function_spans(source_path.read_text())
        for line, contexts in data.contexts_by_lineno(measured).items():
            tests = {test for test in map(context_to_node_id, contexts) if test}
            if not tests:
                continue
            functions[f"{relative}::{enclosing_function(spans, line)}"].update(tests)
            test_names.update(tests)

    ordered_tests = sorted(test_names)
    position = {name: index for index, name in enumerate(ordered_tests)}
    return {
        "format": 1,
        "package_prefix": package_prefix,
        "tests": ordered_tests,
        "functions": {key: sorted(position[t] for t in tests) for key, tests in sorted(functions.items())},
        "missing_sources": missing_sources,
    }


def relative_measured(data: CoverageData, root: Path) -> dict[str, str]:
    """Each file coverage measured, under its path relative to the project (it may have recorded absolute ones).

    Every step that asks "did this test run a changed line?" compares coverage's
    files with git's relative paths; this makes the answer the same whether or not
    the project's coverage settings ask for relative paths.
    """
    return {_relative(measured, root): measured for measured in data.measured_files()}


def lookup_tests(test_map: dict[str, Any], function_key: str) -> list[str]:
    """The names of the tests that ran a function, for example "aiohttp/web_response.py::X.y"."""
    return [test_map["tests"][index] for index in test_map["functions"].get(function_key, [])]


def _relative(path: str, root: Path) -> str:
    """Coverage stores paths relative to the project when it is set up that way
    (aiohttp sets relative_files = true); otherwise make the absolute path relative."""
    candidate = Path(path)
    if not candidate.is_absolute():
        return candidate.as_posix()
    try:
        return candidate.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return candidate.as_posix()


def node_id(testcase: ElementTree.Element) -> str:
    """Rebuild pytest's node id from a JUnit <testcase> written in pytest's "xunit1" form.

    <testcase classname="tests.test_web_response" name="test_x" file="tests/test_web_response.py">
        -> "tests/test_web_response.py::test_x"
    A test inside a class has the class at the end of classname:
    classname="tests.test_client.TestSession" -> "tests/test_client.py::TestSession::test_x"
    A file that failed to import is one entry with an empty classname:
    classname="" name="tests.test_x" (file="tests/test_x.py" or none) -> "tests/test_x.py"
    """
    file = testcase.get("file", "")
    name = testcase.get("name", "")
    classname = testcase.get("classname", "")
    if not classname and name:
        # A file that could not even be collected (it failed to import): pytest writes classname="" and the
        # module's dotted name, "tests.test_x" (with or without the file); its node id is the file itself.
        return file or name.replace(".", "/") + ".py"
    module = file[:-3].replace("/", ".") if file.endswith(".py") else ""
    inner = classname[len(module) + 1 :] if module and classname.startswith(module + ".") else ""
    parts = [file] + (inner.split(".") if inner else []) + [name]
    return "::".join(parts)


def read_junit(junit_file: Path) -> dict[str, str]:
    """Each test's result from a JUnit file: "passed", "failed", "error" or "skipped"."""
    results: dict[str, str] = {}
    for testcase in ElementTree.parse(junit_file).iter("testcase"):
        tags = {child.tag for child in testcase}
        if "error" in tags:
            outcome = "error"
        elif "failure" in tags:
            outcome = "failed"
        elif "skipped" in tags:
            outcome = "skipped"  # includes expected failures (xfail), which pytest reports as skipped
        else:
            outcome = "passed"
        results[node_id(testcase)] = outcome
    return results


def read_durations(junit_file: Path) -> dict[str, float]:
    """Each test's time in seconds, as pytest wrote it into the JUnit file (page 02, 1.3: how long each took).

    Each test under its full name, parameters included, the way coverage names
    the tests that ran a line (step 6 looks the times up by those names); a name
    that appears twice has its times added up.
    """
    durations: dict[str, float] = {}
    for testcase in ElementTree.parse(junit_file).iter("testcase"):
        try:
            seconds = float(testcase.get("time") or 0.0)
        except ValueError:
            continue
        name = node_id(testcase)
        durations[name] = durations.get(name, 0.0) + seconds
    return durations


def add_to_history(history: list[dict[str, Any]], run: dict[str, Any]) -> list[dict[str, Any]]:
    """Add one full run to the history and keep only the newest 50.

    A run is stored as its commit, its totals, and only the tests that did not
    pass or skip, because those are what step 5 looks for.
    """
    results: dict[str, str] = run["results"]
    totals: dict[str, int] = defaultdict(int)
    for outcome in results.values():
        totals[outcome] += 1
    entry = {
        "commit": run["commit"],
        "totals": dict(sorted(totals.items())),
        "not_passed": {
            test: outcome for test, outcome in sorted(results.items()) if outcome in ("failed", "error")
        },
    }
    return (history + [entry])[-HISTORY_LENGTH:]

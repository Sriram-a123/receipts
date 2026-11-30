"""Step 3, "Choose tests": which tests to run for a pull request, each with its reason.

WHAT this file does
    `choose_tests(changes, test_map, history, sources, always_run, widen)` applies
    page 02's rules to every changed file (the first rule that fits), then adds
    the tests that always run, and returns a `Choice`:
      - either "every test" with the reasons that forced it,
      - or a set of pytest targets (a test's node id, a test file or a test
        folder), each with the reasons it was chosen.

    The rules, per kind of changed file (from receipts.changes):
      code, lines inside functions -> the tests that ran those functions (test map)
      code, lines outside every function, or a brand-new function, or a new or
            deleted file -> the tests that ran any function of that file, or of a
            file that imports it
      shared test setup            -> every test in that folder
      a test file                  -> the tests in it (the file itself)
      a data file that tests read  -> the tests in the same folder
      a file on the project's run_everything list, or not recognised -> every test
      a file on the project's no_tests_read list -> none
    Always added: tests that failed on the main code in the last 50 full runs,
    tests with no entry in the map yet, and the project's own always-run list.

WHY it exists
    A test can only behave differently if it runs the changed code. Running just
    those tests is what makes a pull request's checks fast. The fixed rules cover
    what a coverage recording cannot see (data files, settings, shared setup,
    dependencies, C code), and every one of them leans towards MORE tests.

WHY this particular way
    - No AI: in ByteDance's comparison a model reading the diff found 54.6% of the
      affected tests, while a runtime map found 84.5%. A step whose mistakes let
      broken code through must not guess.
    - Every chosen target carries readable reasons, so the comment can say
      "68 run the changed function; 25 always run" and a person can check any pick.
    - "Uses it" means a direct import inside the package (one level), read with
      Python's parser from the pull request's own code.
    - `widen` comes from step 10: after a miss, the choice widens by itself, one
      level at a time: 1 = treat every changed code file by its file rule,
      2 = every test. It stays wide until a person has looked.

EXAMPLE (page 02's pull request: ten lines inside the last_modified setter)
    choice = choose_tests(changes, test_map, history, sources, always_run=[])
    choice.everything -> False
    choice.targets["tests/test_web_response.py::test_last_modified_string"]
        -> ["runs aiohttp/web_response.py::StreamResponse.last_modified#setter"]
"""

from __future__ import annotations

import ast
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

from receipts.changes import (
    CODE,
    EVERYTHING,
    NO_TESTS,
    OTHER,
    SHARED_SETUP,
    TEST,
    TEST_DATA,
    Changes,
    folders_of_tests,
)

EVERY_TEST_REASONS = {
    EVERYTHING: "is on the project's run_everything list",
    # Not "outside the package": a C source such as aiohttp/_cparser.pxd sits inside the package's folder.
    OTHER: "is neither the package's Python code, nor a test, nor on the no_tests_read list, so it can affect anything",
}


@dataclass
class Choice:
    everything: bool = False
    reasons_for_everything: list[str] = field(default_factory=list)
    targets: dict[str, list[str]] = field(default_factory=lambda: defaultdict(list))

    def add(self, target: str, reason: str) -> None:
        if reason not in self.targets[target]:
            self.targets[target].append(reason)

    def run_everything(self, reason: str) -> None:
        self.everything = True
        self.reasons_for_everything.append(reason)

    def pytest_targets(self) -> list[str]:
        """What to pass to pytest: nothing extra means every test."""
        return [] if self.everything else sorted(self.targets)


def import_root(package_prefix: str) -> str:
    """The folder that imports start from: the one above the package ("" for "aiohttp/", "src" for "src/receipts/")."""
    parent = PurePosixPath(package_prefix.strip("/")).parent.as_posix()
    return "" if parent == "." else parent


def module_name(path: str, root: str = "") -> str:
    """'aiohttp/web_response.py' -> 'aiohttp.web_response'; 'aiohttp/__init__.py' -> 'aiohttp'.

    root: the folder imports start from (import_root), left out of the name:
    'src/receipts/cli.py' with root 'src' -> 'receipts.cli'.
    """
    if root and path.startswith(root.rstrip("/") + "/"):
        path = path[len(root.rstrip("/")) + 1 :]
    parts = list(PurePosixPath(path).with_suffix("").parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def imported_modules(path: str, source: str, root: str = "") -> set[str]:
    """The modules a file imports, with relative imports resolved ('from .x import y')."""
    package_parts = module_name(path, root).split(".")
    if not path.endswith("__init__.py"):
        package_parts = package_parts[:-1]
    found: set[str] = set()
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):  # a file that does not parse imports nothing that can be read
        return found
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                base = package_parts[: len(package_parts) - (node.level - 1)]
                prefix = ".".join(base + ([node.module] if node.module else []))
            else:
                prefix = node.module or ""
            found.add(prefix)
            # "from . import web_response" imports a module named by the alias.
            found.update(f"{prefix}.{alias.name}" for alias in node.names)
    return found


def importers_of(path: str, sources: dict[str, str], root: str = "") -> list[str]:
    """Files of the package that import the given file directly (root: see import_root)."""
    target = module_name(path, root)
    return sorted(
        other
        for other, source in sources.items()
        if other != path and target in imported_modules(other, source, root)
    )


def _tests_of_file(test_map: dict[str, Any], path: str) -> set[str]:
    prefix = f"{path}::"
    found: set[str] = set()
    for key, indices in test_map["functions"].items():
        if key.startswith(prefix):
            found.update(test_map["tests"][i] for i in indices)
    return found


def _folder(path: str, test_folders: frozenset[str]) -> str:
    """The nearest folder above the file that the test map knows tests in (its own folder, or an ancestor).

    Shared setup or test data can sit in a folder with no tests of its own (a
    data folder inside tests/): the tests that use it live above it.
    """
    folder = PurePosixPath(path).parent
    while str(folder) not in (".", ""):
        if any(known == str(folder) or known.startswith(str(folder) + "/") for known in test_folders):
            return str(folder)
        folder = folder.parent
    return "."


def choose_tests(
    changes: Changes,
    test_map: dict[str, Any],
    history: list[dict[str, Any]],
    sources: dict[str, str],
    *,
    always_run: list[str],
    widen: int = 0,
    root: str = "",
) -> Choice:
    """The tests to run, each with its reasons (root: the folder imports start from, see import_root)."""
    choice = Choice()
    test_folders = folders_of_tests(test_map)
    if widen >= 2:
        choice.run_everything("a recent miss widened the choice to every test")

    for changed in changes.files:
        kind = changed.kind
        if kind == NO_TESTS:
            continue
        if kind in EVERY_TEST_REASONS:
            choice.run_everything(f"{changed.path} {EVERY_TEST_REASONS[kind]}")
            continue
        if kind == TEST:
            if changed.status != "D":
                choice.add(changed.path, "changed test file: its tests always run")
            continue
        if kind in (SHARED_SETUP, TEST_DATA):
            what = "shared test setup" if kind == SHARED_SETUP else "a data file that tests read"
            choice.add(
                _folder(changed.path, test_folders), f"{changed.path} is {what}: every test in its folder"
            )
            continue
        if kind == CODE:
            mapped_path = changed.old_path or changed.path
            file_rule = (
                widen >= 1
                or changed.outside_functions
                or bool(changed.new_functions)
                or changed.status in ("A", "D")
            )
            for function in sorted(changed.functions):
                key = f"{mapped_path}::{function}"
                for index in test_map["functions"].get(key, []):
                    choice.add(test_map["tests"][index], f"runs {key}")
            if file_rule:
                why = "a change outside functions, a new function or a new file" if widen < 1 else "widened"
                for test in _tests_of_file(test_map, mapped_path):
                    choice.add(test, f"runs code in {mapped_path} ({why})")
                for importer in importers_of(changed.path, sources, root):
                    for test in _tests_of_file(test_map, importer):
                        choice.add(test, f"runs code in {importer}, which imports {changed.path}")

    # Always run (page 02, step 3.2).
    failed_before: dict[str, int] = defaultdict(int)
    for run in history:
        for test in run.get("not_passed", {}):
            failed_before[test] += 1
    for test, times in sorted(failed_before.items()):
        choice.add(test, f"failed on the main code in {times} of the last {len(history)} full runs")
    for test in test_map.get("unmapped_tests", []):
        choice.add(
            test, "always run: runs none of the package's own code, so the map cannot tie it to a change"
        )
    for test in always_run:
        choice.add(test, "on the project's always-run list")
    return choice

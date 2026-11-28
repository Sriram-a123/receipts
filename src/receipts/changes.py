"""Step 2, "Find what changed": which files, lines and functions a pull request changes.

WHAT this file does
    `find_changes(repo, base, head, package_prefix)` compares two commits with
    git and returns, for every changed file:
      - its kind (see `file_kind`): the project's own code, a test, shared test
        setup, a data file that tests read, dependencies or settings, C code,
        documentation, or "unknown";
      - for the project's own Python files, the functions the changed lines sit
        in, on both sides: lines added or changed are looked up in the NEW
        version of the file, lines removed in the OLD version, so a deletion is
        counted too;
      - whether any changed line sits outside every function ("<module>"), and
        which functions are brand new (absent from the old version).

WHY it exists
    Every later step is aimed at the change and nothing else: step 3 chooses
    tests for these functions, step 5 asks whether a failed test ran these
    lines, step 6 plants bugs in these lines. Getting this list right is what
    keeps the rest of the work small and correct.

WHY this particular way
    - `base` is the state of the main code that the newest test map was made
      from (page 02, step 2.1), not necessarily the pull request's own starting
      point: the map only describes that state, so anything merged since then
      counts as changed. An old map can make the choice wider, never narrower.
    - git's own diff with zero lines of context ("-U0") gives exact line numbers
      for every edit ("hunk").
    - Lines are turned into functions by receipts.code_map, the same rule step 1
      used to build the map, so the names always match.
    - A file's kind is decided by fixed path rules, checked in a fixed order;
      anything not recognised is "unknown", which step 3 treats as "could affect
      anything". Every uncertain case leans towards running more tests.

EXAMPLE (page 02's pull request)
    changes = find_changes(Path("."), base="1290e69", head="3f9c2ab", package_prefix="aiohttp/")
    changes.files[0].path      -> "aiohttp/web_response.py"
    changes.files[0].kind      -> "code"
    changes.files[0].functions -> {"StreamResponse.last_modified#setter"}
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from receipts.code_map import MODULE, enclosing_function, function_spans

# The kinds of file step 3 treats differently.
CODE = "code"  # the project's own Python code
TEST = "test"  # a test file
SHARED_SETUP = "shared_setup"  # conftest.py, or a helper module inside the tests folder
TEST_DATA = "test_data"  # a non-Python file inside the tests folder (tests read it)
DEPENDENCIES_OR_SETTINGS = "dependencies_or_settings"
C_CODE = "c_code"
DOCUMENTATION = "documentation"
CI_CONFIG = "ci_config"  # files under .github/ other than Receipts' own settings: no test reads them
UNKNOWN = "unknown"

_SETTINGS_NAMES = {
    "setup.py", "setup.cfg", "pyproject.toml", "pytest.ini", "tox.ini", "MANIFEST.in", "Makefile",
    "noxfile.py",
}  # fmt: skip
_C_SUFFIXES = {".c", ".h", ".pyx", ".pxd"}
_DOC_SUFFIXES = {".rst", ".md", ".txt"}
_DOC_FOLDERS = ("docs/", "CHANGES/")
_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


@dataclass
class ChangedFile:
    path: str
    status: str  # git's letter: A added, M modified, D deleted, R renamed
    kind: str
    old_path: str | None = None  # for a renamed file, its old name
    added_lines: list[int] = field(default_factory=list)  # line numbers in the new version
    removed_lines: list[int] = field(default_factory=list)  # line numbers in the old version
    functions: set[str] = field(default_factory=set)  # functions containing changed lines (both sides)
    outside_functions: bool = False  # some changed line is outside every function
    new_functions: set[str] = field(default_factory=set)  # functions that did not exist before


@dataclass
class Changes:
    base: str
    head: str
    files: list[ChangedFile]

    def changed_lines_of_code(self) -> int:
        """Changed lines in the project's own code, both sides (page 02: step 7 skips very large changes)."""
        return sum(len(f.added_lines) + len(f.removed_lines) for f in self.files if f.kind == CODE)


def file_kind(path: str, package_prefix: str) -> str:
    """The kind of a changed file, by fixed path rules checked in this order."""
    pure = PurePosixPath(path)
    name, suffix = pure.name, pure.suffix
    in_tests = path.startswith("tests/") or "/tests/" in path
    if name == "conftest.py":
        return SHARED_SETUP
    if in_tests:
        if suffix != ".py":
            return TEST_DATA
        if name.startswith("test_") or name.endswith("_test.py"):
            return TEST
        return SHARED_SETUP  # a helper module that tests import
    if suffix in _C_SUFFIXES or path.startswith("vendor/"):
        return C_CODE
    if path.startswith(package_prefix) and suffix == ".py":
        return CODE
    # Receipts' own settings decide how the box runs tests, so a change to them can affect anything.
    # Other files under .github/ (workflows, templates, bot settings) are read by no test: on 28 Nov
    # 2026 a pull request on the copy of aiohttp ran every test only because workflow files had
    # changed on the main code since the newest record; none of them can change a test's result.
    if path == ".github/receipts.toml":
        return DEPENDENCIES_OR_SETTINGS
    if path.startswith(".github/"):
        return CI_CONFIG
    if name in _SETTINGS_NAMES or path.startswith("requirements/"):
        return DEPENDENCIES_OR_SETTINGS
    if path.startswith(_DOC_FOLDERS) or (suffix in _DOC_SUFFIXES and "/" not in path):
        return DOCUMENTATION
    return UNKNOWN


def _git(repo: Path, *args: str) -> str:
    completed = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=False)
    if completed.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {completed.stderr.strip()}")
    return completed.stdout


def _hunk_lines(diff_text: str) -> tuple[list[int], list[int]]:
    """Removed (old side) and added (new side) line numbers from a zero-context diff."""
    removed: list[int] = []
    added: list[int] = []
    for line in diff_text.splitlines():
        match = _HUNK.match(line)
        if not match:
            continue
        old_start, old_count, new_start, new_count = match.groups()
        old_n = 1 if old_count is None else int(old_count)
        new_n = 1 if new_count is None else int(new_count)
        removed.extend(range(int(old_start), int(old_start) + old_n))
        added.extend(range(int(new_start), int(new_start) + new_n))
    return removed, added


def _function_names(spans_source: str | None) -> set[str]:
    if spans_source is None:
        return set()
    return {span.name for span in function_spans(spans_source)}


def find_changes(repo: Path, *, base: str, head: str, package_prefix: str) -> Changes:
    """Everything step 3 needs to know about what changed between two commits."""
    status_lines = _git(repo, "diff", "--name-status", "-M", base, head).splitlines()
    files: list[ChangedFile] = []
    for status_line in status_lines:
        parts = status_line.split("\t")
        status = parts[0][0]
        old_path, path = (parts[1], parts[2]) if status in ("R", "C") else (None, parts[1])
        changed = ChangedFile(
            path=path, status=status, kind=file_kind(path, package_prefix), old_path=old_path
        )
        old_name = old_path or path
        diff_text = _git(repo, "diff", "-U0", "-M", base, head, "--", *({old_name, path}))
        changed.removed_lines, changed.added_lines = _hunk_lines(diff_text)
        if changed.kind == CODE:
            old_source = None if status == "A" else _git(repo, "show", f"{base}:{old_name}")
            new_source = None if status == "D" else _git(repo, "show", f"{head}:{path}")
            for source, lines in ((old_source, changed.removed_lines), (new_source, changed.added_lines)):
                if source is None:
                    continue
                spans = function_spans(source)
                for line in lines:
                    function = enclosing_function(spans, line)
                    if function == MODULE:
                        changed.outside_functions = True
                    else:
                        changed.functions.add(function)
            changed.new_functions = _function_names(new_source) - _function_names(old_source)
        files.append(changed)
    return Changes(base=base, head=head, files=files)

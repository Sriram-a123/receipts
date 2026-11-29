"""Step 2, "Find what changed": which files, lines and functions a pull request changes.

WHAT this file does
    `find_changes(repo, base, head, package_prefix)` compares two commits with
    git and returns, for every changed file:
      - its kind (see `file_kind`): the project's own code, a test, shared test
        setup, a data file that tests read, a file on the project's
        run_everything list, a file on its no_tests_read list, or "other";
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
    - A file's kind is decided by fixed rules, checked in a fixed order, from
      pytest's own naming, the folders of tests the test map knows, and the
      project's own two lists; anything not recognised is "other", which step 3
      treats as "could affect anything". Every uncertain case leans towards
      running more tests.

EXAMPLE (page 02's pull request)
    changes = find_changes(Path("."), base="1290e69", head="3f9c2ab", package_prefix="aiohttp/")
    changes.files[0].path      -> "aiohttp/web_response.py"
    changes.files[0].kind      -> "code"
    changes.files[0].functions -> {"StreamResponse.last_modified#setter"}
"""

from __future__ import annotations

import fnmatch
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from receipts.code_map import MODULE, enclosing_function, function_spans

# The kinds of file step 3 treats differently (page 02, 2.4 and 3.1).
CODE = "code"  # the project's own Python code (under package_prefix)
TEST = "test"  # a test file (pytest's naming: test_*.py or *_test.py)
SHARED_SETUP = "shared_setup"  # conftest.py, or any other Python file in a folder of tests
TEST_DATA = "test_data"  # a non-Python file in a folder of tests (tests read it)
NO_TESTS = "no_tests_read"  # on the project's no_tests_read list (documentation and the like)
EVERYTHING = "run_everything"  # on the project's run_everything list (dependencies, test settings)
OTHER = "other"  # anything not recognised: "could affect anything", so every test runs

DEFAULT_TEST_FOLDERS = frozenset({"tests"})  # used only when there is no test map to learn them from
_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")  # git's "-U0" edit header


def matches(path: str, pattern: str) -> bool:
    """Whether a path matches a settings pattern, read the way .gitignore reads them.

    "docs/" is a folder at any depth; a pattern with a "/" inside or at the start
    ("tests/data/", ".github/receipts.toml", "/*.rst") is anchored at the top and
    matched part by part, so "/*.rst" means top-level .rst files only; a pattern
    without one ("*.lock", "setup.py") matches the file's name anywhere.
    """
    anchored = pattern.startswith("/") or "/" in pattern.strip("/")
    body = pattern.strip("/")
    if pattern.endswith("/"):
        return path.startswith(body + "/") if anchored else f"/{body}/" in f"/{path}"
    if anchored:
        parts, wanted = path.split("/"), body.split("/")
        return len(parts) == len(wanted) and all(fnmatch.fnmatchcase(p, w) for p, w in zip(parts, wanted))
    return fnmatch.fnmatchcase(PurePosixPath(path).name, pattern)


def folders_of_tests(test_map: dict | None) -> frozenset[str]:
    """The folders that hold test files, learned from the tests the map knows (none known: "tests")."""
    if not test_map:
        return DEFAULT_TEST_FOLDERS
    names = list(test_map.get("tests", [])) + list(test_map.get("unmapped_tests", []))
    folders = {str(PurePosixPath(name.split("::")[0]).parent) for name in names}
    folders.discard(".")
    return frozenset(folders) or DEFAULT_TEST_FOLDERS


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


def file_kind(
    path: str,
    package_prefix: str,
    *,
    run_everything: list[str] | tuple[str, ...] = (),
    no_tests_read: list[str] | tuple[str, ...] = (),
    test_folders: frozenset[str] = DEFAULT_TEST_FOLDERS,
) -> str:
    """The kind of a changed file, by these rules, in this order (the first that fits wins).

    1. on the project's run_everything list -> every test (checked first, so a
       project can name any file, even inside its tests, as "can affect anything")
    2. conftest.py -> shared test setup (pytest's own convention)
    3. in a folder of tests: test_*.py / *_test.py -> a test; other .py -> shared
       setup; anything else -> a data file that tests read
    4. test_*.py / *_test.py anywhere else -> a test (pytest's naming)
    5. on the project's no_tests_read list -> no test reads it
    6. a .py file under the package -> the project's own code
    7. anything else -> "other": could affect anything, so every test runs
    The two lists are the project's own (proposed by `receipts setup`, corrected
    by a person), so no file name is guessed by Receipts itself.
    """
    pure = PurePosixPath(path)
    name, suffix = pure.name, pure.suffix
    if any(matches(path, pattern) for pattern in run_everything):
        return EVERYTHING
    if name == "conftest.py":
        return SHARED_SETUP
    is_test_name = suffix == ".py" and (name.startswith("test_") or name.endswith("_test.py"))
    parent = str(pure.parent)
    if any(parent == folder or parent.startswith(folder + "/") for folder in test_folders):
        if suffix != ".py":
            return TEST_DATA
        return TEST if is_test_name else SHARED_SETUP
    if is_test_name:
        return TEST
    if any(matches(path, pattern) for pattern in no_tests_read):
        return NO_TESTS
    if path.startswith(package_prefix) and suffix == ".py":
        return CODE
    return OTHER


def _git(repo: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, errors="replace", check=False
    )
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


def find_changes(
    repo: Path,
    *,
    base: str,
    head: str,
    package_prefix: str,
    run_everything: list[str] | tuple[str, ...] = (),
    no_tests_read: list[str] | tuple[str, ...] = (),
    test_folders: frozenset[str] = DEFAULT_TEST_FOLDERS,
) -> Changes:
    """Everything step 3 needs to know about what changed between two commits."""
    # NUL-separated (-z): names come back exactly as they are, never quoted or escaped (git quotes names with
    # letters outside ASCII, tabs or quotes in the plain form).
    fields = _git(repo, "diff", "-z", "--name-status", "-M", base, head).split("\0")
    entries: list[tuple[str, str | None, str]] = []
    index = 0
    while index < len(fields) and fields[index]:
        status = fields[index][0]
        if status in ("R", "C"):
            entries.append((status, fields[index + 1], fields[index + 2]))
            index += 3
        else:
            entries.append((status, None, fields[index + 1]))
            index += 2
    files: list[ChangedFile] = []
    for status, old_path, path in entries:
        kind = file_kind(path, package_prefix, run_everything=run_everything, no_tests_read=no_tests_read,
                         test_folders=test_folders)  # fmt: skip
        changed = ChangedFile(path=path, status=status, kind=kind, old_path=old_path)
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

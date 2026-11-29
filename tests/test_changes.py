"""Tests for step 2, "Find what changed".

WHAT is tested, and WHY
    - On a REAL aiohttp change (pull request 14490, aiohttp/http_parser.py
      before and after, recorded in tests/fixtures/pr_14490_http_parser), step 2
      must name the two methods it changed, _DecompressStage.__init__ and
      _DecompressStage.decompress, and must notice that it also changed lines
      outside every function (a new module constant and the class's __slots__).
      Missing either would make step 3 choose too few tests.
    - A deleted function must still count as changed: its lines exist only in
      the old version, so they must be looked up there.
    - Every kind of file must be sorted as page 02 describes, and anything not
      recognised must be "unknown" (step 3 then runs every test).
The git repositories are built in a temporary folder with real git commands.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from receipts.changes import (
    CODE,
    EVERYTHING,
    NO_TESTS,
    OTHER,
    SHARED_SETUP,
    TEST,
    TEST_DATA,
    file_kind,
    find_changes,
    folders_of_tests,
    matches,
)

FIXTURE = Path(__file__).parent / "fixtures" / "pr_14490_http_parser"
GIT_ENV = {
    **os.environ,
    "GIT_AUTHOR_NAME": "test",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "test",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
}


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, env=GIT_ENV
    ).stdout.strip()


def _commit(repo: Path, files: dict[str, str | None], message: str) -> str:
    for name, text in files.items():
        path = repo / name
        if text is None:
            path.unlink()
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    _git(tmp_path, "init", "-q", "-b", "main")
    return tmp_path


def test_a_real_aiohttp_change(repo: Path):
    base = _commit(
        repo,
        {"aiohttp/http_parser.py": (FIXTURE / "before.py").read_text(), "THREAT_MODEL.md": "old\n"},
        "base",
    )
    head = _commit(
        repo,
        {"aiohttp/http_parser.py": (FIXTURE / "after.py").read_text(), "THREAT_MODEL.md": "new\n"},
        "the change of pull request 14490",
    )
    changes = find_changes(repo, base=base, head=head, package_prefix="aiohttp/", no_tests_read=NO_TESTS_READ)
    by_path = {f.path: f for f in changes.files}
    parser = by_path["aiohttp/http_parser.py"]
    assert parser.kind == CODE
    assert {"_DecompressStage.__init__", "_DecompressStage.decompress"} <= parser.functions
    assert parser.outside_functions is True  # the new constant and the class's __slots__ line
    assert by_path["THREAT_MODEL.md"].kind == NO_TESTS
    assert changes.changed_lines_of_code() == len(parser.added_lines) + len(parser.removed_lines) > 0


def test_a_deleted_function_still_counts_as_changed(repo: Path):
    before = "def kept():\n    return 1\n\n\ndef removed():\n    return 2\n"
    after = "def kept():\n    return 1\n"
    base = _commit(repo, {"aiohttp/mod.py": before}, "base")
    head = _commit(repo, {"aiohttp/mod.py": after}, "remove a function")
    changed = find_changes(repo, base=base, head=head, package_prefix="aiohttp/").files[0]
    assert "removed" in changed.functions
    assert "kept" not in changed.functions


def test_a_new_function_is_reported_as_new(repo: Path):
    base = _commit(repo, {"aiohttp/mod.py": "def old():\n    return 1\n"}, "base")
    head = _commit(
        repo, {"aiohttp/mod.py": "def old():\n    return 1\n\n\ndef fresh():\n    return 2\n"}, "add"
    )
    changed = find_changes(repo, base=base, head=head, package_prefix="aiohttp/").files[0]
    assert changed.new_functions == {"fresh"}


def test_a_pull_request_with_a_syntax_error_is_read_not_refused(repo: Path):
    # Exactly when the tests matter most: the file cannot be read for functions, so every changed line of it
    # counts as outside functions, and step 3 runs all of the file's tests.
    base = _commit(repo, {"aiohttp/mod.py": "def kept():\n    return 1\n"}, "base")
    head = _commit(repo, {"aiohttp/mod.py": "def kept(:\n    return 1\n"}, "a typo")
    changed = find_changes(repo, base=base, head=head, package_prefix="aiohttp/").files[0]
    assert changed.kind == CODE and changed.outside_functions is True


def test_names_with_letters_outside_ascii_are_read_exactly(repo: Path):
    # git quotes such names in its plain output ("tests/caf\303\251.txt"); read with -z they are exact.
    base = _commit(repo, {"README.rst": "x\n"}, "base")
    head = _commit(repo, {"tests/café.txt": "data\n", "aiohttp/naïve.py": "X = 1\n"}, "add two files")
    found = {
        f.path: f.kind for f in find_changes(repo, base=base, head=head, package_prefix="aiohttp/").files
    }
    assert found == {"tests/café.txt": TEST_DATA, "aiohttp/naïve.py": CODE}


# aiohttp's own lists, as `receipts setup` proposes them for the copy (.github/receipts.toml).
RUN_EVERYTHING = ["setup.py", "setup.cfg", "pyproject.toml", "pytest.ini", "requirements/", ".github/receipts.toml",
                  "Makefile", "MANIFEST.in", ".coveragerc.toml"]  # fmt: skip
NO_TESTS_READ = ["docs/", "CHANGES/", "*.rst", "*.md", ".github/"]


@pytest.mark.parametrize(
    ("path", "kind"),
    [
        ("aiohttp/web_response.py", CODE),
        ("tests/test_web_response.py", TEST),
        ("tests/conftest.py", SHARED_SETUP),
        ("tests/autobahn/helpers.py", SHARED_SETUP),
        ("tests/sample.txt", TEST_DATA),
        ("tests/data/notes.rst", TEST_DATA),  # in a folder of tests: tests may read it, whatever its name
        ("requirements/test.txt", EVERYTHING),
        ("setup.py", EVERYTHING),
        (".github/receipts.toml", EVERYTHING),  # run_everything is checked before no_tests_read
        (".github/workflows/ci-cd.yml", NO_TESTS),
        ("aiohttp/_http_parser.pyx", OTHER),
        ("vendor/llhttp/src/api.c", OTHER),
        ("docs/client.rst", NO_TESTS),
        ("CHANGES/14490.bugfix.rst", NO_TESTS),
        ("README.rst", NO_TESTS),
        ("tools/gen.py", OTHER),
        ("examples/server.py", OTHER),
    ],
)
def test_file_kinds(path: str, kind: str):
    assert file_kind(path, "aiohttp/", run_everything=RUN_EVERYTHING, no_tests_read=NO_TESTS_READ) == kind


def test_without_the_projects_lists_anything_unrecognised_runs_every_test():
    assert file_kind("README.rst", "aiohttp/") == OTHER
    assert file_kind("setup.py", "aiohttp/") == OTHER


def test_patterns_are_read_like_gitignore():
    assert matches("docs/a/b.rst", "docs/") and matches("x/docs/b.rst", "docs/")
    assert matches("tests/data/x.json", "tests/data/") and not matches(
        "other/tests/data/x.json", "tests/data/"
    )
    assert matches("deep/README.rst", "*.rst") and not matches("aiohttp/x.py", "*.rst")
    assert matches(".github/receipts.toml", ".github/receipts.toml") and not matches("a/.github/receipts.toml",
                                                                                     ".github/receipts.toml")  # fmt: skip


def test_folders_of_tests_come_from_the_map():
    test_map = {"tests": ["aiohttp/tests/test_x.py::test_a", "tests/unit/test_y.py::test_b"],
                "unmapped_tests": ["tests/test_z.py::test_c"]}  # fmt: skip
    folders = folders_of_tests(test_map)
    assert folders == {"aiohttp/tests", "tests/unit", "tests"}
    assert file_kind("aiohttp/tests/helpers.py", "aiohttp/", test_folders=folders) == SHARED_SETUP
    assert file_kind("aiohttp/web.py", "aiohttp/", test_folders=folders) == CODE
    assert folders_of_tests(None) == {"tests"}


def test_a_leading_slash_means_top_level_only():
    assert matches("README.rst", "/*.rst") and not matches("docs/index.rst", "/*.rst")
    assert matches("tools/gen.py", "tools/*.py") and not matches("tools/sub/gen.py", "tools/*.py")

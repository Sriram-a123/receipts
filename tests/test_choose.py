"""Tests for step 3, "Choose tests".

WHAT is tested, and WHY
    - On REAL data: aiohttp pull request 14490's change to http_parser.py (the
      recorded before/after files) against the REAL test map recorded from the
      copy of aiohttp (run 46151829233). Every test that ran a changed method
      must be chosen, because each of them could behave differently; and,
      because the change also touched lines outside every function, every test
      that ran any part of http_parser.py must be chosen too.
    - Each rule of page 02's table, one by one: documentation chooses nothing;
      a dependency file, a settings file, C code or an unknown file means every
      test; a test file means that file; shared setup or a data file means its
      folder.
    - The always-run group: tests that failed on the main code recently, tests
      with no map entry, and the project's own list, each with its reason.
    - Widening after a miss: level 1 applies the file rule to every changed code
      file; level 2 means every test.
    - Imports: relative and absolute imports are both seen, so "a file that
      uses it" is found either way.
"""

from __future__ import annotations

import gzip
import json
import os
import subprocess
from pathlib import Path

import pytest

from receipts.changes import ChangedFile, Changes, find_changes
from receipts.choose import choose_tests, import_root, importers_of, module_name

FIXTURES = Path(__file__).parent / "fixtures"
with gzip.open(FIXTURES / "record_1290e69" / "test-map.json.gz", "rt") as _handle:
    REAL_MAP = json.load(_handle)
GIT_ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}  # fmt: skip


SMALL_SETTINGS = """package_prefix = "pkg/"
no_tests_read = ["docs/"]

[box]
image = "ghcr.io/astral-sh/uv@sha256:531f855bda2c73cd6ef67d56b733b357cea384185b3022bd09f05e002cd144ca"
install = ["uv pip install -e ."]
"""


def _tests_of(key: str) -> set[str]:
    return {REAL_MAP["tests"][i] for i in REAL_MAP["functions"][key]}


def _change(path: str, kind: str, **extra) -> Changes:
    return Changes(base="b", head="h", files=[ChangedFile(path=path, status="M", kind=kind, **extra)])


def test_real_change_against_the_real_map(tmp_path: Path):
    def git(*args: str) -> str:
        return subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True,
                              text=True, env=GIT_ENV).stdout.strip()  # fmt: skip

    git("init", "-q", "-b", "main")
    target = tmp_path / "aiohttp" / "http_parser.py"
    target.parent.mkdir()
    target.write_text((FIXTURES / "pr_14490_http_parser" / "before.py").read_text())
    git("add", "-A")
    git("commit", "-q", "-m", "base")
    base = git("rev-parse", "HEAD")
    target.write_text((FIXTURES / "pr_14490_http_parser" / "after.py").read_text())
    git("commit", "-q", "-am", "change")
    head = git("rev-parse", "HEAD")

    changes = find_changes(tmp_path, base=base, head=head, package_prefix="aiohttp/")
    choice = choose_tests(changes, REAL_MAP, history=[], sources={}, always_run=[])

    assert choice.everything is False
    chosen = set(choice.targets)
    must = _tests_of("aiohttp/http_parser.py::_DecompressStage.__init__") | _tests_of(
        "aiohttp/http_parser.py::_DecompressStage.decompress"
    )
    assert must <= chosen
    every_parser_test = set().union(
        *(_tests_of(k) for k in REAL_MAP["functions"] if k.startswith("aiohttp/http_parser.py::"))
    )
    assert every_parser_test <= chosen  # lines outside functions changed: the file rule applies
    some_test = min(must)
    assert any(
        reason.startswith("runs aiohttp/http_parser.py::_DecompressStage")
        for reason in choice.targets[some_test]
    )
    # Far fewer than all tests: the point of choosing.
    assert len(chosen) < len(REAL_MAP["tests"])


def test_a_change_inside_one_function_chooses_only_its_tests():
    key = "aiohttp/web_response.py::StreamResponse.last_modified#setter"
    changes = _change("aiohttp/web_response.py", "code", functions={"StreamResponse.last_modified#setter"})
    choice = choose_tests(changes, REAL_MAP, history=[], sources={}, always_run=[])
    assert set(choice.targets) == _tests_of(key)
    assert all(reasons == [f"runs {key}"] for reasons in choice.targets.values())


@pytest.mark.parametrize(
    ("path", "kind", "everything", "targets"),
    [
        ("docs/client.rst", "no_tests_read", False, []),
        ("requirements/test.txt", "run_everything", True, []),
        (".github/workflows/ci-cd.yml", "no_tests_read", False, []),
        ("aiohttp/_http_parser.pyx", "other", True, []),
        ("tools/gen.py", "other", True, []),
        ("tests/test_web_response.py", "test", False, ["tests/test_web_response.py"]),
        ("tests/conftest.py", "shared_setup", False, ["tests"]),
        ("tests/sample.txt", "test_data", False, ["tests"]),
    ],
)
def test_each_rule_of_the_table(path, kind, everything, targets):
    choice = choose_tests(_change(path, kind), REAL_MAP, history=[], sources={}, always_run=[])
    assert choice.everything is everything
    assert sorted(choice.targets) == targets


def test_always_run_group_with_reasons():
    map_with_unmapped = {**REAL_MAP, "unmapped_tests": ["tests/test_x.py::test_runs_no_aiohttp_code"]}
    history = [
        {"commit": "a", "not_passed": {"tests/test_run_app.py::test_flaky": "failed"}},
        {"commit": "b", "not_passed": {}},
    ]
    choice = choose_tests(
        _change("docs/index.rst", "no_tests_read"),
        map_with_unmapped,
        history,
        sources={},
        always_run=["tests/test_imports.py"],
    )
    assert choice.targets["tests/test_run_app.py::test_flaky"] == [
        "failed on the main code in 1 of the last 2 full runs"
    ]
    assert choice.targets["tests/test_x.py::test_runs_no_aiohttp_code"] == [
        "always run: runs none of the package's own code, so the map cannot tie it to a change"
    ]
    assert choice.targets["tests/test_imports.py"] == ["on the project's always-run list"]


def test_widening_after_a_miss():
    changes = _change("aiohttp/web_response.py", "code", functions={"StreamResponse.last_modified#setter"})
    level_1 = choose_tests(changes, REAL_MAP, history=[], sources={}, always_run=[], widen=1)
    whole_file = set().union(
        *(_tests_of(k) for k in REAL_MAP["functions"] if k.startswith("aiohttp/web_response.py::"))
    )
    assert whole_file <= set(level_1.targets)
    level_2 = choose_tests(changes, REAL_MAP, history=[], sources={}, always_run=[], widen=2)
    assert level_2.everything is True
    assert level_2.pytest_targets() == []


def test_importers_are_found_for_relative_and_absolute_imports():
    sources = {
        "aiohttp/web_response.py": "from .helpers import x\n",
        "aiohttp/client.py": "from aiohttp import helpers\n",
        "aiohttp/web.py": "from . import web_response\n",
        "aiohttp/helpers.py": "import os\n",
    }
    assert importers_of("aiohttp/helpers.py", sources) == ["aiohttp/client.py", "aiohttp/web_response.py"]
    assert importers_of("aiohttp/web_response.py", sources) == ["aiohttp/web.py"]
    assert module_name("aiohttp/__init__.py") == "aiohttp"


def test_shared_data_in_a_folder_without_tests_chooses_the_folder_above_that_has_them():
    from receipts.changes import TEST_DATA

    test_map = {**REAL_MAP}  # aiohttp's tests live in tests/
    choice = choose_tests(_change("tests/fixtures/data/sample.bin", TEST_DATA), test_map, history=[], sources={},
                          always_run=[])  # fmt: skip
    assert sorted(choice.targets) == ["tests"]


def test_the_pull_request_is_judged_on_its_own_change_while_tests_are_chosen_since_the_map(
    tmp_path, monkeypatch
):
    """The test map was made on an older main commit; the main code moved on before the pull request.

    The old code is the pull request's own starting point (the first parent of GitHub's trial merge), so
    only its own file is "changed" (what steps 2 and 5 to 8 judge it on); the tests are still chosen for
    everything since the map's commit, so the file the main code changed has its tests run too.
    Before, the old code was the map's commit, and the main code's newer edit was put on the author.
    """
    from receipts.cli import main

    def git(*args):
        return subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True, text=True,
                              env=GIT_ENV).stdout.strip()  # fmt: skip

    def commit(files, message):
        for name, text in files.items():
            (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / name).write_text(text)
        git("add", "-A")
        git("commit", "-q", "-m", message)
        return git("rev-parse", "HEAD")

    git("init", "-q", "-b", "main")
    mapped = commit({".github/receipts.toml": SMALL_SETTINGS, "pkg/a.py": "def f():\n    return 1\n",
                     "pkg/b.py": "def g():\n    return 2\n", "tests/test_a.py": "", "tests/test_b.py": ""},
                    "the main code, recorded")  # fmt: skip
    started_from = commit(
        {"pkg/b.py": "def g():\n    return 3\n", "docs/x.rst": "notes\n"}, "the main code moves on"
    )
    git("checkout", "-q", "-b", "feature")
    commit({"pkg/a.py": "def f():\n    return 10\n"}, "the pull request")
    git("checkout", "-q", "main")
    git("merge", "-q", "--no-ff", "-m", "trial merge", "feature")
    record = tmp_path / "record"
    record.mkdir()
    test_map = {"commit": mapped, "tests": ["tests/test_a.py::test_f", "tests/test_b.py::test_g"],
                "functions": {"pkg/a.py::f": [0], "pkg/b.py::g": [1]}, "unmapped_tests": []}  # fmt: skip
    with gzip.open(record / "test-map.json.gz", "wt") as handle:
        json.dump(test_map, handle)
    monkeypatch.chdir(tmp_path)

    assert main(["choose", "--record", "record", "--base", "HEAD^1", "--head", "HEAD", "--out", "out"]) == 0
    choice = json.loads((tmp_path / "out" / "choice.json").read_text())
    assert choice["base"] == started_from and choice["map_commit"] == mapped
    assert choice["head"] == git("rev-parse", "HEAD")
    assert [f["path"] for f in choice["changed_files"]] == ["pkg/a.py"]
    assert choice["changed_since_map"] == ["pkg/b.py"]  # docs/x.rst changed too, but no test reads it
    assert set(choice["targets"]) == {"tests/test_a.py::test_f", "tests/test_b.py::test_g"}


def test_a_map_commit_missing_from_the_history_means_every_test_runs(tmp_path, monkeypatch):
    from receipts.cli import main

    def git(*args):
        return subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True, text=True,
                              env=GIT_ENV).stdout.strip()  # fmt: skip

    git("init", "-q", "-b", "main")
    (tmp_path / ".github").mkdir()
    (tmp_path / ".github" / "receipts.toml").write_text(SMALL_SETTINGS)
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "a.py").write_text("def f():\n    return 1\n")
    git("add", "-A")
    git("commit", "-q", "-m", "one")
    (tmp_path / "pkg" / "a.py").write_text("def f():\n    return 2\n")
    git("commit", "-q", "-am", "two")
    (tmp_path / "record").mkdir()
    with gzip.open(tmp_path / "record" / "test-map.json.gz", "wt") as handle:
        json.dump({"commit": "0" * 40, "tests": [], "functions": {}, "unmapped_tests": []}, handle)
    monkeypatch.chdir(tmp_path)

    assert main(["choose", "--record", "record", "--head", "HEAD", "--out", "out"]) == 0
    choice = json.loads((tmp_path / "out" / "choice.json").read_text())
    assert choice["everything"] is True
    assert "could not be compared" in choice["reasons_for_everything"][0]
    assert [f["path"] for f in choice["changed_files"]] == ["pkg/a.py"]  # still judged on its own change


def test_in_a_src_layout_full_imports_of_the_changed_file_are_found():
    # Receipts' own layout: the package sits inside src/, and its files import each other by full name.
    sources = {"src/pkg/__init__.py": "", "src/pkg/core.py": "def f():\n    return 1\n",
               "src/pkg/cli.py": "from pkg.core import f\n", "src/pkg/other.py": "from .core import f\n"}  # fmt: skip
    root = import_root("src/pkg/")
    assert root == "src" and import_root("aiohttp/") == ""
    assert module_name("src/pkg/core.py", root) == "pkg.core"
    assert importers_of("src/pkg/core.py", sources, root) == ["src/pkg/cli.py", "src/pkg/other.py"]

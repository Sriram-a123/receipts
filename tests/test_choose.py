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
from receipts.choose import choose_tests, importers_of, module_name

FIXTURES = Path(__file__).parent / "fixtures"
with gzip.open(FIXTURES / "record_1290e69" / "test-map.json.gz", "rt") as _handle:
    REAL_MAP = json.load(_handle)
GIT_ENV = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}  # fmt: skip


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

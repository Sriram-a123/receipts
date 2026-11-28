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
    C_CODE,
    CI_CONFIG,
    CODE,
    DEPENDENCIES_OR_SETTINGS,
    DOCUMENTATION,
    SHARED_SETUP,
    TEST,
    TEST_DATA,
    UNKNOWN,
    file_kind,
    find_changes,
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
    changes = find_changes(repo, base=base, head=head, package_prefix="aiohttp/")
    by_path = {f.path: f for f in changes.files}
    parser = by_path["aiohttp/http_parser.py"]
    assert parser.kind == CODE
    assert {"_DecompressStage.__init__", "_DecompressStage.decompress"} <= parser.functions
    assert parser.outside_functions is True  # the new constant and the class's __slots__ line
    assert by_path["THREAT_MODEL.md"].kind == DOCUMENTATION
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


@pytest.mark.parametrize(
    ("path", "kind"),
    [
        ("aiohttp/web_response.py", CODE),
        ("tests/test_web_response.py", TEST),
        ("tests/conftest.py", SHARED_SETUP),
        ("tests/autobahn/helpers.py", SHARED_SETUP),
        ("tests/sample.txt", TEST_DATA),
        ("requirements/test.txt", DEPENDENCIES_OR_SETTINGS),
        ("setup.py", DEPENDENCIES_OR_SETTINGS),
        (".github/receipts.toml", DEPENDENCIES_OR_SETTINGS),
        (".github/workflows/ci-cd.yml", CI_CONFIG),
        ("aiohttp/_http_parser.pyx", C_CODE),
        ("vendor/llhttp/src/api.c", C_CODE),
        ("docs/client.rst", DOCUMENTATION),
        ("CHANGES/14490.bugfix.rst", DOCUMENTATION),
        ("README.rst", DOCUMENTATION),
        ("tools/gen.py", UNKNOWN),
        ("examples/server.py", UNKNOWN),
    ],
)
def test_file_kinds(path: str, kind: str):
    assert file_kind(path, "aiohttp/") == kind

"""Tests for finding a pull request's Receipts runs, and the fingerprint used to reuse results.

WHAT is tested, and WHY
    - Of several runs for one commit, the newest FINISHED run of each workflow is
      used (a run still going is never read), whichever finished first.
    - The fingerprint stays the same when only a file no test reads changes (a
      second push that edits the docs reuses the first push's results), and
      changes when code, tests, the record or Receipts' own version change.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from receipts.runs import code_fingerprint, newest_runs
from receipts.settings import BoxSettings, Settings

SETTINGS = Settings(package_prefix="pkg/", box=BoxSettings(image="x@sha256:0", install=["x"]),
                    no_tests_read=["docs/"])  # fmt: skip


def test_the_newest_finished_run_of_each_workflow():
    runs = [
        {"name": "receipts-pr", "status": "completed", "run_number": 4, "id": 1},
        {"name": "receipts-pr", "status": "in_progress", "run_number": 5, "id": 2},
        {"name": "receipts-pr", "status": "completed", "run_number": 3, "id": 3},
        {"name": "receipts-ai", "status": "completed", "run_number": 9, "id": 4},
        {"name": "receipts-record", "status": "completed", "run_number": 99, "id": 5},
    ]
    found = newest_runs(runs)
    assert found["pr"]["id"] == 1 and found["ai"]["id"] == 4
    assert newest_runs([{"name": "receipts-ai", "status": "queued", "run_number": 1}]) == {}


def _commit(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text)
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True, capture_output=True)


def test_fingerprint_ignores_files_no_test_reads(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    _commit(tmp_path, {"pkg/a.py": "A = 1\n", "tests/test_a.py": "def test(): ...\n", "docs/x.rst": "one\n"})
    first = code_fingerprint(tmp_path, SETTINGS, {"commit": "c1"}, "receipts@1")
    _commit(tmp_path, {"docs/x.rst": "two\n"})
    assert code_fingerprint(tmp_path, SETTINGS, {"commit": "c1"}, "receipts@1") == first
    assert code_fingerprint(tmp_path, SETTINGS, {"commit": "c2"}, "receipts@1") != first  # a newer record
    assert code_fingerprint(tmp_path, SETTINGS, {"commit": "c1"}, "receipts@2") != first  # another Receipts
    _commit(tmp_path, {"pkg/a.py": "A = 2\n"})
    assert code_fingerprint(tmp_path, SETTINGS, {"commit": "c1"}, "receipts@1") != first

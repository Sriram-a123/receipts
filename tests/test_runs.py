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


class _FakeGitHub:
    """Stands in for the gh command: a list of runs for one commit, and each run's files by id."""

    def __init__(self, runs, files):
        self.runs, self.files, self.downloads = runs, files, []

    def __call__(self, *args):
        import json

        if args[0] == "api":
            return subprocess.CompletedProcess(args, 0, json.dumps({"workflow_runs": self.runs}), "")
        run_id = int(args[2])
        self.downloads.append(run_id)
        folder = Path(args[args.index("-D") + 1])
        if run_id not in self.files:
            return subprocess.CompletedProcess(args, 1, "", "no artifact")
        folder.mkdir(parents=True, exist_ok=True)
        for name, text in self.files[run_id].items():
            (folder / name).write_text(text)
        return subprocess.CompletedProcess(args, 0, "", "")


def test_a_run_without_results_never_hides_an_earlier_run_of_the_same_commit(tmp_path, monkeypatch):
    # Run 2 is newer but did not start (only a label was added); the AI job's newest run kept no files
    # (it stopped at its own start check). The comment must come from the runs that hold results.
    import receipts.runs as runs_module

    runs = [{"name": "receipts-pr", "status": "completed", "run_number": 1, "id": 1},
            {"name": "receipts-pr", "status": "completed", "run_number": 2, "id": 2},
            {"name": "receipts-ai", "status": "completed", "run_number": 1, "id": 3},
            {"name": "receipts-ai", "status": "completed", "run_number": 2, "id": 4}]  # fmt: skip
    files = {1: {"gate.json": '{"run": true, "reason": "starts"}', "choice.json": "{}"},
             2: {"gate.json": '{"run": false, "reason": "only a label was added"}'},
             3: {"think.json": '{"status": "ran"}'}}  # fmt: skip
    monkeypatch.setattr(runs_module, "_gh", _FakeGitHub(runs, files))
    found = runs_module.fetch("o/r", "abc", tmp_path)
    assert found["pr"]["id"] == 1 and found["pr"]["files"] is True
    assert (tmp_path / "receipts-run" / "choice.json").exists()
    assert not (tmp_path / "receipts-run" / "gate.json").read_text().count("false")  # run 2's files are gone
    assert found["ai"]["id"] == 3 and (tmp_path / "receipts-think" / "think.json").exists()


def test_when_no_run_started_the_newest_is_used_as_it_is(tmp_path, monkeypatch):
    import receipts.runs as runs_module

    runs = [{"name": "receipts-pr", "status": "completed", "run_number": 1, "id": 1},
            {"name": "receipts-pr", "status": "completed", "run_number": 2, "id": 2}]  # fmt: skip
    files = {
        1: {"gate.json": '{"run": false, "reason": "draft"}'},
        2: {"gate.json": '{"run": false, "reason": "x"}'},
    }
    monkeypatch.setattr(runs_module, "_gh", _FakeGitHub(runs, files))
    found = runs_module.fetch("o/r", "abc", tmp_path)
    assert found["pr"]["id"] == 2 and '"x"' in (tmp_path / "receipts-run" / "gate.json").read_text()


def test_waiting_lasts_until_every_run_of_the_workflow_has_finished(monkeypatch):
    # An older run of the same commit finished long ago; the run of this very event is still going.
    import receipts.runs as runs_module

    states = iter([
        [{"name": "receipts-pr", "status": "completed", "run_number": 1, "id": 1},
         {"name": "receipts-pr", "status": "in_progress", "run_number": 2, "id": 2}],
        [{"name": "receipts-pr", "status": "completed", "run_number": 1, "id": 1},
         {"name": "receipts-pr", "status": "completed", "run_number": 2, "id": 2}],
    ])  # fmt: skip
    monkeypatch.setattr(runs_module, "runs_for", lambda repo, sha: next(states))
    monkeypatch.setattr(runs_module.time, "sleep", lambda seconds: None)
    run = runs_module.wait_for("o/r", "abc", "receipts-pr", minutes=5, clock=lambda: 0)
    assert run["id"] == 2


def test_a_docs_change_with_letters_outside_ascii_still_reuses_the_results(tmp_path):
    # git quotes such names unless asked for -z; a quoted name matched none of the project's lists, so a change
    # to a document no test reads counted as "could affect anything" and the results were not reused.
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    _commit(tmp_path, {"pkg/a.py": "A = 1\n", "docs/café.rst": "one\n"})
    first = code_fingerprint(tmp_path, SETTINGS, {"commit": "c1"}, "receipts@1")
    _commit(tmp_path, {"docs/café.rst": "two\n"})
    assert code_fingerprint(tmp_path, SETTINGS, {"commit": "c1"}, "receipts@1") == first

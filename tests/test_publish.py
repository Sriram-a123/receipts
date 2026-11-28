"""Tests for step 9, building and posting the one comment.

WHAT is tested, and WHY
    - The comment for a run where everything passed, built from a REAL choice
      (a local edit inside aiohttp's last_modified setter chose 160 tests,
      tests/fixtures/publish/choice_setter.json) and a REAL report of aiohttp's
      12 last_modified tests: the first line must say how many tests ran and
      that all passed, and must carry the invisible marker that lets the next
      push edit the same comment instead of adding a second one.
    - The comment for failures (the REAL report of the deliberately broken
      setter, 3 failures) with their verdicts in plain words.
    - Safety: text from a run's files comes from code the pull request controls,
      so mentions must not notify anyone and markup must not render.
    - A run whose files are broken produces no comment (fail-open).
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from receipts.misses import was_chosen
from receipts.publish import MARKER, RunFilesError, load_run, render, safe

FIXTURES = Path(__file__).parent / "fixtures"
URL = "https://github.com/Sriram-a123/aiohttp-receipts-demo/actions/runs/1"


def _run_dir(tmp_path: Path, report: Path, investigation: list | None = None, timings: str = "") -> Path:
    shutil.copyfile(FIXTURES / "publish" / "choice_setter.json", tmp_path / "choice.json")
    shutil.copyfile(report, tmp_path / "chosen.xml")
    if investigation is not None:
        (tmp_path / "investigation.json").write_text(json.dumps({"failures": investigation}))
    if timings:
        (tmp_path / "timings.txt").write_text(timings)
    return tmp_path


def test_comment_when_everything_passed(tmp_path):
    run = load_run(
        _run_dir(tmp_path, FIXTURES / "sample_last_modified" / "junit.xml", [], "chosen_seconds=41\n")
    )
    body = render(run, run_url=URL, head_sha="3f9c2ab0000000000000000000000000000000000")
    assert body.startswith(MARKER)
    assert "**In short:** 12 chosen tests ran: all passed." in body
    assert "Ran 12 chosen tests in 41 s." in body
    assert "160: runs aiohttp/web_response.py::StreamResponse.last_modified#setter" in body
    assert "#### Failures\n\nNone." in body
    assert URL in body


def test_comment_with_failures_and_verdicts(tmp_path):
    investigation = [
        {
            "test": "tests/test_web_response.py::test_last_modified_timestamp",
            "verdict": "caused",
            "evidence": {
                "new_reruns_passed": [False] * 3,
                "old_runs_passed": [True] * 2,
                "ran_changed_line": True,
            },
        }
    ]
    run = load_run(_run_dir(tmp_path, FIXTURES / "broken_setter" / "junit.xml", investigation))
    body = render(run, run_url=URL, head_sha="3f9c2ab")
    assert "9 passed, 3 failed, 1 caused by this change." in body
    assert "`tests/test_web_response.py::test_last_modified_timestamp`: **Caused by this change**" in body
    assert "passed 0 of 3 reruns on the new code; 2 of 2 on the old code; runs the changed code" in body


def test_text_from_the_run_cannot_mention_or_render():
    assert "@\u200bmaintainer" in safe("ping @maintainer")
    assert "<img" not in safe("<img src=x>")
    assert "`" not in safe("`code`")
    assert len(safe("x" * 1000, 50)) == 50


def test_broken_files_mean_no_comment(tmp_path):
    (tmp_path / "choice.json").write_text("[1, 2, 3]")
    (tmp_path / "chosen.xml").write_text("<testsuite/>")
    with pytest.raises(RunFilesError):
        load_run(tmp_path)


def test_which_failures_were_chosen():
    choice = {"targets": {"tests/test_a.py": [], "tests/sub": [], "tests/test_b.py::test_x": []}}
    assert was_chosen("tests/test_a.py::test_anything", choice)
    assert was_chosen("tests/sub/test_c.py::test_y", choice)
    assert was_chosen("tests/test_b.py::test_x", choice)
    assert not was_chosen("tests/test_b.py::test_other", choice)
    assert was_chosen("tests/anything.py::t", {"everything": True, "targets": {}})


def test_many_failures_with_one_error_are_one_entry(tmp_path):
    """Pull request 2 on the copy broke 155 tests with one error; the comment must show one entry."""
    text = "TypeError: Unsupported type for last_modified: <class 'float'>"
    investigation = [
        {"test": f"tests/test_web_sendfile_functional.py::test_{n}", "verdict": "caused", "failure": text,
         "evidence": ({"new_reruns_passed": [False] * 3, "old_runs_passed": [True] * 2, "ran_changed_line": True}
                      if n < 3 else {"grouped_with": ["x"]})}
        for n in range(155)
    ]  # fmt: skip
    run = load_run(_run_dir(tmp_path, FIXTURES / "broken_setter" / "junit.xml", investigation))
    body = render(run, run_url=URL, head_sha="c5ba522")
    assert body.count("**Caused by this change**") == 1
    assert "155 tests with one error, for example" in body
    assert "error: `TypeError: Unsupported type for last_modified: &lt;class 'float'&gt;`" in body
    assert "passed 0 of 3 reruns on the new code; 2 of 2 on the old code; runs the changed code" in body


def test_trial_period_misses_are_named(tmp_path):
    """A left-out test that failed, failed again on the new code and passed on the old code is a miss."""
    run_dir = _run_dir(tmp_path, FIXTURES / "sample_last_modified" / "junit.xml", [])
    choice = json.loads((run_dir / "choice.json").read_text())
    choice["targets"] = {"tests/test_web_response.py::test_last_modified_initial": ["runs x"]}
    (run_dir / "choice.json").write_text(json.dumps(choice))
    shutil.copyfile(FIXTURES / "broken_setter" / "junit.xml", run_dir / "full.xml")
    misses = [
        {"test": "tests/test_web_response.py::test_last_modified_timestamp", "miss": True},
        {"test": "tests/test_web_response.py::test_last_modified_reset", "miss": False},
    ]
    (run_dir / "misses.json").write_text(json.dumps({"checked": True, "misses": misses}))
    body = render(load_run(run_dir), run_url=URL, head_sha="abc1234")
    assert "**Trial period: 1 miss(es).**" in body
    assert "`tests/test_web_response.py::test_last_modified_timestamp`" in body

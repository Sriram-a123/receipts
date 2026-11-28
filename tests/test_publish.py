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


def _with_think(tmp_path: Path, think: dict) -> Path:
    folder = tmp_path / "think"
    folder.mkdir()
    (folder / "think.json").write_text(json.dumps(think))
    return folder


def test_suggested_note_sits_in_a_code_box(tmp_path):
    """Step 8 in the comment: the AI's note is shown only inside a code box, with its file and sources."""
    run_dir = _run_dir(tmp_path, FIXTURES / "sample_last_modified" / "junit.xml", [])
    think = {"status": "ran", "real_calls": True, "cost_usd": 0.04, "note": {
        "status": "drafted", "type": "deprecation", "type_reason": "it adds a warning",
        "file": "5304.deprecation.rst", "sources": ["pull_request.text", "table.row1"],
        "text": "Deprecated naive datetimes in ``StreamResponse.last_modified`` @someone ```x```.",
        "cut": [{"text": "Made it faster.", "reason": "not stated"}]}}  # fmt: skip
    body = render(load_run(run_dir, _with_think(tmp_path, think)), run_url=URL, head_sha="a" * 40)
    assert "#### Release note" in body
    assert "Suggested note, to add as `5304.deprecation.rst` (type **deprecation**" in body
    assert (
        "\n````rst\nDeprecated naive datetimes" in body
    )  # the fence is longer than the text's own backticks
    assert "1 drafted sentence(s) were cut" in body
    assert "AI cost for this pull request: $0.04." in body


def test_ai_job_switched_off_shows_no_ai_parts(tmp_path):
    run = load_run(_run_dir(tmp_path, FIXTURES / "sample_last_modified" / "junit.xml", []))
    body = render(run, run_url=URL, head_sha="a" * 40)
    assert "Release note" not in body and "AI cost" not in body


def test_note_not_written_says_why(tmp_path):
    run_dir = _run_dir(tmp_path, FIXTURES / "sample_last_modified" / "junit.xml", [])
    think = {"status": "ran", "real_calls": False,
             "note": {"status": "not run", "reason": "the release note: real model calls are switched off"}}  # fmt: skip
    body = render(load_run(run_dir, _with_think(tmp_path, think)), run_url=URL, head_sha="a" * 40)
    assert "Not written: the release note: real model calls are switched off." in body


def test_mark_is_red_only_for_caused_or_undetermined():
    from receipts.publish import RunResults, TestCounts, mark_for

    def run(verdicts):
        failures = [
            {"verdict": v, "turns_mark_red": v.startswith("caused") or v == "undetermined"} for v in verdicts
        ]
        return RunResults(choice={}, chosen=TestCounts(), full=None, investigation=failures, timings={})

    assert mark_for(run(["flaky, known", "environment"]))[0] == "success"
    assert mark_for(run(["flaky, known", "caused"]))[0] == "failure"
    assert mark_for(run(["undetermined"]))[0] == "failure"


def test_grade_and_gaps_of_step_6(tmp_path):
    run_dir = _run_dir(tmp_path, FIXTURES / "sample_last_modified" / "junit.xml", [])
    measure = {"grade": "all the tests together catch 2 of 3 planted bugs", "sampled": False, "gaps": [
        {"kind": "planted bug not caught", "path": "aiohttp/web_response.py", "line": 269,
         "before": "if value.utcoffset() is None:", "after": "if value.utcoffset() is not None:",
         "outcome": "not caught"},
        {"kind": "no test runs this line", "path": "aiohttp/web_response.py", "line": 300, "code": "x"},
    ]}  # fmt: skip
    (run_dir / "measure.json").write_text(json.dumps(measure))
    body = render(load_run(run_dir), run_url=URL, head_sha="a" * 40)
    assert (
        "#### Tests for this change\n\n**Grade:** all the tests together catch 2 of 3 planted bugs." in body
    )
    assert (
        "- Not caught: line 269 of `aiohttp/web_response.py` changed from `if value.utcoffset() is None:`"
        in body
    )
    assert "- No test runs these changed lines of `aiohttp/web_response.py`: 300." in body


def test_written_tests_table_questions_and_patch(tmp_path):
    run_dir = _run_dir(tmp_path, FIXTURES / "sample_last_modified" / "junit.xml", [])
    (run_dir / "measure.json").write_text(json.dumps({"grade": "all the tests together catch 2 of 7 planted bugs",
                                                       "gaps": []}))  # fmt: skip
    think = {"status": "ran", "real_calls": True, "cost_usd": 1.2, "note": {"status": "not needed", "reason": "x"},
             "writing": {"status": "ran", "written": 5, "planted": {"before": 2, "after": 7, "total": 7},
                         "kept": [{"test": "test_naive_warns", "pins_down": "A naive date warns.", "receipt": "change"}],
                         "dropped": [{"test": "t1", "reason": "it did not load"}, {"test": "t2", "reason": "it did not load"}],
                         "table": [{"test": "test_naive_warns", "before": "silent", "after": "DeprecationWarning | x",
                                    "said": True, "sentence": "Fixes the naive case"}],
                         "questions": ["Before this change: passes. Now: fails. Intended?"],
                         "patch": "--- a/tests/test_x.py\n+++ b/tests/test_x.py\n+def test_naive_warns():\n"}}  # fmt: skip
    body = render(load_run(run_dir, _with_think(tmp_path, think)), run_url=URL, head_sha="a" * 40)
    assert "**Written tests:** 5 written, 1 kept, 2 dropped." in body
    assert "- With the kept tests, the tests catch 7 of 7 planted bugs (before: 2)." in body
    assert (
        "- Kept `test_naive_warns`: A naive date warns. (fails on the old code, passes on the new)." in body
    )
    assert "- Dropped 2: it did not load." in body
    assert "| `test_naive_warns` | silent | DeprecationWarning \\| x | yes:" in body
    assert "- **Question:** Before this change: passes. Now: fails. Intended?" in body
    assert "```diff\n--- a/tests/test_x.py" in body


def test_exact_edit_order_packages_memory_and_explanation_in_the_comment(tmp_path):
    from receipts.verdicts import failure_signature

    error = "AssertionError: assert None == 'Mon'"
    investigation = [{"test": "tests/test_web_response.py::test_last_modified_datetime", "verdict": "caused",
                      "failure": error, "evidence": {"new_reruns_passed": [False] * 3, "old_runs_passed": [True] * 2},
                      "exact_edit": {"status": "found", "runs": 4, "commit": "abcdef1234",
                                     "edits": [{"path": "aiohttp/web_response.py", "new_lines": [269, 269]}]}},
                     {"test": "tests/test_x.py::test_y", "verdict": "already failing", "failure": "boom",
                      "evidence": {}, "packages_moved": "package multidict moved from version 6.4.3 to 6.5.0"}]  # fmt: skip
    run_dir = _run_dir(tmp_path, FIXTURES / "broken_setter" / "junit.xml", investigation)
    think = {"status": "ran", "explanations": [{"test": investigation[0]["test"], "status": "supported",
             "cause": "The check for a missing time zone is inverted.", "suspect": "aiohttp/web_response.py:269"}]}  # fmt: skip
    body = render(load_run(run_dir, _with_think(tmp_path, think)), run_url=URL, head_sha="a" * 40,
                  seen={failure_signature(error): 3})  # fmt: skip
    assert "the exact edit in commit `abcdef1`: `aiohttp/web_response.py` line 269 (found in 4 runs)" in body
    assert "why (supported by a probe): The check for a missing time zone is inverted." in body
    assert "the same error was seen on 3 other pull request(s) this week" in body
    assert "package multidict moved from version 6.4.3 to 6.5.0" in body


def test_a_removed_block_is_named_by_its_old_lines():
    from receipts.publish import _place

    removal = {"path": "aiohttp/web_response.py", "new_lines": [265, 264], "old_lines": [265, 268]}
    assert _place(removal) == "`aiohttp/web_response.py` lines 265-268 of the old code, removed"

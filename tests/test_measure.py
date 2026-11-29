"""Tests for step 6, planting small bugs in the changed lines (no AI).

WHAT is tested, and WHY
    - Planting on a REAL aiohttp file (the recorded web_response.py, commit
      1290e69): every planted bug sits on a changed line, changes that line, and
      the pick is the same on every call (page 02: same pull request, same bugs).
    - The tests that ran each changed line come from REAL recorded per-test
      coverage (aiohttp's 12 last_modified tests).
    - Running the bugs: each bug is really in the file while its tests run, the
      file is put back byte for byte afterwards, Python's cached bytecode of the
      file is deleted, a line no test runs is not run at all, and the overall
      time limit stops the rest.
    - The pull request's own tests: found from the changed lines of test files,
      and judged by "fails at its own check before, passes after".
    - The gaps and the one-sentence grade.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

pytest.importorskip("cosmic_ray")

from receipts.measure import (
    CAUGHT,
    NOT_CAUGHT,
    NOT_RUN_LIMIT,
    NOT_RUN_NO_TEST,
    gaps_and_grade,
    outcome_of,
    own_test_ids,
    own_test_results,
    plan_planted_bugs,
    run_planted_bugs,
    runners_by_line,
)

SAMPLE = Path(__file__).parent / "fixtures" / "sample_last_modified"
PATH = "aiohttp/web_response.py"
SOURCE = (SAMPLE / PATH).read_text()
SETTER_LINES = [262, 269, 279]  # "if value is None", "if value.utcoffset() is None", "if value.microsecond"


def test_planted_bugs_sit_on_changed_lines_and_are_the_same_every_time():
    bugs, candidates, sampled = plan_planted_bugs({PATH: SOURCE}, {PATH: SETTER_LINES})
    again, _, _ = plan_planted_bugs({PATH: SOURCE}, {PATH: SETTER_LINES})
    assert bugs == again
    assert [b.line for b in bugs] == SETTER_LINES  # one per changed line
    assert candidates >= len(bugs) and not sampled
    lines = SOURCE.splitlines()
    for bug in bugs:
        assert bug.before == lines[bug.line - 1].rstrip()
        assert bug.after != bug.before


def test_tests_that_ran_each_line_come_from_the_recording():
    found = runners_by_line(SAMPLE / "coverage.sqlite", {PATH: SETTER_LINES})
    assert len(found[PATH][262]) == 8  # every setter test passes through "if value is None"
    assert all(t.startswith("tests/test_web_response.py::") for t in found[PATH][269])


def test_each_bug_is_in_the_file_while_its_tests_run_and_is_taken_out(tmp_path):
    (tmp_path / "aiohttp" / "__pycache__").mkdir(parents=True)
    shutil.copyfile(SAMPLE / PATH, tmp_path / PATH)
    stale = tmp_path / "aiohttp" / "__pycache__" / "web_response.cpython-313.pyc"
    stale.write_bytes(b"old bytecode")
    bugs, _, _ = plan_planted_bugs({PATH: SOURCE}, {PATH: SETTER_LINES})
    seen, limits = [], []

    def run_tests(tests, limit):
        limits.append(limit)
        text = (tmp_path / PATH).read_text()
        bug = bugs[len(seen)]
        seen.append(text.splitlines()[bug.line - 1].rstrip() == bug.after)
        assert not stale.exists()  # the cached bytecode was deleted before the run
        return {"failed": tests[:1] if bug.line != 279 else [], "timed_out": False}

    lines_to_tests = {PATH: {262: {"t1", "t2"}, 269: {"t3"}, 279: {"t4"}}}
    results = run_planted_bugs(bugs, tmp_path, lines_to_tests, run_tests, durations={"t1": 2.0, "t2": 1.5})
    assert seen == [True, True, True]
    assert limits == [71, 60, 60]  # 60 s to start, plus 3 times the tests' measured 3.5 s, rounded up
    assert [r["outcome"] for r in results] == [CAUGHT, CAUGHT, NOT_CAUGHT]
    assert (tmp_path / PATH).read_text() == SOURCE  # put back byte for byte


def test_a_line_no_test_runs_is_not_run_and_the_time_limit_stops_the_rest(tmp_path):
    shutil.copyfile(SAMPLE / PATH, tmp_path / "web_response.py")
    (tmp_path / "aiohttp").mkdir()
    shutil.move(tmp_path / "web_response.py", tmp_path / PATH)
    bugs, _, _ = plan_planted_bugs({PATH: SOURCE}, {PATH: SETTER_LINES})
    ticks = iter([0, 1, 1000, 1000])
    results = run_planted_bugs(
        bugs, tmp_path, {PATH: {269: {"t3"}, 279: {"t4"}}},
        lambda tests, limit: {"failed": [], "timed_out": False},
        seconds_in_all=60, clock=lambda: next(ticks),
    )  # fmt: skip
    assert [r["outcome"] for r in results] == [NOT_RUN_NO_TEST, NOT_CAUGHT, NOT_RUN_LIMIT]


def test_own_tests_are_found_from_changed_lines_of_test_files():
    source = (
        "import pytest\n\n"
        "def helper():\n    return 1\n\n"
        "def test_old():\n    assert helper()\n\n"
        "class TestNew:\n    def test_warns(self):\n        assert True\n"
    )
    changed = [{"path": "tests/test_x.py", "kind": "test", "status": "M", "added_lines": [3, 10, 11]}]
    assert own_test_ids(changed, lambda path: source) == ["tests/test_x.py::TestNew::test_warns"]


KINDS = Path(__file__).parent / "fixtures" / "junit_kinds"


def _real_failures() -> dict[str, str]:
    from receipts.investigate import failures_from_report

    found = {f["test"].split("::")[-1]: f["text"] for f in failures_from_report(KINDS / "kinds.xml")}
    found["collection"] = failures_from_report(KINDS / "collection.xml")[0]["text"]
    return found


def test_outcomes_are_read_from_pytests_real_reports():
    real = _real_failures()
    assert outcome_of(None) == "passes"
    assert outcome_of(real["test_assert"]) == "fails at its own check"  # an assert
    assert (
        outcome_of(real["test_raises"]) == "fails at its own check"
    )  # pytest.raises: "Failed: DID NOT RAISE"
    assert outcome_of(real["test_type_error"]) == "fails with an error"
    assert outcome_of(real["test_name_error"]) == "fails with an error"
    assert outcome_of(real["test_setup"]) == "cannot load"  # a fixture broke during setup
    assert outcome_of(real["collection"]) == "cannot load"  # the file could not be imported


def test_own_test_results_and_outcomes():
    results = own_test_results(
        ["t_a", "t_b"], {"t_a": None, "t_b": None},
        lambda ids: {"t_a": _real_failures()["test_assert"], "t_b": None},
    )  # fmt: skip
    assert results[0]["proof"] == "fails before, passes after"
    assert results[1]["proof"] == ""


def test_gaps_and_grade():
    planted = [
        {"path": PATH, "line": 262, "operator": "o", "occurrence": 0, "before": "a", "after": "b",
         "outcome": CAUGHT, "caught_by": ["tests/test_x.py::test_a[1]"]},
        {"path": PATH, "line": 269, "operator": "o", "occurrence": 1, "before": "c", "after": "d",
         "outcome": NOT_CAUGHT, "caught_by": []},
    ]  # fmt: skip
    own = [{"test": "tests/test_x.py::test_a", "old": "fails at its own check", "new": "passes",
            "proof": "fails before, passes after"}]  # fmt: skip
    gaps, grade = gaps_and_grade(
        {PATH: [262, 269, 263]}, {PATH: {262: {"x"}, 269: {"y"}}}, planted, own, {PATH: SOURCE}
    )
    assert [g["kind"] for g in gaps] == ["no test runs this line", "planted bug not caught"]
    assert grade == (
        "your 1 test(s): 1 fail before and pass after, and catch 1 of 2 planted bugs;"
        " all the tests together catch 1 of 2 planted bugs; 1 changed line(s) are run by no test"
    )


def test_a_failed_box_is_never_counted_as_caught(tmp_path):
    """If the box gives no report, no planted bug is "caught", and nothing counts as a test's failure."""
    from receipts.measure import BOX_ERROR

    (tmp_path / "aiohttp").mkdir()
    shutil.copyfile(SAMPLE / PATH, tmp_path / PATH)
    bugs, _, _ = plan_planted_bugs({PATH: SOURCE}, {PATH: [269]})
    results = run_planted_bugs(bugs, tmp_path, {PATH: {269: {"t1"}}},
                               lambda tests, limit: {"failed": [], "timed_out": False, "box_error": "docker: no such image"})  # fmt: skip
    assert results[0]["outcome"] == BOX_ERROR and results[0]["caught_by"] == []
    _, grade = gaps_and_grade({PATH: [269]}, {PATH: {269: {"t1"}}}, results, [], {PATH: SOURCE})
    assert (
        grade
        == "no small bug could be planted in the changed lines; 1 planted bug(s) could not be run: the box failed"
    )
    assert outcome_of("the box produced no report: docker failed") == "no result"
    assert outcome_of("no result") == "no result"


def test_a_bug_that_can_no_longer_be_planted_is_not_counted_as_not_caught(tmp_path):
    # The file changed after the plan (here: the line is gone), so cosmic-ray's edit cannot be made. Running
    # the tests on the unchanged file would have reported a gap that does not exist.
    from receipts.measure import NOT_PLANTED, PlantedBug, run_planted_bugs

    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "a.py").write_text("x = 1\n")
    bug = PlantedBug("pkg/a.py", 1, "core/ReplaceComparisonOperator_Eq_NotEq", 0, "if a == b:", "if a != b:")
    calls = []
    results = run_planted_bugs([bug], tmp_path, {"pkg/a.py": {1: {"tests/test_a.py::test_x"}}},
                               lambda tests, limit: calls.append(tests) or {"failed": []})  # fmt: skip
    assert results[0]["outcome"] == NOT_PLANTED and calls == []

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
    - What a planted bug is run against: no bug is planted inside a type
      annotation (REAL aiohttp lines); a bug on a line that ran only while its
      file was loaded is run against every test that used the file (REAL
      coverage); a test that already fails is never counted as catching a bug
      (REAL results of aiohttp's pull request 13509).
    - Coverage that was not recorded per test is told apart from "no test runs
      this line".
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

pytest.importorskip("cosmic_ray")

from receipts.measure import (
    CAUGHT,
    NOT_CAUGHT,
    NOT_RUN_LIMIT,
    NOT_RUN_NO_TEST,
    candidate_edits,
    gaps_and_grade,
    line_runs,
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


def test_no_bug_is_planted_inside_a_type_annotation():
    # REAL lines of aiohttp's web_response.py. Line 260 is a parameter's annotation and nothing else:
    # "self, value: int | float | datetime.datetime | str | None". On the demo copy's pull request 4 (30 Nov 2026) a
    # bug planted on that line turned "| None" into "// None", which no test can be expected to catch.
    assert SOURCE.splitlines()[259].strip() == "self, value: int | float | datetime.datetime | str | None"
    assert candidate_edits(SOURCE, {260}) == []
    # A default value on an annotated parameter is still code that runs: line 94 is "status: int = 200,".
    assert SOURCE.splitlines()[93].strip() == "status: int = 200,"
    assert {name for name, _, _ in candidate_edits(SOURCE, {94})} == {"core/NumberReplacer"}


def test_lines_that_ran_only_while_the_file_was_loaded_are_told_apart():
    # REAL per-test coverage of aiohttp's 12 last_modified tests. The decorator and "def" lines of the property
    # (250, 251, 258 to 261) ran, but in no test: they ran when the file was loaded.
    runs = line_runs(SAMPLE / "coverage.sqlite", {PATH: list(range(250, 263))})
    assert runs.per_test
    assert runs.at_load[PATH] == {250, 251, 258, 259, 260, 261}
    assert 262 in runs.by_line[PATH] and 258 not in runs.by_line[PATH]
    assert len(runs.by_file[PATH]) == 12  # every test that ran any line of the file
    assert runners_by_line(SAMPLE / "coverage.sqlite", {PATH: [262]}) == {
        PATH: {262: runs.by_line[PATH][262]}
    }


def test_coverage_that_was_not_recorded_per_test_is_told_apart(tmp_path):
    # A coverage file made by coverage.py itself, with no test names in it: the older aiohttp versions replayed on
    # 30 Nov 2026 recorded theirs this way, and every changed line then read "no test runs this line".
    import runpy

    import coverage

    module = tmp_path / "plain.py"
    module.write_text("VALUE = 1\n")
    recorder = coverage.Coverage(data_file=str(tmp_path / "plain.coverage"), include=[str(module)])
    recorder.start()
    runpy.run_path(str(module))
    recorder.stop()
    recorder.save()
    runs = line_runs(tmp_path / "plain.coverage", {"plain.py": [1]}, root=tmp_path)
    assert not runs.per_test and runs.by_line == {"plain.py": {}}


def test_a_bug_on_a_line_run_at_load_meets_every_test_of_its_file(tmp_path):
    (tmp_path / "aiohttp").mkdir()
    shutil.copyfile(SAMPLE / PATH, tmp_path / PATH)
    bugs, _, _ = plan_planted_bugs({PATH: SOURCE}, {PATH: [262]})
    asked = []
    runs = line_runs(SAMPLE / "coverage.sqlite", {PATH: [258]})
    results = run_planted_bugs(
        [type(bugs[0])(**{**bugs[0].__dict__, "line": 258})], tmp_path, runs.by_line,
        lambda tests, limit: asked.append(tests) or {"failed": tests[:1], "timed_out": False},
        at_load=runs.at_load, tests_of_file=runs.by_file,
    )  # fmt: skip
    # Before: "no test runs this line", and no test was run (aiohttp's pull request 13176, a removed "@property").
    assert results[0]["outcome"] == CAUGHT and results[0]["ran_at_load"] is True
    assert asked == [sorted(runs.by_file[PATH])] and len(asked[0]) == 12


def test_a_test_that_already_fails_never_catches_a_planted_bug(tmp_path):
    # REAL results of aiohttp's pull request 13509 with the author's tests held back: 4 tests failed in step 4's run
    # (2 because of the change), and step 6 then counted 14 of 16 planted bugs as caught, 13 of them only by tests
    # that were failing anyway. Three of those bugs, with the tests that ran their lines and the ones that failed.
    recorded = json.loads((SAMPLE.parent / "planted_13509_hidden.json").read_text())
    failing = set(recorded["failing_in_step_4"])
    (tmp_path / "aiohttp").mkdir()
    shutil.copyfile(SAMPLE / PATH, tmp_path / PATH)
    bugs, _, _ = plan_planted_bugs({PATH: SOURCE}, {PATH: SETTER_LINES})
    by_line = {bug.line: entry for bug, entry in zip(bugs, recorded["planted"], strict=True)}
    asked = []

    def run_tests(tests, limit):  # the recorded run: exactly the recorded tests fail, of those that are run
        asked.append(set(tests))
        entry = recorded["planted"][len(asked) - 1]  # the first two bugs are run, in order; the third is not
        return {"failed": sorted(set(entry["caught_by"]) & set(tests)), "timed_out": False}

    results = run_planted_bugs(bugs, tmp_path, {PATH: {line: set(e["tests"]) for line, e in by_line.items()}},
                               run_tests, already_failing=failing)  # fmt: skip
    # Line 370 of the pull request: 102 tests ran it, and only the 2 failing ones "caught" its bug: not caught.
    # Line 378: every test that ran it failed with the bug: caught, by tests that pass without it.
    # Line 395: only the 2 failing tests ran it: nothing can show the bug, and nothing is run.
    assert [r["outcome"] for r in results] == [NOT_CAUGHT, CAUGHT, NOT_CAUGHT]
    assert all(not (tests & failing) for tests in asked) and len(asked) == 2
    assert [len(r["tests"]) for r in results] == [100, 100, 0]
    assert results[0]["already_failing"] == sorted(failing & set(recorded["planted"][0]["tests"]))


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


def test_only_lines_that_can_run_are_listed_as_run_by_no_test():
    # The lines of the demo copy's pull request 9 (30 Nov 2026): a new branch of the last_modified setter, with two
    # comment lines and a call that spans three lines. Its comment listed the comments and the closing bracket as
    # lines "no test runs", and kept listing them under the test Receipts had written for the branch.
    source = (
        "def set_last_modified(headers, value):\n"
        "    if isinstance(value, str):\n"
        "        headers['Last-Modified'] = value\n"
        "    elif isinstance(value, datetime.date):\n"
        "        # A plain date, with no time of day, means midnight UTC on that day.\n"
        "        # It comes after the datetime check: a datetime is a date too.\n"
        "        seconds = (value - datetime.date(1970, 1, 1)).days * 86400\n"
        "        headers['Last-Modified'] = time.strftime(\n"
        "            '%a, %d %b %Y %H:%M:%S GMT', time.gmtime(seconds)\n"
        "        )\n"
    )
    changed = {"pkg/a.py": [4, 5, 6, 7, 8, 9, 10]}
    gaps, grade = gaps_and_grade(changed, {"pkg/a.py": {4: {"t1"}}}, [], [], {"pkg/a.py": source})
    assert [g["line"] for g in gaps] == [
        7,
        8,
    ]  # the two statements no test ran; not the comments, not the bracket
    assert grade.endswith("2 changed line(s) are run by no test")
    # A "def" line that ran while the file was loaded is not a line "no test runs" either.
    gaps, _ = gaps_and_grade({"pkg/a.py": [1, 7]}, {"pkg/a.py": {}}, [], [], {"pkg/a.py": source},
                             at_load={"pkg/a.py": {1}})  # fmt: skip
    assert [g["line"] for g in gaps] == [7]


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

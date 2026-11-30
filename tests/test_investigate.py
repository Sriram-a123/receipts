"""Tests for step 5.1, collecting the evidence for each failed test.

WHAT is tested, and WHY
    - Reading failures from a REAL pytest report (tests/fixtures/broken_setter):
      aiohttp's 12 last_modified tests run against a setter whose number branch
      was removed; 3 fail with TypeError. They must be read as failures with
      their text, under the same names step 1 uses.
    - The experiments: three reruns on the new code and two runs on the old
      code per failure, and the verdict they lead to. The box itself is
      replaced here by stand-ins that answer pass or fail, so these tests check
      the logic without Docker; the box commands are tested in test_box.py.
    - Grouping: more than 10 failures with one error are investigated through
      three of them only, and the whole group takes their verdict.
"""

from __future__ import annotations

from pathlib import Path

from receipts.investigate import NEW_RERUNS, OLD_RUNS, failures_from_report, investigate
from receipts.verdicts import CAUSED, ENVIRONMENT, FLAKY_KNOWN, UNDETERMINED

FIXTURES = Path(__file__).parent / "fixtures" / "broken_setter"


def _always(passed: bool, text: str = "") -> object:
    calls: list[str] = []

    def run(test: str) -> tuple[bool, str]:
        calls.append(test)
        return passed, text

    run.calls = calls  # type: ignore[attr-defined]
    return run


def test_real_failures_are_read_with_their_names():
    failures = failures_from_report(FIXTURES / "junit.xml")
    assert sorted(f["test"] for f in failures) == [
        "tests/test_web_response.py::test_last_modified_datetime_and_timestamp_round_consistently",
        "tests/test_web_response.py::test_last_modified_reset",
        "tests/test_web_response.py::test_last_modified_timestamp",
    ]
    assert all("TypeError" in f["text"] for f in failures)
    assert not any(f["collection"] for f in failures)


def test_a_failure_caused_by_the_change():
    new, old = _always(False, "AssertionError"), _always(True)
    [result] = investigate(
        failures=[{"test": "tests/test_a.py::test_x", "text": "AssertionError", "collection": False}],
        run_new=new,
        run_old=old,
        ran_changed_line={"tests/test_a.py::test_x"},
        history=[],
    )
    assert result["verdict"] == CAUSED
    assert len(new.calls) == NEW_RERUNS and len(old.calls) == OLD_RUNS  # type: ignore[attr-defined]
    assert result["turns_mark_red"] and result["ai_explains"]


def test_a_known_flaky_failure():
    flips = iter([(False, "boom"), (True, ""), (True, "")])
    [result] = investigate(
        failures=[{"test": "tests/test_run_app.py::test_flaky", "text": "boom", "collection": False}],
        run_new=lambda test: next(flips),
        run_old=_always(True),
        ran_changed_line=set(),
        history=[{"not_passed": {"tests/test_run_app.py::test_flaky": "failed"}}],
    )
    assert result["verdict"] == FLAKY_KNOWN
    assert result["evidence"]["failed_on_main_runs"] == 1
    assert not result["turns_mark_red"]


def test_environment_needs_the_same_named_problem_on_the_old_code():
    text = "OSError: [Errno 28] No space left on device"
    [result] = investigate(
        failures=[{"test": "tests/test_a.py::test_y", "text": text, "collection": False}],
        run_new=_always(False, text),
        run_old=_always(False, text),
        ran_changed_line=set(),
        history=[],
    )
    assert result["verdict"] == ENVIRONMENT


def test_a_large_group_is_investigated_through_three_members():
    failures = [
        {
            "test": f"tests/test_a.py::test_{n}",
            "text": "ConnectionResetError: [Errno 104]",
            "collection": False,
        }
        for n in range(12)
    ]
    new = _always(False, "ConnectionResetError: [Errno 104]")
    results = investigate(
        failures=failures, run_new=new, run_old=_always(True), ran_changed_line=set(), history=[]
    )
    assert len(results) == 12
    assert len(new.calls) == 3 * NEW_RERUNS  # type: ignore[attr-defined]
    assert {r["verdict"] for r in results} == {CAUSED}
    assert results[-1]["evidence"]["grouped_with"] == [f"tests/test_a.py::test_{n}" for n in range(3)]


def test_without_the_old_code_the_verdict_is_undetermined_not_guessed():
    [result] = investigate(
        failures=[{"test": "tests/test_a.py::test_z", "text": "AssertionError", "collection": False}],
        run_new=_always(False, "AssertionError"),
        run_old=None,
        ran_changed_line=set(),
        history=[],
    )
    assert result["verdict"] == UNDETERMINED


def test_a_box_that_gives_no_report_is_the_environment_not_the_author():
    from receipts.investigate import investigate

    broken = lambda test: (False, "the box produced no report: docker failed")
    results = investigate(failures=[{"test": "tests/test_a.py::test_x", "text": "AssertionError", "collection": False}],
                          run_new=broken, run_old=broken, ran_changed_line=set(), history=[])  # fmt: skip
    assert results[0]["verdict"] == "environment"


def test_changed_lines_are_found_whether_coverage_kept_absolute_or_relative_paths(tmp_path, monkeypatch):
    """Coverage records absolute paths unless a project asks for relative ones; both must give the same answer."""
    from coverage import CoverageData

    from receipts.investigate import tests_that_ran_lines
    from receipts.measure import runners_by_line

    monkeypatch.chdir(tmp_path)  # the steps run from the project's folder
    (tmp_path / "pkg").mkdir()
    source = tmp_path / "pkg" / "a.py"
    source.write_text("x = 1\n")
    for name, path in (("absolute", str(source.resolve())), ("relative", "pkg/a.py")):
        data = CoverageData(str(tmp_path / f".coverage-{name}"))
        data.set_context("tests/test_a.py::test_x|run")
        data.add_lines({path: [1]})
        data.write()
        assert tests_that_ran_lines(tmp_path / f".coverage-{name}", {"pkg/a.py": [1]}) == {
            "tests/test_a.py::test_x"
        }, name
        assert runners_by_line(tmp_path / f".coverage-{name}", {"pkg/a.py": [1]}, tmp_path)["pkg/a.py"][
            1
        ] == {"tests/test_a.py::test_x"}, name


def test_a_test_that_fails_after_the_same_earlier_tests_on_both_codes_was_already_failing():
    # It passes alone, so the order is replayed: it fails after the tests before it in its lane, on the new
    # code AND on the old code, every time. That is row 4 of the table, not a flaky test.
    from receipts.verdicts import ALREADY_FAILING

    order = {"gw0": ["tests/test_a.py::test_leaves_a_file", "tests/test_a.py::test_x"]}
    [result] = investigate(
        failures=[{"test": "tests/test_a.py::test_x", "text": "AssertionError", "collection": False}],
        run_new=_always(True),
        run_old=_always(True),
        ran_changed_line={"tests/test_a.py::test_x"},
        history=[],
        order=order,
        replay_new=lambda tests: True,
        replay_old=lambda tests: True,
    )
    assert result["verdict"] == ALREADY_FAILING and not result["turns_mark_red"]


def test_a_report_left_by_an_earlier_step_is_never_read_as_a_new_runs(tmp_path):
    # The rerun counter starts again in every step; when the box then produces no report, the earlier step's
    # report of the same name must not be read as this run's result.
    import shutil

    from receipts.investigate import NO_REPORT, box_runner

    reports = tmp_path / "reruns"
    reports.mkdir()
    shutil.copyfile(FIXTURES / "junit.xml", reports / "rerun-1.xml")  # a real report, from an earlier step
    run = box_runner(["true"], tmp_path, reports)  # a "box" that ends at once and writes nothing
    passed, text = run("tests/test_web_response.py::test_last_modified_timestamp")
    assert passed is False and text.startswith(NO_REPORT)


KINDS = Path(__file__).parent / "fixtures" / "junit_kinds"


def test_a_file_that_cannot_load_and_a_test_reported_twice_are_read_as_pytest_means_them():
    # A real report (pytest 9.2): the unloadable file is named by its file, not "file::module"; the test that
    # failed and then broke while tearing down is one failure with both texts.
    failures = failures_from_report(KINDS / "collection_and_teardown.xml")
    assert [(f["test"], f["collection"]) for f in failures] == [
        ("tests/test_broken.py", True), ("tests/test_both.py::test_both", False)]  # fmt: skip
    assert "assert 1 == 2" in failures[1]["text"] and "teardown broke" in failures[1]["text"]


def test_each_file_that_cannot_load_is_checked_on_the_old_code_by_itself():
    # Two files fail to import on the new code; only one of them loads on the old code. Before, the first
    # file's answer was given to every such file.
    from receipts.verdicts import CAUSED_CANNOT_START

    asked = []

    def loads_on_old(test):
        asked.append(test)
        return test == "tests/test_new_break.py"

    results = investigate(
        failures=[{"test": "tests/test_old_break.py", "text": "collection failure", "collection": True},
                  {"test": "tests/test_new_break.py", "text": "collection failure", "collection": True}],
        run_new=_always(False), run_old=_always(True), ran_changed_line=set(), history=[], loads_on_old=loads_on_old,
    )  # fmt: skip
    verdicts = {r["test"]: r["verdict"] for r in results}
    assert verdicts["tests/test_new_break.py"] == CAUSED_CANNOT_START
    assert verdicts["tests/test_old_break.py"] != CAUSED_CANNOT_START
    assert asked == ["tests/test_old_break.py", "tests/test_new_break.py"]


def test_each_rerun_gets_its_measured_time_limit_and_a_stop_is_recorded_in_receipts_own_words(tmp_path):
    # A stand-in for the box that writes down what it was asked and ends as `timeout` does (exit status 124).
    import sys

    from receipts.investigate import box_runner
    from receipts.verdicts import TIME, environment_problem

    asked = tmp_path / "asked.txt"
    box = [
        sys.executable,
        "-c",
        f"import sys; open({str(asked)!r}, 'w').write(' '.join(sys.argv[1:])); sys.exit(124)",
    ]
    run = box_runner(box, tmp_path, tmp_path, {"tests/test_a.py::test_x": 2.0})
    passed, text = run("tests/test_a.py::test_x")
    assert "--time-limit 66 " in asked.read_text()  # 60 s to start, plus 3 times its measured 2 s
    assert passed is False and environment_problem(text) == TIME


def test_a_hang_on_the_new_code_only_is_caused_and_on_both_is_the_machine():
    from receipts.investigate import box_stopped
    from receipts.verdicts import ALREADY_FAILING

    hung = box_stopped(124, 66.0, 66)
    failure = {"test": "tests/test_a.py::test_x", "text": "AssertionError", "collection": False}
    [new_only] = investigate(failures=[failure], run_new=_always(False, hung), run_old=_always(True),
                             ran_changed_line=set(), history=[])  # fmt: skip
    [both] = investigate(failures=[failure], run_new=_always(False, hung), run_old=_always(False, hung),
                         ran_changed_line=set(), history=[])  # fmt: skip
    assert new_only["verdict"] == CAUSED and both["verdict"] == ENVIRONMENT
    assert both["verdict"] != ALREADY_FAILING


def test_a_box_run_that_prints_bytes_that_are_not_text_never_stops_a_step(tmp_path):
    # Seen on the 200-planted-bugs proof run (29 Nov 2026): a planted bug made a test print byte 0xff, and
    # reading the box's output stopped the whole step after 111 minutes.
    import sys

    from receipts.investigate import box_runner, box_tests_runner

    box = [sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'\\xff\\xfe not text'); sys.exit(1)"]
    passed, text = box_runner(box, tmp_path, tmp_path)("tests/test_a.py::test_x")
    assert passed is False and "not text" in text
    assert box_tests_runner(box, tmp_path, tmp_path)(["tests/test_a.py::test_x"], 60)["failed"] == []


def test_an_added_block_is_numbered_as_git_and_the_pull_requests_page_number_it(monkeypatch):
    # REAL: the demo copy's pull request (30 Nov 2026) adds a branch for a plain date to aiohttp's last_modified
    # setter, right after a line that is only ")". difflib put the added block one line higher, starting at that
    # ")"; git, and so the pull request's page, starts it at the new "elif". The comment named lines 268-273 of
    # what the page shows at 269-274. (Fixtures: the whole file before and after; the misplacing needs all of it.)
    from receipts import exact_edit

    here = Path(__file__).parent / "fixtures" / "added_block_last_modified"
    old = (here / "old.txt").read_text()
    new = (here / "new.txt").read_text()
    exact_edit._opcodes.cache_clear()
    edits = exact_edit.edits_between("aiohttp/web_response.py", old, new)
    assert len(edits) == 1
    first = new.splitlines().index("        elif isinstance(value, datetime.date):") + 1
    assert edits[0].after.startswith("        elif isinstance(value, datetime.date):")
    assert (first, edits[0].new_start, edits[0].new_end) == (269, 269, 274)
    assert exact_edit.with_edits(old, new, {(edits[0].old_start, edits[0].new_start)}) == new
    assert exact_edit.with_edits(old, new, set()) == old
    # Without git, difflib lines them up: one line higher, the fault of 30 Nov; the edit still applies whole.
    exact_edit._opcodes.cache_clear()
    monkeypatch.setattr(exact_edit, "_git_hunks", lambda *_: None)
    fallback = exact_edit.edits_between("aiohttp/web_response.py", old, new)
    assert len(fallback) == 1 and fallback[0].new_start == first - 1
    assert exact_edit.with_edits(old, new, {(fallback[0].old_start, fallback[0].new_start)}) == new
    exact_edit._opcodes.cache_clear()

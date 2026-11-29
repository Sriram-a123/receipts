"""Tests for step 5.2, the verdict table.

WHAT is tested, and WHY
    Every row of page 02's table, in its order, because the order decides the
    verdict when several rows could fit. The two mistakes that matter most:
    - blaming the developer for a flaky test (target: never), and
    - excusing a real bug as "environment" or "flaky".
    The environment names are checked on real error lines of the kinds pip, the
    kernel and pytest-timeout print.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from receipts.verdicts import (
    ALREADY_FAILING,
    CAUSED,
    CAUSED_CANNOT_START,
    CAUSED_TEST_ORDER,
    ENVIRONMENT,
    FLAKY_KNOWN,
    FLAKY_MAY_BE_NEW,
    FLAKY_NOT_LINKED,
    UNDETERMINED,
    Evidence,
    environment_problem,
    failure_signature,
    give_verdict,
)

FAIL3 = [False, False, False]
PASS3 = [True, True, True]


@pytest.mark.parametrize(
    ("evidence", "expected"),
    [
        (Evidence(cannot_start_new=True, starts_on_old=True), CAUSED_CANNOT_START),
        (Evidence(new_reruns_passed=PASS3, order_dependent=True), CAUSED_TEST_ORDER),
        # Passes alone; in step 4's order it fails on the new code and on the old code, 3 of 3 each: row 4.
        (Evidence(new_reruns_passed=PASS3, ran_changed_line=True, order_fails_on_both=True), ALREADY_FAILING),
        (Evidence(new_reruns_passed=FAIL3, old_runs_passed=[True, True]), CAUSED),
        (Evidence(new_reruns_passed=FAIL3, old_runs_passed=[False, False]), ALREADY_FAILING),
        (
            Evidence(
                new_reruns_passed=FAIL3,
                old_runs_passed=[False, False],
                environment_new="the disk was full",
                environment_old="the disk was full",
            ),
            ENVIRONMENT,
        ),
        (Evidence(box_broke=True), ENVIRONMENT),
        # Fails on both codes, but only the new one names a machine problem: row 4, "already failing".
        (
            Evidence(
                new_reruns_passed=FAIL3, old_runs_passed=[False, False], environment_new="the disk was full"
            ),
            ALREADY_FAILING,
        ),
        (Evidence(new_reruns_passed=[False, True, True], failed_on_main_runs=4), FLAKY_KNOWN),
        (Evidence(new_reruns_passed=[True, True, False], ran_changed_line=False), FLAKY_NOT_LINKED),
        (Evidence(new_reruns_passed=[True, False, False], ran_changed_line=True), FLAKY_MAY_BE_NEW),
        (Evidence(new_reruns_passed=FAIL3, old_runs_passed=[True, False]), UNDETERMINED),
        (Evidence(), UNDETERMINED),
    ],
)
def test_each_row_of_the_table(evidence, expected):
    assert give_verdict(evidence).name == expected


def test_a_flaky_test_is_never_blamed_on_the_developer():
    # Passing even one rerun rules out "caused", whatever else is true.
    for runs in ([True, False, False], [False, True, False], [False, False, True]):
        verdict = give_verdict(
            Evidence(new_reruns_passed=runs, old_runs_passed=[True, True], ran_changed_line=True)
        )
        assert not verdict.name.startswith("caused")


def test_environment_needs_the_same_problem_on_the_old_code():
    # A disk-full message seen only on the new code is not enough to excuse the failure.
    only_new = Evidence(
        new_reruns_passed=FAIL3, old_runs_passed=[True, True], environment_new="the disk was full"
    )
    assert give_verdict(only_new).name == "caused"  # page 02, row 3: fails every rerun new, passes old


def test_which_verdicts_turn_the_mark_red_and_which_the_ai_explains():
    caused = give_verdict(Evidence(new_reruns_passed=FAIL3, old_runs_passed=[True, True]))
    assert caused.turns_mark_red and caused.ai_explains
    known = give_verdict(Evidence(new_reruns_passed=[True, True, False], failed_on_main_runs=2))
    assert not known.turns_mark_red and not known.ai_explains
    assert give_verdict(Evidence()).turns_mark_red  # undetermined: could not rule the change out


KINDS = Path(__file__).parent / "fixtures" / "junit_kinds"


def test_machine_problems_are_read_from_exact_signals_only():
    from receipts.investigate import box_stopped, failures_from_report
    from receipts.verdicts import DISK, MEMORY, TIME

    real = {f["test"].split("::")[-1]: f["text"] for f in failures_from_report(KINDS / "machine.xml")}
    assert environment_problem(real["test_memory"]) == MEMORY  # pytest's last line: "path:line: MemoryError"
    assert environment_problem(real["test_disk_full"]) == DISK  # Python's own form: "[Errno 28] ..."
    # The box's own records, from its exit status and its time (124: `timeout`; 137: killed).
    assert environment_problem(box_stopped(124, 61.0, 60)) == TIME
    assert environment_problem(box_stopped(137, 71.0, 60)) == TIME  # killed by `timeout` after its limit
    assert environment_problem(box_stopped(137, 5.0, 60)) == MEMORY  # killed long before: the memory limit
    assert box_stopped(1, 5.0, 60) is None  # tests failed: the report says how
    # Not machine problems: the project's own per-test limit (aiohttp's real CI line, pytest-timeout), a
    # package server message (installing happens before any test; its failure leaves no result at all), and
    # an assert. Wording is never read.
    ci_line = ("FAILED tests/test_connector.py::test_start_tls_connection_returns_none - Failed: Timeout (>120.0s)"
               " from pytest-timeout.")  # fmt: skip
    assert environment_problem(ci_line) is None
    assert environment_problem("ERROR: Could not find a version that satisfies the requirement yarl") is None
    assert environment_problem(_real_assert()) is None


def _real_assert() -> str:
    from receipts.investigate import failures_from_report

    return next(
        f["text"] for f in failures_from_report(KINDS / "kinds.xml") if f["test"].endswith("test_assert")
    )


def test_failure_signature_ignores_what_changes_every_time():
    a = failure_signature(
        "ConnectionResetError: [Errno 104] at 0x7f3a2c1b0 in /home/runner/work/x.py line 12"
    )
    b = failure_signature("ConnectionResetError: [Errno 104] at 0x55aa01ff0 in /tmp/other/x.py line 99")
    assert a == b
    assert failure_signature("ValueError: 'abc' is bad") == failure_signature("ValueError: 'xyz' is bad")

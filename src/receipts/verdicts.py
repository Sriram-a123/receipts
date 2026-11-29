"""Step 5.2, "Give the verdict": read a failed test's evidence against page 02's fixed table.

WHAT this file does
    `give_verdict(evidence)` takes what the experiments of step 5.1 showed for one
    failed test and returns the verdict from page 02's table, checked from the
    top; the first row that fits wins:

      1 the tests cannot start on the new code, but start on the old code
            -> "caused: cannot start"                         (AI may explain)
      2 passes alone 3/3, fails in the replayed order 3/3, that order passes on
        the old code 3/3 (receipts.order)
            -> "caused: test order"                            (AI may explain)
        (the order check was needed but hit its limit -> "undetermined", row 9)
      3 fails every rerun on the new code, passes on the old code
            -> "caused"                                        (AI may explain)
      4 fails on the new code and on the old code
            -> "already failing"                               (fixed wording)
      5 a named environment problem, also seen on the old code, or the box broke
            -> "environment"                                   (fixed wording)
      6 passes at least one rerun, failed on the main code in the last 50 runs
            -> "flaky, known"                                  (fixed wording)
      7 passes at least one rerun, runs none of the changed lines, no record
            -> "flaky, not linked"                             (fixed wording)
      8 passes at least one rerun, runs changed lines, no record
            -> "flaky, may be new"                             (cautious, with counts)
      9 none of the above
            -> "undetermined"                                  (evidence shown as is)

    `environment_problem(text)` names a machine problem from exact signals (the
    box's exit status and time, the error's type, Python's error number), or
    returns None; never from the wording of a message.

WHY it exists
    "Is this failure my fault?" is the first thing a developer asks. Answering it
    by rule, from runs, means the answer never depends on an AI's opinion: at
    trivago, models reading a failure tended to blame the newest change. The AI
    only words an explanation AFTER a run-based verdict of "caused".

WHY this particular way
    - The table and its order are fixed by the design; a flaky test that fails
      one run in ten would fail three fresh reruns in a row only once in a
      thousand, so "fails every rerun" is strong evidence.
    - Environment problems count only BY NAME (package server unreachable,
      out of memory, disk full, box timeout) and only when the old code shows
      the same problem: otherwise a real bug could be excused as "environment".
    - A test that could not even be loaded is never "environment": a change that
      breaks an import is the most common error of all, and it is the author's.

EXAMPLE (page 02's example failure)
    give_verdict(Evidence(new_reruns_passed=[True, True, True], old_runs_passed=[True, True],
                          ran_changed_line=False, failed_on_main_runs=4))
    -> Verdict("flaky, known", ai_explains=False)
"""

from __future__ import annotations

import errno
import re
from dataclasses import dataclass, field

CAUSED_CANNOT_START = "caused: cannot start"
CAUSED_TEST_ORDER = "caused: test order"
CAUSED = "caused"
ALREADY_FAILING = "already failing"
ENVIRONMENT = "environment"
FLAKY_KNOWN = "flaky, known"
FLAKY_NOT_LINKED = "flaky, not linked"
FLAKY_MAY_BE_NEW = "flaky, may be new"
UNDETERMINED = "undetermined"

# Verdicts that turn Receipts' own mark on the pull request red (page 02, step 5.2).
RED_VERDICTS = {CAUSED_CANNOT_START, CAUSED_TEST_ORDER, CAUSED, UNDETERMINED}

# Receipts' own words for what the box itself saw, written by the runners from the box's exit status and its
# time (receipts.investigate.box_stopped), so a machine problem is read from facts, never from the wording of
# someone else's message.
BOX_TIMED_OUT = "the box ran out of time"  # the box's own time limit stopped the run
BOX_KILLED = "the box was killed before its time limit"  # by the kernel, at the box's memory limit
TIME = "the box ran out of time"
MEMORY = "memory ran out"
DISK = "the disk was full"


@dataclass
class Evidence:
    """What step 5.1's experiments showed for one failed test."""

    new_reruns_passed: list[bool] = field(default_factory=list)  # 3 fresh reruns, alone, new code
    old_runs_passed: list[bool] = field(default_factory=list)  # 2 runs, alone, old code
    ran_changed_line: bool = False  # from step 4's coverage of this test
    failed_on_main_runs: int = 0  # in step 1's history (the last full runs on the main code, 50 at most)
    cannot_start_new: bool = False  # the tests could not even be loaded on the new code
    starts_on_old: bool = False  # ... but they load on the old code
    environment_new: str | None = None  # named environment problem seen on the new code
    environment_old: str | None = None  # ... and on the old code
    box_broke: bool = False  # the box itself failed (no result at all)
    order_dependent: bool = (
        False  # the order check: fails in the replayed order 3/3, passes so on the old code 3/3
    )
    order_not_checked: bool = False  # the order check was needed but hit its limit (page 02: "undetermined")
    order_fails_on_both: bool = False  # the replayed order fails 3 of 3 on the new code AND 3 of 3 on the old


@dataclass(frozen=True)
class Verdict:
    name: str
    ai_explains: bool  # whether step 5.4 may write an explanation (only for "caused" kinds and "may be new")
    turns_mark_red: bool


def _verdict(name: str, ai_explains: bool = False) -> Verdict:
    return Verdict(name=name, ai_explains=ai_explains, turns_mark_red=name in RED_VERDICTS)


def give_verdict(evidence: Evidence) -> Verdict:
    """The first row of page 02's table that fits."""
    e = evidence
    if e.cannot_start_new and e.starts_on_old:
        return _verdict(CAUSED_CANNOT_START, ai_explains=True)
    if e.order_dependent:
        return _verdict(CAUSED_TEST_ORDER, ai_explains=True)
    if e.order_not_checked:  # it passes alone, and the order that broke it could not be replayed
        return _verdict(UNDETERMINED)
    if (
        e.box_broke
    ):  # no rerun produced any result: these are not failures of the test, and never the author's
        return _verdict(ENVIRONMENT)
    fails_every_new = bool(e.new_reruns_passed) and not any(e.new_reruns_passed)
    passes_old = bool(e.old_runs_passed) and all(e.old_runs_passed)
    fails_old = bool(e.old_runs_passed) and not any(e.old_runs_passed)
    # Row 3 holds even when the failure names a machine problem: such a problem counts as "environment" only
    # if the old code shows it too (page 02). A change that makes a test run out of memory, or hang, every
    # time, while the old code passes, is the change's fault.
    if fails_every_new and passes_old:
        return _verdict(CAUSED, ai_explains=True)
    if fails_every_new and fails_old:
        # Row 4, except when both codes show the same named machine problem: row 5's "environment" is then
        # the truer name, and both verdicts mean nothing to do in this pull request (page 02). Failing on both
        # with different errors stays "already failing", as the table's order says.
        same_problem = e.environment_new is not None and e.environment_old == e.environment_new
        return _verdict(ENVIRONMENT if same_problem else ALREADY_FAILING)
    if e.order_fails_on_both:
        # Row 4 for a test that passes alone: in the order step 4 ran it, it fails on the new code AND on the old
        # code, every time. It was already failing that way before this change; it is not flaky.
        return _verdict(ALREADY_FAILING)
    if e.environment_new and e.environment_old == e.environment_new:
        return _verdict(ENVIRONMENT)
    if any(e.new_reruns_passed):
        if e.failed_on_main_runs > 0:
            return _verdict(FLAKY_KNOWN)
        if not e.ran_changed_line:
            return _verdict(FLAKY_NOT_LINKED)
        return _verdict(FLAKY_MAY_BE_NEW, ai_explains=True)
    return _verdict(UNDETERMINED)


def environment_problem(text: str) -> str | None:
    """The machine problem a failure shows (page 02's named problems), from exact signals only.

    - the box's own time limit stopped the run (Receipts' record of the box's exit status) -> TIME
    - the box was killed before its time (the kernel, at the box's memory limit), or the error's type is
      MemoryError (pytest's last report line, "path:line: MemoryError") -> MEMORY
    - an OSError with the "no space left on device" error number, which Python writes as "[Errno 28]" -> DISK
    The fourth, "the package server could not be reached", can only happen while installing, before any test
    runs: the install fails, the box gives no result at all, and that counts as "environment" (box_broke).
    A project's own per-test limit (pytest-timeout) is not the box's: such a test failed, and its reruns and
    the old code decide the verdict like any other failure.
    """
    from receipts.measure import crash_type

    if text.startswith(BOX_TIMED_OUT):
        return TIME
    if text.startswith(BOX_KILLED) or crash_type(text) == "MemoryError":
        return MEMORY
    if f"[Errno {errno.ENOSPC}]" in text:
        return DISK
    return None


_VOLATILE = re.compile(r"(0x[0-9a-fA-F]+|\b\d+(\.\d+)?\b|/[\w./-]+|'[^']*'|\"[^\"]*\")")


def failure_signature(text: str) -> str:
    """The failure's text with the parts that change every time removed (addresses,
    numbers, paths, quoted values), so the same error matches across runs."""
    first_line = next((line.strip() for line in text.splitlines() if line.strip()), "")
    return _VOLATILE.sub("_", first_line)[:200]

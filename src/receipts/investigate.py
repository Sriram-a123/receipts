"""Step 5.1, "Collect the evidence", then 5.2's verdict, for every failed test (no AI).

WHAT this file does
    `investigate(...)` reads the report of step 4's run of the chosen tests and,
    for each test that failed:
      1. reruns it ALONE, three times, on the new code, each time in a fresh box
         (a fresh container), so nothing left over from another test can interfere;
      2. runs it alone, twice, on the old code (the commit the record was made
         from), in a box built from that commit;
      3. reads from step 4's coverage whether it ran any changed line;
      4. looks it up in the history: did it fail on the main code in the last
         50 full runs?
      5. names an environment problem, if the failure text shows one;
    and then gives the verdict with receipts.verdicts.give_verdict.
    If more than 10 failures share one error, they are one group: three of them
    get the experiments and the whole group takes their verdict, or
    "undetermined" if the three disagree.

WHY it exists
    "Is this my fault?" must be answered by runs, never by an opinion. These
    are the same experiments a careful person would do, done the same way on
    every pull request.

WHY this particular way
    - Every rerun starts a new container with `--network none`: a fresh process
      and nothing shared, as page 02 requires.
    - Reruns switch off coverage and parallel workers (`--no-cov`, `-n 0`, each
      only when its pytest add-on is installed: receipts.box.single_run_args):
      one test needs neither, and both slow the start.
    - The old code is checked out next to the new code as a git worktree and
      gets its own installed packages, so "fails on the old code too" really
      means the old code with the old packages.
    - A test that was skipped on a rerun counts as not failing: a skip is not
      evidence that the change broke it.
    - Large groups are capped at three investigated tests to save runs; the
      grouping uses receipts.verdicts.failure_signature.

EXAMPLE
    results = investigate(chosen_report=Path("receipts-out/chosen.xml"), ...)
    results[0]["verdict"] -> "flaky, known"
"""

from __future__ import annotations

import subprocess
import time
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from coverage import CoverageData

from receipts.box import TIMED_OUT_EXIT, single_run_args
from receipts.measure import NO_REPORT, time_limit
from receipts.order import SECONDS as ORDER_SECONDS
from receipts.order import Replay, earlier_in_lane, order_check
from receipts.record import context_to_node_id, node_id, relative_measured
from receipts.verdicts import (
    BOX_KILLED,
    BOX_TIMED_OUT,
    RED_VERDICTS,
    Evidence,
    environment_problem,
    failure_signature,
    give_verdict,
)

NEW_RERUNS = 3
OLD_RUNS = 2
GROUP_LIMIT = 10
GROUP_SAMPLE = 3

# A function that runs one test alone in a fresh box and says whether it passed, with its failure text.
RunOne = Callable[[str], tuple[bool, str]]


def failures_from_report(report: Path) -> list[dict[str, str]]:
    """The failed tests of a JUnit report: their names and the text of their failure."""
    failed: dict[str, dict[str, Any]] = {}
    for testcase in ElementTree.parse(report).iter("testcase"):
        problem = testcase.find("failure")
        if problem is None:
            problem = testcase.find("error")
        if problem is None:
            continue
        text = (problem.get("message") or "") + "\n" + (problem.text or "")
        name = node_id(testcase)
        if name in failed:  # the same test twice (failed, then an error while tearing down): one failure
            failed[name]["text"] += "\n" + text
            continue
        failed[name] = {"test": name, "text": text, "collection": "collection failure" in text}
    return list(failed.values())


def tests_that_ran_lines(
    coverage_file: Path, changed_lines: dict[str, list[int]], root: Path | None = None
) -> set[str]:
    """The tests that ran at least one of the changed lines (from step 4's per-test coverage)."""
    if not coverage_file.exists():
        return set()
    data = CoverageData(str(coverage_file))
    data.read()
    measured = relative_measured(data, root or Path.cwd())
    found: set[str] = set()
    for path, lines in changed_lines.items():
        if path not in measured:
            continue
        wanted = set(lines)
        for line, contexts in data.contexts_by_lineno(measured[path]).items():
            if line in wanted:
                found.update(t for t in map(context_to_node_id, contexts) if t)
    return found


def _group(failures: list[dict[str, str]]) -> list[list[dict[str, str]]]:
    by_signature: dict[str, list[dict[str, str]]] = defaultdict(list)
    for failure in failures:
        by_signature[failure_signature(failure["text"])].append(failure)
    groups: list[list[dict[str, str]]] = []
    for members in by_signature.values():
        if len(members) > GROUP_LIMIT:
            groups.append(members)
        else:
            groups.extend([member] for member in members)
    return groups


def investigate(
    *,
    failures: list[dict[str, str]],
    run_new: RunOne,
    run_old: RunOne | None,
    ran_changed_line: set[str],
    history: list[dict[str, Any]],
    loads_on_old: Callable[[str], bool] | None = None,
    order: dict[str, list[str]] | None = None,
    replay_new: Replay | None = None,
    replay_old: Replay | None = None,
) -> list[dict[str, Any]]:
    """Evidence and verdict for every failure (or every group of more than 10 with one error).

    With the order of step 4's run (`order`) and the replay functions, a failure
    that passes alone 3 times out of 3 also gets the order check (receipts.order).
    """
    failed_on_main: dict[str, int] = defaultdict(int)
    for run in history:
        for test in run.get("not_passed", {}):
            failed_on_main[test] += 1

    results: list[dict[str, Any]] = []
    order_checks: dict[str, dict[str, Any]] = {}
    for group in _group(failures):
        sample = group[:GROUP_SAMPLE] if len(group) > GROUP_LIMIT else group
        verdicts = []
        for failure in sample:
            test = failure["test"]
            evidence = Evidence(
                ran_changed_line=test in ran_changed_line,
                failed_on_main_runs=failed_on_main.get(test, 0),
                environment_new=environment_problem(failure["text"]),
            )
            if failure.get("collection"):
                evidence.cannot_start_new = True
                evidence.starts_on_old = bool(loads_on_old(test)) if loads_on_old is not None else False
            else:
                new_runs = [run_new(test) for _ in range(NEW_RERUNS)]
                evidence.new_reruns_passed = [passed for passed, _ in new_runs]
                # A problem the box itself recorded on every failed rerun (its time limit, its memory) counts.
                named = {environment_problem(text) for passed, text in new_runs if not passed}
                if evidence.environment_new is None and len(named) == 1 and None not in named:
                    evidence.environment_new = named.pop()
                evidence.box_broke = all(
                    not passed and text.startswith(NO_REPORT) for passed, text in new_runs
                )
                if order and replay_new is not None and all(evidence.new_reruns_passed):
                    check = order_check(test, earlier_in_lane(order, test), replay_new, replay_old)
                    evidence.order_dependent = bool(check.get("order_dependent"))
                    evidence.order_not_checked = check["status"] == "not checked"
                    in_order_new, in_order_old = (
                        check.get("failed_in_order_new", []),
                        check.get("failed_in_order_old", []),
                    )
                    evidence.order_fails_on_both = bool(in_order_new and all(in_order_new) and in_order_old
                                                        and all(in_order_old))  # fmt: skip
                    order_checks[test] = check
                if run_old is not None:
                    old_runs = [run_old(test) for _ in range(OLD_RUNS)]
                    evidence.old_runs_passed = [passed for passed, _ in old_runs]
                    old_text = "\n".join(text for passed, text in old_runs if not passed)
                    evidence.environment_old = environment_problem(old_text) if old_text else None
            verdict = give_verdict(evidence)
            verdicts.append(verdict)
            results.append(
                {
                    "test": test,
                    "verdict": verdict.name,
                    "turns_mark_red": verdict.turns_mark_red,
                    "ai_explains": verdict.ai_explains,
                    "evidence": {
                        "new_reruns_passed": evidence.new_reruns_passed,
                        "old_runs_passed": evidence.old_runs_passed,
                        "ran_changed_line": evidence.ran_changed_line,
                        "failed_on_main_runs": evidence.failed_on_main_runs,
                        "history_runs": len(
                            history
                        ),  # how many full runs on the main code that count is out of
                        "environment": evidence.environment_new,
                        "cannot_start": evidence.cannot_start_new,
                        **({"order_check": order_checks[test]} if test in order_checks else {}),
                    },
                    "failure": failure["text"].strip()[:2000],
                }
            )
        if len(group) > GROUP_LIMIT:
            names = {v.name for v in verdicts}
            group_verdict = names.pop() if len(names) == 1 else "undetermined"
            for failure in group[GROUP_SAMPLE:]:
                results.append(
                    {
                        "test": failure["test"],
                        "verdict": group_verdict,
                        "turns_mark_red": group_verdict in RED_VERDICTS,
                        "ai_explains": False,
                        "evidence": {"grouped_with": [f["test"] for f in sample]},
                        "failure": failure["text"].strip()[:500],
                    }
                )
    return results


KILLED_EXIT = (
    137  # 128 + SIGKILL: the kernel at the box's memory limit, or `timeout --kill-after` after the limit
)


def box_stopped(returncode: int, seconds: float, limit: int) -> str | None:
    """Receipts' own record of a box run that was stopped, from its exit status and its time; None otherwise."""
    if returncode == TIMED_OUT_EXIT or (returncode == KILLED_EXIT and seconds >= limit):
        return f"{BOX_TIMED_OUT} ({limit} s)"
    if returncode == KILLED_EXIT:
        return f"{BOX_KILLED} ({seconds:.0f} s of {limit} s)"
    return None


def box_runner(
    box_cli: list[str], workdir: Path, report_dir: Path, durations: dict[str, float] | None = None
) -> RunOne:
    """A RunOne that reruns one test alone in a fresh box, through the `receipts box pytest` command.

    Each call is a new `docker run` (a fresh container), with no network, no
    coverage and no parallel workers; the JUnit report of that single run says
    whether the test passed.
    """
    counter = {"n": 0}

    def run(test: str) -> tuple[bool, str]:
        counter["n"] += 1
        report = report_dir / f"rerun-{counter['n']}.xml"
        report.unlink(missing_ok=True)  # an earlier step's report of this name is never read as this run's
        limit = time_limit([test], durations or {})  # step 6's rule: measured, never guessed
        started = time.monotonic()
        done = subprocess.run(
            [*box_cli, "pytest", "--time-limit", str(limit), "--", *single_run_args(workdir), "-p",
             "no:cacheprovider", f"--junitxml={report}", test],
            cwd=workdir, check=False, capture_output=True, text=True, errors="replace",
        )  # fmt: skip
        stopped = box_stopped(done.returncode, time.monotonic() - started, limit)
        if stopped:
            return False, stopped
        if not report.exists():
            return False, f"{NO_REPORT}: {(done.stderr or done.stdout)[-400:]}"
        failed = failures_from_report(report)
        return (not failed), "\n".join(f["text"] for f in failed)

    return run


def box_tests_runner(box_cli: list[str], workdir: Path, report_dir: Path):
    """Run several tests together in one fresh box (no coverage, no parallel workers, within a time limit).

    Returns, for each call: {"failed": [node ids], "timed_out": bool, "texts": {node id: failure text}}.
    """
    counter = {"n": 0}

    def run(tests: list[str], time_limit: int) -> dict:
        counter["n"] += 1
        report = report_dir / f"group-{counter['n']}.xml"
        report.unlink(missing_ok=True)  # an earlier step's report of this name is never read as this run's
        started = time.monotonic()
        done = subprocess.run(
            [*box_cli, "pytest", "--time-limit", str(time_limit), "--", *single_run_args(workdir),
             "-p", "no:cacheprovider", f"--junitxml={report}", *tests],
            cwd=workdir, check=False, capture_output=True, text=True, errors="replace",
        )  # fmt: skip
        seconds = round(time.monotonic() - started, 1)
        if box_stopped(
            done.returncode, seconds, time_limit
        ):  # the tests did not finish (a planted bug: caught)
            return {"failed": [], "timed_out": True, "texts": {}, "seconds": seconds}
        if not report.exists():  # the box failed: no test result at all, never "they all failed"
            error = (done.stderr or done.stdout)[-500:]
            return {"failed": [], "timed_out": False, "texts": {}, "box_error": error, "seconds": seconds}
        failed = failures_from_report(report)
        return {"failed": [f["test"] for f in failed], "timed_out": False,
                "texts": {f["test"]: f["text"] for f in failed}, "seconds": seconds}  # fmt: skip

    return run


def box_replay(
    box_cli: list[str], workdir: Path, report_dir: Path, durations: dict[str, float] | None = None
):
    """A Replay: run tests in exactly this order in one fresh box (one process), and say if the LAST one failed.

    The tests are passed through a file (pytest's "@file"), so 2,000 names fit;
    pytest runs explicitly named tests in the order they are given. A run that
    produced no report counts as "did not fail": a broken box must never make a
    failure look like the author's.
    """
    counter = {"n": 0}

    def replay(tests: list[str]) -> bool:
        counter["n"] += 1
        names = report_dir / f"replay-{counter['n']}.txt"
        report = report_dir / f"replay-{counter['n']}.xml"
        report.unlink(missing_ok=True)  # an earlier step's report of this name is never read as this run's
        names.write_text("".join(f"{t}\n" for t in tests))
        # Step 6's rule for the time (measured, never guessed), never past the order check's own 10 minutes.
        limit = min(time_limit(tests, durations or {}), ORDER_SECONDS)
        subprocess.run(
            [*box_cli, "pytest", "--time-limit", str(limit), "--", *single_run_args(workdir), "-p",
             "no:cacheprovider", f"--junitxml={report}", f"@{names}"],
            cwd=workdir, check=False, capture_output=True, text=True, errors="replace",
        )  # fmt: skip
        if not report.exists():
            return False
        return tests[-1] in {f["test"] for f in failures_from_report(report)}

    return replay

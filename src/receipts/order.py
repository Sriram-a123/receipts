"""Step 4.4 "Save the order", and step 5's order check and its search for the earlier test to blame (no AI).

WHAT this file does
    - `read_order(log)`: the order the tests ran in, lane by lane, from pytest's
      verbose output of step 4's run (with parallel workers, each worker is a
      lane: "[gw3] [ 41%] PASSED tests/test_x.py::test_y").
    - `earlier_in_lane(order, test)`: the tests that ran before it in its lane.
    - `order_check(...)` (5.1): for a failed test that passes alone, replay the
      tests that ran before it, in the same order, then the test itself: three
      times on the new code and three times on the old code. "Fails in the
      replayed order 3 of 3, and that order passes on the old code 3 of 3" is
      the evidence for "caused by this change (test order)".
    - `find_polluter(...)` (5.3): which earlier test leaves something behind,
      by halving the list of earlier tests until one is left (the method of the
      tool detect-test-pollution).

WHY it exists
    Some tests fail only after certain other tests, because an earlier test
    leaves a file, a setting or an open connection behind. Run alone, such a
    test passes, and a careless verdict would call it flaky.

WHY this particular way
    - The order comes from step 4's own run, so the replay is the order that
      really happened, lane by lane.
    - Page 02's limits: at most 2,000 earlier tests and 10 minutes; past that the
      check says "not checked" (and the verdict is "undetermined") instead of
      guessing.
    - The runs are given as functions, so this file is tested without a box.

EXAMPLE
    order = read_order(Path("receipts-out/chosen-log.txt").read_text())
    result = order_check(test, earlier_in_lane(order, test), replay_new, replay_old)
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from typing import Any

MAX_EARLIER = 2000  # page 02, 5.1
SECONDS = 600  # page 02, 5.1: 10 minutes
REPLAYS = 3
_STATUS = "PASSED|FAILED|ERROR|SKIPPED|XFAIL|XPASS"
_WORKER = re.compile(rf"^\[(gw\d+)\]\s+\[\s*\d+%\]\s+({_STATUS})\s+(.+?)\s*$")
_PLAIN = re.compile(rf"^(\S.*::\S.*?)\s+({_STATUS})(\s+\[\s*\d+%\])?\s*$")

# Replay: run these tests in this order in a fresh box; True if the LAST one failed.
Replay = Callable[[list[str]], bool]


def read_order(log: str) -> dict[str, list[str]]:
    """Lane -> the tests in the order they ran ("main" when there were no parallel workers)."""
    lanes: dict[str, list[str]] = {}
    for line in log.splitlines():
        worker = _WORKER.match(line)
        if worker:
            lanes.setdefault(worker.group(1), []).append(worker.group(3))
            continue
        plain = _PLAIN.match(line)
        if plain:
            lanes.setdefault("main", []).append(plain.group(1))
    return lanes


def earlier_in_lane(order: dict[str, list[str]], test: str) -> list[str] | None:
    """The tests that ran before this one in its lane; None if the test is not in the log."""
    for tests in order.values():
        if test in tests:
            return tests[: tests.index(test)]
    return None


def order_check(
    test: str,
    earlier: list[str] | None,
    replay_new: Replay,
    replay_old: Replay | None,
    *,
    seconds: float = SECONDS,
    clock: Callable[[], float] = time.monotonic,
) -> dict[str, Any]:
    """Replay the lane before the test, 3 times on the new code, then 3 times on the old code."""
    if earlier is None:
        return {"status": "not checked", "reason": "the order of step 4's run was not recorded"}
    if not earlier:
        return {"status": "checked", "order_dependent": False, "reason": "it ran first in its lane"}
    if len(earlier) > MAX_EARLIER:
        return {"status": "not checked", "reason": f"more than {MAX_EARLIER} tests ran before it"}
    started = clock()
    sequence = [*earlier, test]
    new: list[bool] = []
    for _ in range(REPLAYS):
        if clock() - started > seconds:
            return {"status": "not checked", "reason": "the replay hit its 10-minute limit"}
        new.append(replay_new(sequence))
    result: dict[str, Any] = {"status": "checked", "earlier": len(earlier), "failed_in_order_new": new}
    if not all(new):
        result["order_dependent"] = False
        return result
    if replay_old is None:
        return {"status": "not checked", "reason": "the old code could not be set up"}
    old: list[bool] = []
    for _ in range(REPLAYS):
        if clock() - started > seconds:
            return {"status": "not checked", "reason": "the replay hit its 10-minute limit"}
        old.append(replay_old(sequence))
    result["failed_in_order_old"] = old
    result["order_dependent"] = not any(old)
    return result


def find_polluter(test: str, earlier: list[str], replay: Replay, *, max_runs: int = 24) -> dict[str, Any]:
    """Halve the earlier tests until the one that makes this test fail is left (or a limit is reached)."""
    runs = 0

    def fails(before: list[str]) -> bool:
        nonlocal runs
        runs += 1
        return replay([*before, test])

    if fails([]):
        return {"polluter": None, "runs": runs, "reason": "the test fails even alone"}
    suspects = list(earlier)
    while len(suspects) > 1:
        if runs + 2 > max_runs:
            return {"polluter": None, "runs": runs, "reason": f"more than {max_runs} runs were needed"}
        half = len(suspects) // 2
        first, second = suspects[:half], suspects[half:]
        if fails(first):
            suspects = first
        elif fails(second):
            suspects = second
        else:
            return {"polluter": None, "runs": runs, "reason": "it needs more than one earlier test together"}
    if suspects and fails(suspects):
        return {"polluter": suspects[0], "runs": runs}
    return {"polluter": None, "runs": runs, "reason": "no single earlier test makes it fail"}

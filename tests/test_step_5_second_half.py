"""Tests for the second half of step 5: the order check, the exact edit, packages, memory, explanations.

WHAT is tested, and WHY
    - The order of a REAL run (aiohttp's 12 last_modified tests on two parallel
      workers, verbose output) is read lane by lane, including test names with
      spaces inside their parameters.
    - The order check gives "order dependent" only for 3 of 3 failures in the
      replayed order AND 3 of 3 passes of that order on the old code; past its
      limits it says "not checked", and the verdict is then "undetermined".
    - The polluter search halves the earlier tests down to the one to blame.
    - The exact edit: on a REAL aiohttp file with three edits, only one of which
      breaks the test, delta debugging finds that one edit within the run limit;
      past the limit the answer is "the whole pull request"; with several
      commits, the commit that introduced the failure is found first.
    - Packages that moved are named; editable installs are ignored.
    - The failure memory counts other pull requests in the last 7 days only.
    - 5.4: a cause whose suspect line is not a changed line is dropped; two calls
      that come out as predicted give "supported"; a wrong prediction gets one
      retry, then "not supported"; a trigger that does not run the edited lines
      is refused; failures with the same error share one explanation.
"""

from __future__ import annotations

from pathlib import Path

from receipts.ai.explain import Explainer, evidence_items
from receipts.ai.model import StandInModel
from receipts.exact_edit import FAIL, PASS, edits_between, find_exact_edit
from receipts.memory import remember, seen_elsewhere
from receipts.order import earlier_in_lane, find_polluter, order_check, read_order
from receipts.packages import moved, parse_freeze, sentence
from receipts.verdicts import Evidence, failure_signature, give_verdict

FIXTURES = Path(__file__).parent / "fixtures"
LOG = (FIXTURES / "order" / "chosen-log.txt").read_text()
SOURCE = (FIXTURES / "sample_last_modified" / "aiohttp" / "web_response.py").read_text()
PATH = "aiohttp/web_response.py"


def test_order_is_read_lane_by_lane_from_a_real_run():
    order = read_order(LOG)
    assert set(order) == {"gw0", "gw1"} and sum(len(v) for v in order.values()) == 12
    odd = "tests/test_web_response.py::test_last_modified_string_invalid[Tue, 08 Oct 2000 00:56:80 GMT]"
    assert odd in order["gw0"]
    earlier = earlier_in_lane(order, "tests/test_web_response.py::test_last_modified_reset")
    assert earlier == ["tests/test_web_response.py::test_last_modified_initial",
                       "tests/test_web_response.py::test_last_modified_string"]  # fmt: skip
    plain = read_order("tests/a.py::test_x PASSED                 [ 50%]\ntests/a.py::test_y FAILED [100%]\n")
    assert plain == {"main": ["tests/a.py::test_x", "tests/a.py::test_y"]}


def test_order_check_needs_3_of_3_on_both_sides():
    always, never = (lambda seq: True), (lambda seq: False)
    assert order_check("t", ["a", "b"], always, never)["order_dependent"] is True
    assert order_check("t", ["a", "b"], always, always)["order_dependent"] is False
    flaky = iter([True, False, True])
    assert order_check("t", ["a"], lambda seq: next(flaky), never)["order_dependent"] is False
    assert order_check("t", ["a"] * 2001, always, never)["status"] == "not checked"
    ticks = iter([0, 0, 0, 700])
    result = order_check("t", ["a"], always, never, clock=lambda: next(ticks))
    assert result["status"] == "not checked"
    assert give_verdict(Evidence(new_reruns_passed=[True] * 3, old_runs_passed=[True] * 2,
                                 order_not_checked=True)).name == "undetermined"  # fmt: skip
    assert give_verdict(Evidence(new_reruns_passed=[True] * 3, old_runs_passed=[True] * 2,
                                 order_dependent=True)).name == "caused: test order"  # fmt: skip


def test_the_polluter_is_found_by_halving():
    earlier = [f"t{n}" for n in range(16)]
    calls = []

    def replay(sequence):
        calls.append(sequence)
        return "t11" in sequence[:-1]

    found = find_polluter("victim", earlier, replay)
    assert found["polluter"] == "t11"
    assert found["runs"] <= 10


def _three_edits() -> tuple[str, str]:
    lines = SOURCE.splitlines(keepends=True)
    new = list(lines)
    new[261] = new[261].replace("if value is None:", "if value is None:  # cleared")  # harmless
    new[268] = new[268].replace("is None", "is not None")  # the breaking edit
    new[289] = new[289] + "\n"  # harmless: a blank line after the setter
    return SOURCE, "".join(new)


def test_exact_edit_finds_the_one_breaking_edit_in_a_real_file():
    old, new = _three_edits()
    assert len(edits_between(PATH, old, new)) == 3

    def outcome(texts):
        return FAIL if "utcoffset() is not None" in texts[PATH] else PASS

    found = find_exact_edit({PATH: (old, new)}, [], outcome)
    assert found["status"] == "found" and len(found["edits"]) == 1
    assert found["edits"][0]["new_lines"] == [269, 269]
    assert "is not None" in found["edits"][0]["after"]
    assert found["runs"] <= 24


def test_exact_edit_past_its_limit_is_the_whole_pull_request():
    old, new = _three_edits()
    result = find_exact_edit({PATH: (old, new)}, [], lambda texts: FAIL, max_runs=1)
    assert result["status"] == "the whole pull request"


def test_exact_edit_finds_the_commit_first():
    old, new = _three_edits()
    middle = old.replace("if value is None:", "if value is None:  # cleared", 1)
    commits = [{"sha": "c1", PATH: middle}, {"sha": "c2", PATH: new}]
    found = find_exact_edit(
        {PATH: (old, new)}, commits, lambda texts: FAIL if "utcoffset() is not None" in texts[PATH] else PASS
    )
    assert found["commit"] == "c2" and found["edits"][0]["new_lines"] == [269, 269]


def test_packages_that_moved_are_named():
    before = parse_freeze("multidict==6.4.3\nYarl==1.20.0\n-e file:///x/aiohttp\n")
    after = parse_freeze("multidict==6.5.0\nyarl==1.20.0\nnew_thing==1\n")
    changes = moved(before, after)
    assert [c["package"] for c in changes] == ["multidict", "new-thing"]
    assert sentence(changes, dependencies_changed=False) == (
        "package multidict moved from version 6.4.3 to 6.5.0; package new-thing appeared (version 1);"
        " no file in this pull request changes dependencies"
    )


def test_failure_memory_counts_other_pull_requests_this_week():
    error = "OSError: [Errno 98] address already in use: ('127.0.0.1', 40123)"
    memory = remember([], 7, [{"failure": error, "verdict": "flaky, known"}], "2026-11-20")
    memory = remember(
        memory, 8, [{"failure": error.replace("40123", "51515"), "verdict": "flaky, known"}], "2026-11-28"
    )
    signature = failure_signature(error)
    assert seen_elsewhere(memory, signature, 9, "2026-11-29") == 1  # pull 7 is older than a week
    assert seen_elsewhere(memory, signature, 8, "2026-11-29") == 0  # its own entry does not count


def _failure(verdict="caused", test="tests/test_web_response.py::test_last_modified_datetime"):
    return {
        "test": test, "verdict": verdict,
        "failure": "AssertionError: assert None == 'Mon, 01 Jan 2001 00:00:00 GMT'\naiohttp/web_response.py:269: in last_modified",
        "evidence": {"new_reruns_passed": [False] * 3, "old_runs_passed": [True] * 2},
        "exact_edit": {"status": "found", "edits": [{"path": PATH, "new_lines": [269, 269], "old_lines": [269, 269],
                                                       "before": "if value.utcoffset() is None:",
                                                       "after": "if value.utcoffset() is not None:"}]},
    }  # fmt: skip


CHANGE = {"changed_files": [{"path": PATH, "kind": "code", "added_lines": [269], "functions":
                             ["StreamResponse.last_modified#setter"], "new_functions": []}]}  # fmt: skip


def _answer(line=269, trigger_new="raises ValueError"):
    return {
        "cause": "The new code inverts the check for a missing time zone.", "suspect_file": PATH,
        "suspect_line": line, "evidence": [1, 7], "fix": "code",
        "trigger": {"code": "from aiohttp import web\nprint('naive')", "old": "ok", "new": trigger_new},
        "control": {"code": "print('aware')", "old": "ok", "new": "ok"},
    }  # fmt: skip


def _explainer(answers, results, lines=None):
    def probe(code, on_new):
        key = ("trigger" if "naive" in code else "control", "new" if on_new else "old")
        return results[key], (lines if lines is not None else {PATH: [262, 269]}) if on_new else None

    return Explainer(model=StandInModel(answers), probe=probe, read_source=lambda p: SOURCE if p == PATH else None,
                     lines_ran=lambda t: [f"{PATH}:269: if value.utcoffset() is None:"],
                     test_code=lambda t: "def test_last_modified_datetime(): ...")  # fmt: skip


RIGHT = {("trigger", "old"): "ok", ("trigger", "new"): "raises ValueError",
         ("control", "old"): "ok", ("control", "new"): "ok"}  # fmt: skip


def test_two_calls_as_predicted_give_supported():
    result = _explainer([_answer()], RIGHT).explain({"failures": [_failure()], "choice": CHANGE})[0]
    assert result["status"] == "supported", result
    assert result["suspect"] == f"{PATH}:269"


def test_a_wrong_prediction_gets_one_retry_then_not_supported():
    wrong = {**RIGHT, ("trigger", "new"): "ok, but different"}
    result = _explainer([_answer(), _answer()], wrong).explain({"failures": [_failure()], "choice": CHANGE})[
        0
    ]
    assert result["status"] == "not supported" and result["attempts"] == 2


def test_a_suspect_outside_the_changed_lines_is_dropped():
    result = _explainer([_answer(line=12)], RIGHT).explain({"failures": [_failure()], "choice": CHANGE})[0]
    assert result["status"] == "dropped" and "not one of the changed lines" in result["reason"]


def test_a_trigger_that_does_not_run_the_edited_lines_is_refused():
    explainer = _explainer([_answer(), _answer()], RIGHT, lines={PATH: [10, 11]})
    result = explainer.explain({"failures": [_failure()], "choice": CHANGE})[0]
    assert result["status"] == "not supported" and "does not run the edited lines" in result["reason"]


def test_failures_with_the_same_error_share_one_explanation():
    second = _failure(test="tests/test_web_response.py::test_last_modified_timestamp")
    results = _explainer([_answer()], RIGHT).explain({"failures": [_failure(), second], "choice": CHANGE})
    assert results[1] == {"test": second["test"], "status": "same as", "same_as": _failure()["test"]}


def test_evidence_is_numbered_and_names_where_the_test_stopped():
    items = evidence_items(_failure(), "def test(): ...", ["x:1: y"], _failure()["exact_edit"])
    assert len(items) == 7
    assert items[1] == f"Where the test stopped: {PATH}:269"
    assert "became 'if value.utcoffset() is not None:'" in items[6]


def test_the_days_ai_spend_is_added_up_once_per_commit_and_old_days_dropped():
    from receipts.memory import add_spend, spent_today

    spend = add_spend({"2026-10-01": {"old": 3.0}}, "2026-11-29", 1.25, "commit-a")
    spend = add_spend(spend, "2026-11-29", 0.5, "commit-b")
    spend = add_spend(
        spend, "2026-11-29", 1.25, "commit-a"
    )  # the same commit posted again: not counted twice
    assert spent_today(spend, "2026-11-29") == 1.75
    assert "2026-10-01" not in spend  # older than 30 days

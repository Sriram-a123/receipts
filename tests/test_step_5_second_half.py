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
from receipts.exact_edit import FAIL, PASS, UNRESOLVED, edits_between, find_exact_edit, with_edits
from receipts.memory import remember, seen_elsewhere
from receipts.order import earlier_in_lane, find_polluter, order_check, read_order
from receipts.packages import moved, parse_freeze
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
    # Any edit made fails the test, none made passes: the check with every edit switched off takes the one
    # allowed run, so the search itself runs past the limit.
    result = find_exact_edit(
        {PATH: (old, new)}, [], lambda texts: FAIL if texts[PATH] != old else PASS, max_runs=1
    )
    assert result["status"] == "the whole pull request"


def test_exact_edit_names_no_edit_when_the_test_fails_with_every_edit_switched_off():
    # The pull request's code edits are not the cause (the test fails on the old code's lines too, for
    # example because the pull request changed the test or its setup): naming one of them would be wrong.
    old, new = _three_edits()
    result = find_exact_edit({PATH: (old, new)}, [], lambda texts: FAIL)
    assert result["status"] == "outside these edits" and result["edits"] == [] and result["runs"] == 1


def test_exact_edit_finds_the_commit_first():
    old, new = _three_edits()
    middle = old.replace("if value is None:", "if value is None:  # cleared", 1)
    commits = [{"sha": "c1", PATH: middle}, {"sha": "c2", PATH: new}]
    found = find_exact_edit(
        {PATH: (old, new)}, commits, lambda texts: FAIL if "utcoffset() is not None" in texts[PATH] else PASS
    )
    assert found["commit"] == "c2" and found["edits"][0]["new_lines"] == [269, 269]


def _commits_with_the_breaking_edit_in_c5() -> tuple[str, str, list[dict[str, str]]]:
    """Eight commits: the two harmless edits early, the breaking one arrives in commit c5."""
    old, new = _three_edits()
    edits = edits_between(PATH, old, new)
    breaking = next(e for e in edits if "is not None" in e.after)
    harmless = [e for e in edits if e is not breaking]

    def state(*chosen):
        return with_edits(old, new, {(e.old_start, e.new_start) for e in chosen})

    texts = [state(harmless[0])] * 3 + [state(*harmless)] * 2 + [state(*harmless, breaking)] * 3
    assert texts[-1] == new
    return old, new, [{"sha": f"c{i}", PATH: text} for i, text in enumerate(texts)]


def _breaks(texts):
    return FAIL if "utcoffset() is not None" in texts[PATH] else PASS


def test_exact_edit_finds_the_commit_by_halving_the_list_of_commits():
    old, new, commits = _commits_with_the_breaking_edit_in_c5()
    found = find_exact_edit({PATH: (old, new)}, commits, _breaks)
    assert found["commit"] == "c5" and found["edits"][0]["new_lines"] == [269, 269]
    # The switched-off check, then 3 halvings for 8 commits (trying them in turn took 6); commit c5 holds
    # one edit, so no more runs are needed.
    assert found["runs"] == 4


def test_a_commit_that_cannot_be_loaded_stops_the_halving_and_no_commit_is_named():
    old, new, commits = _commits_with_the_breaking_edit_in_c5()

    def outcome(texts):
        return UNRESOLVED if texts[PATH] == commits[3][PATH] else _breaks(texts)

    found = find_exact_edit({PATH: (old, new)}, commits, outcome)
    assert found["commit"] is None  # the edits of the whole pull request are searched instead
    assert found["status"] == "found" and found["edits"][0]["new_lines"] == [269, 269]


def test_commits_that_do_not_end_in_the_tested_code_are_not_used():
    # The main code changed the same file after the pull request's last commit (the trial merge holds both),
    # so the commits do not lead to the code that was tested.
    old, new = _three_edits()
    commits = [{"sha": "c1", PATH: old}, {"sha": "c2", PATH: new + "# a later edit on the main code\n"}]
    found = find_exact_edit({PATH: (old, new)}, commits, _breaks)
    assert found["commit"] is None and found["edits"][0]["new_lines"] == [269, 269]


def test_the_exact_edit_uses_the_pull_requests_own_commits_inside_githubs_trial_merge(tmp_path, monkeypatch):
    """The checkout is GitHub's trial merge: its first parent is the old code, its second the pull request.

    Before, the commits were read between the old code and the merge itself, which is one commit (the
    merge), so the commit was never found on a real pull request.
    """
    import os
    import subprocess

    from receipts import cli
    from receipts.investigate import failures_from_report

    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}  # fmt: skip

    def git(*args):
        return subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True, text=True,
                              env=env).stdout.strip()  # fmt: skip

    def commit(files, message):
        for name, text in files.items():
            (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / name).write_text(text)
        git("add", "-A")
        git("commit", "-q", "-m", message)
        return git("rev-parse", "HEAD")

    old, new, commits = _commits_with_the_breaking_edit_in_c5()
    git("init", "-q", "-b", "main")
    commit({PATH: old, "aiohttp/other.py": "x = 1\n"}, "the main code")
    git("checkout", "-q", "-b", "feature")
    shas = []
    for i, c in enumerate(commits):  # a commit that leaves the file as it was changes a notes file instead
        unchanged = c[PATH] == (commits[i - 1][PATH] if i else old)
        shas.append(
            commit({"notes.txt": f"{i}\n"} if unchanged else {PATH: c[PATH]}, f"pull request commit {i}")
        )
    git("checkout", "-q", "main")
    moved_on = commit({"aiohttp/other.py": "x = 2\n"}, "the main code moves on")
    git("merge", "-q", "--no-ff", "-m", "trial merge", "feature")
    monkeypatch.chdir(tmp_path)

    failing_text = failures_from_report(Path(__file__).parent / "fixtures" / "junit_kinds" / "kinds.xml")[0][
        "text"
    ]

    def run_new(test):
        broken = "utcoffset() is not None" in (tmp_path / PATH).read_text()
        return (False, failing_text) if broken else (True, None)

    results = [{"test": "tests/test_web_response.py::test_last_modified", "verdict": "caused",
                "failure": failing_text}]  # fmt: skip
    choice = {"base": moved_on, "changed_files": [{"path": PATH, "kind": "code", "status": "M"}]}
    cli._exact_edits(results, choice, run_new, None, {}, tmp_path)
    found = results[0]["exact_edit"]
    assert found["commit"] == shas[5] and found["edits"][0]["new_lines"] == [269, 269]
    assert (tmp_path / PATH).read_text() == new  # every file put back


def test_packages_that_moved_are_named_and_put_on_the_right_side():
    from receipts.packages import describe

    record = parse_freeze("multidict==6.4.3\nYarl==1.20.0\n-e file:///x/aiohttp\n")  # the last good main run
    old_today = parse_freeze("multidict==6.5.0\nyarl==1.20.0\n")  # the main code, installed today
    new_today = parse_freeze(
        "multidict==6.5.0\nyarl==1.20.0\nnew_thing==1\n"
    )  # the pull request's code, today
    assert [c["package"] for c in moved(record, new_today)] == ["multidict", "new-thing"]
    words = describe(moved(record, old_today), moved(old_today, new_today))
    assert words == ("this pull request moves package new-thing appeared (version 1); since the last good full run"
                     " on the main code, package multidict moved from version 6.4.3 to 6.5.0")  # fmt: skip
    assert "(this pull request or the outside world)" in describe(moved(record, new_today), None)


def test_failure_memory_counts_other_pull_requests_this_week():
    error = "OSError: [Errno 98] address already in use: ('127.0.0.1', 40123)"
    memory = remember([], 7, [{"failure": error, "verdict": "flaky, known"}], "2026-11-20")
    memory = remember(
        memory, 8, [{"failure": error.replace("40123", "51515"), "verdict": "flaky, known"}], "2026-11-28"
    )
    signature = failure_signature(error)
    assert seen_elsewhere(memory, signature, 9, "2026-11-29") == 1  # pull 7 is older than a week
    assert seen_elsewhere(memory, signature, 8, "2026-11-29") == 0  # its own entry does not count
    # Only the week that is read is kept: pull 7's entry (8 days old by then) is dropped at the next save.
    memory = remember(memory, 10, [], "2026-11-28")
    assert [m["pull"] for m in memory] == [8]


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


def test_an_old_code_worktree_at_another_commit_is_replaced_not_reused(tmp_path, monkeypatch):
    import os
    import subprocess

    from receipts.cli import _old_worktree

    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}  # fmt: skip
    repo = tmp_path / "repo"
    repo.mkdir()

    def git(*args):
        return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True,
                              env=env).stdout.strip()  # fmt: skip

    git("init", "-q", "-b", "main")
    shas = []
    for text in ("one\n", "two\n"):
        (repo / "a.txt").write_text(text)
        git("add", "-A")
        git("commit", "-q", "-m", text.strip())
        shas.append(git("rev-parse", "HEAD"))
    monkeypatch.chdir(repo)
    place = tmp_path / "old"
    assert _old_worktree(shas[0], place) and (place / "a.txt").read_text() == "one\n"
    assert _old_worktree(shas[1], place) and (place / "a.txt").read_text() == "two\n"  # not the first one


def test_measured_times_come_from_the_record_and_this_runs_reports_with_files_summed(tmp_path):
    import json as _json

    from receipts.cli import _durations

    (tmp_path / "record").mkdir()
    (tmp_path / "record" / "durations.json").write_text(_json.dumps({"tests/test_a.py::t1": 1.0,
                                                                      "tests/test_a.py::t2": 2.0}))  # fmt: skip
    found = _durations(tmp_path / "record", FIXTURES / "sample_last_modified" / "junit.xml")
    assert found["tests/test_a.py"] == 3.0  # a whole file's time, for runs of the whole file
    assert "tests/test_web_response.py::test_last_modified_initial" in found  # this run's own report

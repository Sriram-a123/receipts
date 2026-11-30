"""Tests for step 7 (written tests), with a stand-in agent, stand-in box runs and stand-in model answers.

WHAT is tested, and WHY
    - The five tools: reading stays inside the project; a test can only be added
      to a COPY of an existing test file, must be one test function, and cannot
      replace an existing test; check() reports results and closes gaps; a
      rewritten test is tried again against the planted bug it caught, and every
      test that catches a planted bug gets it as its own receipt.
    - The MCP wrapping: exactly the five tools are handed to the model, and a
      refused action comes back to the model as an error result, not a crash.
    - The agent refuses to run while real calls are switched off.
    - The four gates of 7.3: Stable, Clean, Has a receipt, Not a duplicate; a
      test of a brand-new function needs a guard receipt.
    - 7.4: a proven change the pull request does not mention becomes a
      question; a quoted sentence counts only if it is really in the text.
    - 7.5: a test that fails on both versions becomes a question only after a
      second round fails the same way and a separate check confirms it, and at
      most once.
    - 7.6: the kept tests come back as a patch of the ORIGINAL test file.
    - 7.1: a claim whose quoted sentence is not in the pull request is dropped.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path

import pytest

from receipts.ai.model import Budget, ModelError, StandInModel
from receipts.ai.workspace import Runner, Workspace, numbered_gaps
from receipts.gates import Candidate, clean_problems, decide, patch_for

pytest.importorskip("claude_agent_sdk")

from receipts.ai.agent import ClaudeAgent, StandInAgent, mcp_tools
from receipts.ai.write_tests import TestWriting, list_claims


def own(message: str) -> str:
    """A failure at the test's own check, in the shape pytest reports it (see tests/fixtures/junit_kinds)."""
    return f"{message}\ntests/test_core.py:2: AssertionError"


CORE = "def parse(text):\n    if text is None:\n        return ''\n    return text.strip()\n"
EXISTING = "from pkg.core import parse\n\n\ndef test_parse_strips():\n    assert parse(' a ') == 'a'\n"
GAPS = [
    {"kind": "planted bug not caught", "path": "pkg/core.py", "line": 2, "operator": "op", "occurrence": 0,
     "before": "if text is None:", "after": "if text is not None:", "outcome": "not caught"},
]  # fmt: skip


def _project(root: Path) -> Path:
    """A tiny project in git; .venv is untracked, as on a real runner, so the agent can never read it."""
    (root / "pkg").mkdir()
    (root / "pkg" / "core.py").write_text(CORE)
    (root / "tests").mkdir()
    (root / "tests" / "test_core.py").write_text(EXISTING)
    for command in (["init", "-q"], ["add", "pkg", "tests"]):
        subprocess.run(["git", "-C", str(root), *command], check=True, capture_output=True)
    (root / ".venv").mkdir()
    (root / ".venv" / "secret.py").write_text("TOKEN = 1\n")
    return root


def _runner(outcomes: dict[str, tuple[str | None, str | None]], catches: set[str] = frozenset()) -> Runner:
    """Stand-in box runs: outcomes[name] = (text on the new code, text on the old code); None = passed."""
    return Runner(
        on_new=lambda cs: {c.name: outcomes[c.name][0] for c in cs},
        on_old=lambda cs: {c.name: outcomes[c.name][1] for c in cs},
        lines_run=lambda cs: {c.name: {("pkg/core.py", 2)} for c in cs},
        catches=lambda cs, gap: {c.name for c in cs if c.name in catches},
    )


NONE_TEST = "def test_parse_none():\n    assert parse(None) == ''\n"


def test_tools_stay_inside_the_project_and_never_touch_existing_tests(tmp_path):
    ws = Workspace(root=_project(tmp_path), gaps=numbered_gaps(GAPS, []), runner=_runner({}))
    assert "def parse" in ws.read_file("pkg/core.py")
    with pytest.raises(ValueError):
        ws.read_file("../outside.txt")
    with pytest.raises(ValueError):
        ws.read_file(".venv/secret.py")
    assert "tests/test_core.py:1" in ws.search_code("import parse")
    assert ws.search_code("TOKEN") == "no match"  # hidden folders are not searched
    assert ws.add_test("pkg/core.py", NONE_TEST, "It pins down None.").startswith("refused")
    assert "already exists" in ws.add_test(
        "tests/test_core.py", "def test_parse_strips():\n    assert 1\n", "x"
    )
    assert "exactly one test function" in ws.add_test("tests/test_core.py", "x = 1\n", "x")
    assert ws.add_test("tests/test_core.py", NONE_TEST, "It pins down None.", "g1").startswith("added")
    assert (tmp_path / "tests" / "test_core.py").read_text() == EXISTING  # the original is untouched
    copy = (tmp_path / "tests" / "test_core_receipts.py").read_text()
    assert copy.startswith(EXISTING.rstrip()) and "def test_parse_none" in copy


def test_check_reports_results_and_closes_the_gap(tmp_path):
    ws = Workspace(root=_project(tmp_path), gaps=numbered_gaps(GAPS, []),
                   runner=_runner({"test_parse_none": (None, None)}, catches={"test_parse_none"}))  # fmt: skip
    ws.add_test("tests/test_core.py", NONE_TEST, "It pins down None.", "g1")
    report = ws.check()
    assert "test_parse_none: on the new code it passes; on the old code it passes; closes g1" in report
    assert ws.list_gaps() == "every gap is closed"


def test_a_rewritten_test_is_tried_again_against_the_planted_bug_it_caught(tmp_path):
    # REAL case, the demo copy's pull request 4 (30 Nov 2026): test_last_modified_date caught a planted bug in round 1,
    # was rewritten under the same name in round 2, and the check skipped that bug as already closed. The kept test was
    # left with no catch, and the comment said "0 of 2 caught with these tests". The same steps, stand-in box runs.
    ws = Workspace(root=_project(tmp_path), gaps=numbered_gaps(GAPS, []),
                   runner=_runner({"test_parse_none": (None, None)}, catches={"test_parse_none"}))  # fmt: skip
    ws.add_test("tests/test_core.py", NONE_TEST, "It pins down None.", "g1")
    ws.check()
    assert ws.results["test_parse_none"]["caught"] == ["g1"]
    rewritten = "def test_parse_none():\n    assert parse(None) == ''\n    assert parse('') == ''\n"
    ws.add_test("tests/test_core.py", rewritten, "It pins down None.", "g1")
    assert ws.list_gaps() != "every gap is closed"  # the rewrite opens its gaps again until it is checked
    ws.check()
    assert ws.results["test_parse_none"]["caught"] == ["g1"]


def test_every_test_that_catches_a_planted_bug_gets_it_as_its_own_receipt(tmp_path):
    gaps = GAPS + [
        {"kind": "no test runs this line", "path": "pkg/core.py", "line": 4, "code": "return text.strip()"}
    ]
    second = "def test_parse_none_again():\n    assert parse(None) == ''\n"
    outcomes = {"test_parse_none": (None, None), "test_parse_none_again": (None, None)}
    ws = Workspace(root=_project(tmp_path), gaps=numbered_gaps(gaps, []),
                   runner=_runner(outcomes, catches=set(outcomes)))  # fmt: skip
    ws.add_test("tests/test_core.py", NONE_TEST, "It pins down None.", "g1")
    ws.check()
    ws.add_test("tests/test_core.py", second, "It pins down None.", "g1")
    ws.check()
    assert ws.results["test_parse_none_again"]["caught"] == ["g1"]  # tried although g1 was already closed


def test_the_five_mcp_tools_and_refusals_as_error_results(tmp_path):
    ws = Workspace(root=_project(tmp_path), gaps=numbered_gaps(GAPS, []), runner=_runner({}))
    tools = mcp_tools(ws)
    assert [t.name for t in tools] == ["read_file", "search_code", "list_gaps", "add_test", "check"]
    refused = asyncio.run(tools[0].handler({"path": "../x"}))
    assert refused.get("is_error") is True and "refused" in refused["content"][0]["text"]
    listed = asyncio.run(tools[2].handler({}))
    assert "g1: planted bug not caught" in listed["content"][0]["text"]


def test_the_agent_refuses_while_real_calls_are_off(tmp_path):
    agent = ClaudeAgent(model="claude-opus-5-5", budget=Budget(limit_usd=2.0))
    with pytest.raises(ModelError, match="switched off"):
        agent.write("x", {}, Workspace(root=tmp_path, gaps=[], runner=_runner({})))


def _candidate(name: str, code: str, pins: str = "It pins down one thing.", round_: int = 1) -> Candidate:
    return Candidate(name=name, source_file="tests/test_core.py", code=code, pins_down=pins, round=round_)


def test_the_four_gates():
    good = _candidate("test_a", "def test_a():\n    assert parse(None) == ''\n")
    flaky = _candidate("test_b", "def test_b():\n    assert parse(None) == ''\n")
    sleepy = _candidate(
        "test_c", "def test_c():\n    import time\n    time.sleep(1)\n    assert parse('x')\n"
    )
    same = _candidate("test_d", "def test_d():\n    assert parse(None) == ''\n")
    nothing = _candidate("test_e", "def test_e():\n    parse('x')\n")
    runs = {
        "test_a": {
            "new": None,
            "old": own("AssertionError: assert None == ''"),
            "stable": [True] * 5,
            "together": True,
        },
        "test_b": {
            "new": None,
            "old": own("AssertionError"),
            "stable": [True] * 4 + [False],
            "together": True,
        },
        "test_c": {"new": None, "old": own("AssertionError"), "stable": [True] * 5, "together": True},
        "test_d": {"new": None, "old": own("AssertionError: x"), "stable": [True] * 5, "together": True},
        "test_e": {"new": None, "old": None, "stable": [True] * 5, "together": True},
    }
    decided = decide(
        [good, flaky, sleepy, same, nothing], runs, changed_functions={"parse"}, new_functions=set()
    )
    assert decided["test_a"]["kept"] and decided["test_a"]["receipt"] == "change"
    assert decided["test_b"]["dropped"] == "it passed only 4 runs out of 5"
    assert "it waits (time.sleep)" in decided["test_c"]["dropped"]
    assert decided["test_d"]["dropped"] == "another kept test has the same receipts"
    assert "checks nothing" in decided["test_e"]["dropped"]


def test_a_test_never_run_five_times_is_dropped_for_its_real_reason_and_never_kept():
    # REAL outcomes from the replay of aiohttp's pull request 13001 (30 Nov 2026): the agent's
    # test_receipts_trivial_probe passed on the new code and on the old code and caught no planted bug, so it could
    # have no receipt and step 7 never ran it 5 times alone; the comment then said "it passed only 0 runs out of
    # 5", a flakiness that never happened. (Receipts keeps no dropped test's code: this stand-in has its outcomes.)
    probe = _candidate(
        "test_receipts_trivial_probe", "def test_receipts_trivial_probe():\n    assert parse('x')\n"
    )
    runs = {"test_receipts_trivial_probe": {"new": None, "old": None, "caught": []}}
    decided = decide([probe], runs, changed_functions={"parse"}, new_functions=set())
    assert decided["test_receipts_trivial_probe"]["dropped"] == (
        "it has no receipt: it neither fails on the old code nor catches a new bug"
    )
    # A test that would have a receipt is still never kept without its 5 runs alone.
    proven = _candidate("test_a", "def test_a():\n    assert parse(None) == ''\n")
    runs = {"test_a": {"new": None, "old": own("AssertionError: assert None == ''"), "caught": []}}
    decided = decide([proven], runs, changed_functions={"parse"}, new_functions=set())
    assert not decided["test_a"]["kept"] and decided["test_a"]["dropped"] == "it was not run 5 times alone"


def test_a_test_of_a_brand_new_function_needs_a_guard_receipt():
    new = _candidate("test_n", "def test_n():\n    assert parse_all([]) == []\n")
    runs = {"test_n": {"new": None, "old": own("AssertionError"), "stable": [True] * 5, "together": True}}
    decided = decide([new], runs, changed_functions={"parse_all"}, new_functions={"parse_all"})
    assert not decided["test_n"]["kept"]
    runs["test_n"]["caught"] = ["g1"]
    assert (
        decide([new], runs, changed_functions={"parse_all"}, new_functions={"parse_all"})["test_n"]["receipt"]
        == "guard"
    )


def test_clean_gate_catches_private_parts_and_fakes_of_the_changed_code():
    private = _candidate("test_p", "def test_p(resp):\n    assert resp._headers\n")
    fake = _candidate(
        "test_f", "def test_f(monkeypatch):\n    monkeypatch.setattr(core, 'parse', len)\n    assert 1\n"
    )
    assert any("private" in p for p in clean_problems(private, {"parse"}))
    assert any("fake" in p for p in clean_problems(fake, {"parse"}))


def test_patch_adds_kept_tests_to_the_original_file():
    patch = patch_for([_candidate("test_a", "def test_a():\n    assert parse(None) == ''\n")],
                      lambda path: EXISTING)  # fmt: skip
    assert patch.startswith("--- a/tests/test_core.py\n+++ b/tests/test_core.py\n")
    assert "+def test_a():" in patch


def test_claims_must_quote_the_pull_request():
    model = StandInModel([{"claims": [
        {"claim": "parse(None) returns ''", "sentence": "parse now accepts None"},
        {"claim": "parse is faster", "sentence": "it is twice as fast"},
    ]}])  # fmt: skip
    claims = list_claims(model, {"title": "Accept None", "body": "parse now accepts None."}, "", "")
    assert [c["claim"] for c in claims] == ["parse(None) returns ''"]
    # A claim can come from the title alone (REAL: aiohttp's 5313, title "Warn on naive datetime passed to
    # last_modified", text "Fixes #5304"): the call is told so, and the title's words pass the check.
    assert "the title's words count" in model.questions[0]["instructions"]
    title_only = StandInModel([{"claims": [{"claim": "A naive datetime now warns",
                                            "sentence": "Warn on naive datetime passed to last_modified"}]}])  # fmt: skip
    pull = {"title": "Warn on naive datetime passed to last_modified", "body": "Fixes #5304"}
    assert [c["claim"] for c in list_claims(title_only, pull, "", "")] == ["A naive datetime now warns"]


def _writing(tmp_path, agent, runner, small_answers) -> tuple[TestWriting, dict]:
    evidence = {
        "pull": {
            "title": "Accept None in parse",
            "body": "parse now accepts None and returns ''.",
            "number": 3,
        },
        "issue": "",
        "choice": {
            "changed_files": [
                {
                    "path": "pkg/core.py",
                    "kind": "code",
                    "functions": ["parse"],
                    "added_lines": [2, 3],
                    "new_functions": [],
                }
            ]
        },
        "measure": {"gaps": GAPS, "planted": [{"outcome": "caught"}, {"outcome": "not caught"}]},
    }
    writing = TestWriting(new_dir=_project(tmp_path), record_dir=None, small_model=StandInModel(small_answers),
                          agent=agent, runner=runner, stable=lambda c: [True] * 5,
                          together=lambda cs: {c.name: True for c in cs})  # fmt: skip
    return writing, {"evidence": evidence}


def test_a_full_round_keeps_a_proven_test_and_asks_about_an_unmentioned_change(tmp_path):
    other = "def test_parse_spaces():\n    assert parse('  ') == ' '\n"
    agent = StandInAgent([[
        ("add_test", {"file": "tests/test_core.py", "code": NONE_TEST, "pins_down": "None gives ''.", "target": "c1"}),
        ("add_test", {"file": "tests/test_core.py", "code": other, "pins_down": "Blank text is kept.", "target": "g1"}),
        ("check", {}),
    ]])  # fmt: skip
    runner = _runner({"test_parse_none": (None, own("AssertionError: assert None == ''")),
                      "test_parse_spaces": (own("AssertionError: assert '' == ' '"), None)})  # fmt: skip
    small = [
        {"claims": [{"claim": "parse(None) returns ''", "sentence": "parse now accepts None and returns ''."}]},
        {"rows": [{"row": 1, "said": True, "sentence": "parse now accepts None and returns ''."},
                  {"row": 2, "said": False, "sentence": ""}]},
    ]  # fmt: skip
    writing, state = _writing(tmp_path, agent, runner, small)
    writing.write_round(state)
    result = writing.check_round(state)["writing"]
    assert [k["test"] for k in result["kept"]] == ["test_parse_none"]
    assert result["kept"][0]["receipt"] == "change"
    assert {row["test"]: row["said"] for row in result["table"]} == {"test_parse_none": True,
                                                                     "test_parse_spaces": False}  # fmt: skip
    assert result["questions"] == [
        "Before this change: passes. Now: AssertionError: assert '' == ' ' (shown by test_parse_spaces). Intended?"
    ]
    assert "+def test_parse_none():" in result["patch"]
    assert "existing_tests" in agent.prompts[0] and "<material>" in agent.prompts[0]


def test_two_tests_that_prove_the_same_difference_give_one_row_and_at_most_one_question(tmp_path):
    # REAL (aiohttp's pull request 5313 replayed, 30 Nov 2026): two written tests failed on the old code with the
    # same words and passed on the new; one was kept, the other dropped as its duplicate. Both got a row, and the
    # developer was asked "Intended?" twice, though the pull request's title said exactly that.
    did_not_warn = "Failed: DID NOT WARN. No warnings of type (<class 'DeprecationWarning'>,) were emitted."
    second = NONE_TEST.replace("test_parse_none", "test_parse_none_again")
    agent = StandInAgent([[
        ("add_test", {"file": "tests/test_core.py", "code": NONE_TEST, "pins_down": "None gives ''.", "target": "c1"}),
        ("add_test", {"file": "tests/test_core.py", "code": second, "pins_down": "None gives '' too.", "target": "c1"}),
        ("check", {}),
    ]])  # fmt: skip
    runner = _runner(
        {"test_parse_none": (None, own(did_not_warn)), "test_parse_none_again": (None, own(did_not_warn))}
    )
    small = [
        {
            "claims": [
                {"claim": "parse(None) returns ''", "sentence": "parse now accepts None and returns ''."}
            ]
        },
        {"rows": [{"row": 1, "said": False, "sentence": ""}]},
    ]
    writing, state = _writing(tmp_path, agent, runner, small)
    writing.write_round(state)
    result = writing.check_round(state)["writing"]
    assert [k["test"] for k in result["kept"]] == ["test_parse_none"]
    assert [d["reason"] for d in result["dropped"]] == ["another kept test has the same receipts"]
    assert [row["test"] for row in result["table"]] == ["test_parse_none"]  # one row: the kept test's
    question = (
        "Before this change: Failed: DID NOT WARN. No warnings of type (<class 'DeprecationWarning'>,) were emitted."
        " Now: passes (shown by test_parse_none). Intended?"
    )
    assert result["questions"] == [question]  # one question, and no doubled full stop
    # The small call is told that the title's words count, and is given the title.
    asked = writing.small_model.questions[-1]
    assert "in its title, in its text, or in the issue it answers" in asked["instructions"]
    assert asked["material"]["pull_request.title"] == "Accept None in parse"


def test_a_test_failing_on_both_versions_becomes_one_question_only_after_the_screens(tmp_path):
    wrong = "def test_parse_none():\n    assert parse(None) == 'nothing'\n"
    add = (
        "add_test",
        {"file": "tests/test_core.py", "code": wrong, "pins_down": "None gives ''.", "target": "c1"},
    )
    agent = StandInAgent([[add, ("check", {})], [add, ("check", {})]])
    runner = _runner(
        {
            "test_parse_none": (
                own("AssertionError: assert '' == 'nothing'"),
                own("AssertionError: assert None"),
            )
        }
    )
    small = [
        {
            "claims": [
                {"claim": "parse(None) returns ''", "sentence": "parse now accepts None and returns ''."}
            ]
        },
        {"supported": True, "reason": "the test checks exactly that"},
    ]
    writing, state = _writing(tmp_path, agent, runner, small)
    writing.write_round(state)
    first = writing.check_round(state)["writing"]
    assert first["questions"] == []  # one failure is not enough: the writer gets another try first
    state["writing"] = first
    writing.write_round(state)
    second = writing.check_round(state)["writing"]
    assert second["questions"] == [
        (
            "The pull request says: parse(None) returns '' A test of this fails both before and after this change."
            " Is it done?"
        )
    ]
    assert second["kept"] == []


def test_the_projects_ai_line_goes_above_the_suggested_tests():
    patch = patch_for([_candidate("test_a", "def test_a():\n    assert parse(None) == ''\n")],
                      lambda path: EXISTING, disclosure="Written with the help of an AI model.")  # fmt: skip
    added = [line for line in patch.splitlines() if line.startswith("+") and not line.startswith("+++")]
    assert added[added.index("+# Written with the help of an AI model.") + 2] == "+def test_a():"


@pytest.mark.parametrize(
    ("code", "problem"),
    [
        # Names brought in by the test's own imports are resolved before the rules are read.
        ("def test_w():\n    from time import monotonic\n    assert monotonic() > 0\n", "it reads the clock (time.monotonic)"),
        ("def test_w():\n    import time\n    assert time.time_ns() > 0\n", "it reads the clock (time.time_ns)"),
        ("def test_w():\n    from datetime import date\n    assert date.today()\n", "it reads the clock (datetime.date.today)"),
        ("def test_w():\n    from random import choice\n    assert choice([1])\n", "it depends on chance (random.choice)"),
        ("def test_w():\n    import uuid\n    assert uuid.uuid1()\n", "it depends on chance (uuid.uuid1)"),
        ("async def test_w():\n    import trio\n    await trio.sleep(1)\n    assert 1\n", "it waits (trio.sleep)"),
        ("def test_w():\n    from unittest.mock import patch as fake\n    with fake('pkg.core.parse'):\n        assert 1\n",
         "it replaces the very code the change touched with a fake"),
    ],
)  # fmt: skip
def test_the_clean_gate_reads_names_through_the_tests_own_imports(code, problem):
    assert problem in clean_problems(_candidate("test_w", code), {"parse"})


def test_the_clean_gate_allows_what_only_looks_alike():
    fine = ("async def test_w():\n    import asyncio\n    import uuid\n    await asyncio.sleep(0)\n"
            "    assert uuid.uuid5(uuid.NAMESPACE_DNS, 'x')\n")  # fmt: skip
    assert clean_problems(_candidate("test_w", fine), {"parse"}) == []


def test_a_project_whose_tests_live_in_another_folder_can_get_tests(tmp_path):
    # The folder comes from the test map (receipts.changes.folders_of_tests), never assumed to be "tests".
    root = _project(tmp_path)
    (root / "tests").rename(root / "test")
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True, capture_output=True)
    ws = Workspace(
        root=root, gaps=numbered_gaps(GAPS, []), runner=_runner({}), test_folders=frozenset({"test"})
    )
    assert ws.add_test("test/test_core.py", NONE_TEST, "It pins down None.", "g1").startswith("added")


def test_one_written_test_per_open_gap_and_whole_files_can_be_read(tmp_path):
    root = _project(tmp_path)
    (root / "pkg" / "core.py").write_text(CORE + "".join(f"X{n} = {n}\n" for n in range(600)))
    ws = Workspace(root=root, gaps=numbered_gaps(GAPS, []), runner=_runner({}))
    assert ws.read_file("pkg/core.py").rstrip().endswith("X599 = 599")  # no cut at 400 lines of Receipts' own
    assert ws.add_test("tests/test_core.py", NONE_TEST, "It pins down None.", "g1").startswith("added")
    second = "def test_parse_more():\n    assert parse(' b ') == 'b'\n"
    assert "one test per open gap" in ws.add_test("tests/test_core.py", second, "It pins down spaces.", "g1")


def test_the_example_tests_are_one_per_changed_function_found_under_a_renamed_files_old_name():
    from receipts.ai.write_tests import nearest_tests

    test_map = {"tests": ["tests/test_core.py::test_parse_strips", "tests/test_core.py::test_parse",
                          "tests/test_other.py::test_uses_parse_a_lot"],
                "functions": {"pkg/old_core.py::parse": [0, 1, 2]}}  # fmt: skip
    sources = {"tests/test_core.py": "def test_parse_strips():\n    assert 1\n\n\ndef test_parse():\n    assert 2\n",
               "tests/test_other.py": "def test_uses_parse_a_lot():\n    assert 3\n"}  # fmt: skip
    changed = [{"path": "pkg/core.py", "old_path": "pkg/old_core.py", "kind": "code", "functions": ["parse"]}]
    found = nearest_tests(test_map, changed, sources.get)
    assert [t["test"] for t in found] == [
        "tests/test_core.py::test_parse"
    ]  # the nearest: its name, then shortest


def _recording_box(tmp_path: Path, copy: str = "") -> list[str]:
    """A stand-in for the box: writes down what it was asked (and, if named, the copy file it saw), writes no report."""
    script = tmp_path / "box.py"
    script.write_text(
        "import sys, pathlib\n"
        f"pathlib.Path({str(tmp_path / 'asked.txt')!r}).write_text(' '.join(sys.argv[1:]))\n"
        + (f"pathlib.Path({str(tmp_path / 'seen.txt')!r}).write_text(pathlib.Path({copy!r}).read_text())\n" if copy else "")
    )  # fmt: skip
    return [sys.executable, str(script)]


def test_the_together_run_gets_the_chosen_runs_measured_time(tmp_path):
    from receipts.ai.write_tests import BoxCandidateRunner

    (tmp_path / "new").mkdir()
    runner = BoxCandidateRunner(box_cli=_recording_box(tmp_path), new_dir=tmp_path / "new", old_dir=tmp_path,
                                chosen_targets=["tests/test_core.py"], together_seconds=500)  # fmt: skip
    runner.together([_candidate("test_a", NONE_TEST)])
    assert "--time-limit 560 " in (tmp_path / "asked.txt").read_text()  # not a fixed 60 s for a whole run


def _box_where_one_test_hangs(tmp_path: Path) -> list[str]:
    """A stand-in for the box: a run that holds test_hangs writes no report and ends as the box's time limit ends
    a run (exit 124); any other run writes a JUnit report in which its tests pass. It notes each run it was asked."""
    script = tmp_path / "box.py"
    script.write_text(
        "import sys, pathlib\n"
        f"log = pathlib.Path({str(tmp_path / 'asked.txt')!r})\n"
        "tests = [a for a in sys.argv[1:] if '::' in a]\n"
        "log.write_text((log.read_text() if log.exists() else '') + ' '.join(t.split('::')[-1] for t in tests) + '\\n')\n"
        "if any(t.endswith('test_hangs') for t in tests):\n"
        "    sys.exit(124)\n"
        "report = next(a.split('=', 1)[1] for a in sys.argv[1:] if a.startswith('--junitxml='))\n"
        "cases = ''.join(f'<testcase classname=\"tests.test_core_receipts\" name=\"{t.split(\"::\")[-1]}\"/>' for t in tests)\n"
        "pathlib.Path(report).write_text(f'<testsuites><testsuite>{cases}</testsuite></testsuites>')\n"
    )  # fmt: skip
    return [sys.executable, str(script)]


def test_one_test_that_hangs_does_not_take_the_others_results_with_it(tmp_path):
    # aiohttp's pull request 13001 (30 Nov 2026): two written tests ran in one box run, the run left no report, and
    # both were dropped as "the box gave no result". Now each is run again alone, so only the one that hangs is.
    from receipts.ai.write_tests import BoxCandidateRunner

    (tmp_path / "new").mkdir()
    runner = BoxCandidateRunner(box_cli=_box_where_one_test_hangs(tmp_path), new_dir=tmp_path / "new",
                                old_dir=tmp_path, chosen_targets=[])  # fmt: skip
    fine = _candidate("test_fine", "def test_fine():\n    assert parse(None) == ''\n")
    hangs = _candidate("test_hangs", "def test_hangs():\n    assert parse(None) == ''\n")
    results = runner.on_new([fine, hangs])
    assert results["test_fine"] is None  # it passed, in a run of its own
    assert results["test_hangs"] == "the box produced no report: it did not finish within 60 s"
    assert (tmp_path / "asked.txt").read_text().splitlines() == [
        "test_fine test_hangs",
        "test_fine",
        "test_hangs",
    ]


def test_on_the_old_code_the_written_tests_sit_in_the_old_version_of_their_file(tmp_path):
    from receipts.ai.write_tests import BoxCandidateRunner

    for side, text in (
        ("new", "from pkg.core import parse, fresh\n"),
        ("old", "from pkg.core import parse\n"),
    ):
        (tmp_path / side / "tests").mkdir(parents=True)
        (tmp_path / side / "tests" / "test_core.py").write_text(text)
    candidate = Candidate(name="test_a", source_file="tests/test_core.py", code=NONE_TEST, pins_down="x")
    copy = str(tmp_path / "old" / candidate.copy_file)
    runner = BoxCandidateRunner(box_cli=_recording_box(tmp_path, copy), new_dir=tmp_path / "new",
                                old_dir=tmp_path / "old", chosen_targets=[])  # fmt: skip
    runner.on_old([candidate])
    seen = (tmp_path / "seen.txt").read_text()
    assert (
        seen.startswith("from pkg.core import parse\n")
        and "fresh" not in seen
        and "def test_parse_none" in seen
    )
    assert not Path(copy).exists()  # removed afterwards


def test_the_agent_counts_what_claude_code_reported_for_a_failed_session(tmp_path, monkeypatch):
    """A writing session whose sign-in is refused costs nothing, and the step's budget says so.

    The session holds all the step may spend; with the cost thrown away, the whole of it was booked. The SDK's error
    carries the result Claude Code reported (a recorded real one here), with its real cost.
    """
    sdk = pytest.importorskip("claude_agent_sdk")
    recorded = json.loads((Path(__file__).parent / "fixtures" / "sdk_result_error_401.json").read_text())

    async def query(prompt, options):
        raise sdk.ResultError(recorded["message"], data=recorded["data"], exit_code=recorded["exit_code"])
        yield  # an async generator, as the SDK's own query is

    monkeypatch.setattr(sdk, "query", query)
    budget = Budget(limit_usd=2.0)
    agent = ClaudeAgent(model="claude-opus-5-5", budget=budget, allow_real_calls=True)
    with pytest.raises(ModelError, match="401 OAuth access token is invalid"):
        agent.write("x", {}, Workspace(root=tmp_path, gaps=[], runner=_runner({})))
    assert budget.spent_usd == 0 and budget.held_usd == 0

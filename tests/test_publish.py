"""Tests for step 9: reading a run's files, and the one comment laid out as page 02 shows it.

WHAT is tested, and WHY
    - Built from REAL data: the choice a local edit inside aiohttp's last_modified
      setter produced (tests/fixtures/publish/choice_setter.json), the REAL report
      of aiohttp's 12 last_modified tests, and the REAL report of the deliberately
      broken setter (3 failures).
    - The four-line form when nothing needs attention; the full form otherwise,
      with its numbered parts in page 02's order, and the Failures part first
      when the change caused a failure.
    - Each part: the counts and reasons of Existing tests and the record of
      misses; failures grouped by verdict and error, with the evidence, the
      exact edit, the explanation, the memory, and what each verdict asks of the
      developer; the grade, the before-and-after table, guards, questions and
      the patch; the release note in a code box with its checks.
    - Safety: text from the run's files and from the AI cannot link, show a
      picture, mention anyone or reference an issue; AI text sits in code boxes.
    - Warnings: changes to the checks' own files or shared test setup; an author
      who cannot write to the repository.
    - Broken files mean no comment; the mark is red only for caused or
      undetermined failures.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from receipts.comment import MARKER, Context, code, fenced, needs_attention, prose, render
from receipts.misses import was_chosen
from receipts.publish import RunFilesError, RunResults, TestCounts, load_run, mark_for
from receipts.verdicts import failure_signature

FIXTURES = Path(__file__).parent / "fixtures"
URL = "https://github.com/Sriram-a123/aiohttp-receipts-demo/actions/runs/1"
PASSING = FIXTURES / "sample_last_modified" / "junit.xml"
BROKEN = FIXTURES / "broken_setter" / "junit.xml"


def _run_dir(tmp_path: Path, report: Path, investigation: list | None = None, timings: str = "") -> Path:
    shutil.copyfile(FIXTURES / "publish" / "choice_setter.json", tmp_path / "choice.json")
    shutil.copyfile(report, tmp_path / "chosen.xml")
    if investigation is not None:
        (tmp_path / "investigation.json").write_text(json.dumps({"failures": investigation}))
    if timings:
        (tmp_path / "timings.txt").write_text(timings)
    return tmp_path


def _context(**extra) -> Context:
    return Context(run_url=URL, head_sha="3f9c2ab0000000000000000000000000000000000", **extra)


def _with_think(tmp_path: Path, think: dict) -> Path:
    folder = tmp_path / "think"
    folder.mkdir()
    (folder / "think.json").write_text(json.dumps(think))
    return folder


def _caused(test="tests/test_web_response.py::test_last_modified_timestamp", **extra) -> dict:
    return {"test": test, "verdict": "caused", "turns_mark_red": True,
            "failure": "TypeError: Unsupported type for last_modified: int",
            "evidence": {"new_reruns_passed": [False] * 3, "old_runs_passed": [True] * 2, "ran_changed_line": True},
            **extra}  # fmt: skip


def test_four_line_form_when_nothing_needs_attention(tmp_path):
    run_dir = _run_dir(tmp_path, PASSING, [], "chosen_seconds=41\n")
    (run_dir / "measure.json").write_text(json.dumps({"grade": "all the tests together catch 2 of 2 planted bugs",
                                                       "gaps": [], "planted": []}))  # fmt: skip
    body = render(load_run(run_dir), _context())
    assert body.startswith(MARKER)
    assert "### Receipts for the new code `3f9c2ab`: nothing needs your attention" in body
    assert "- **Tests:** all the tests together catch 2 of 2 planted bugs. No new tests proposed." in body
    assert "- **Existing tests:** ran 12 of" in body and "all passed" in body
    assert "- **Failures:** none" in body
    assert "- **Release note:** not checked (the AI steps did not run)." in body
    assert "/receipts wrong <part>" in body


def test_full_form_with_a_caused_failure_leads_with_failures(tmp_path):
    run = load_run(_run_dir(tmp_path, BROKEN, [_caused()]))
    body = render(run, _context())
    assert "### Receipts for the new code `3f9c2ab` (old code `c172ee9`)" in body  # the record's commit
    assert "**In short:** 12 of" in body and "9 passed, 3 failed, 1 caused by this change." in body
    titles = [line for line in body.splitlines() if line.startswith("#### ")]
    assert titles == ["#### 1. Failures", "#### 2. Tests for this change", "#### 3. Existing tests"]
    assert "- `tests/test_web_response.py::test_last_modified_timestamp`: **Caused by this change**" in body
    assert "passed 0 of 3 reruns on the new code; 2 of 2 on the old code; runs the changed code" in body
    assert "  - Fix it." in body


def test_existing_tests_part_counts_each_reason(tmp_path):
    run_dir = _run_dir(tmp_path, PASSING, [], "chosen_seconds=41\nfull_seconds=200\n")
    shutil.copyfile(PASSING, run_dir / "full.xml")
    (run_dir / "measure.json").write_text(json.dumps({"grade": "g", "gaps": [{"kind": "no test runs this line",
                                                                              "path": "aiohttp/x.py", "line": 3}]}))  # fmt: skip
    ledger = [{"commit": "a", "pull_request": 1, "trial_misses": [], "after_merge_misses": []},
              {"commit": "b", "pull_request": 2, "trial_misses": ["t"], "after_merge_misses": []},
              {"commit": "c", "pull_request": None, "trial_misses": [], "after_merge_misses": [],
               "note": "no merged pull request with a Receipts run was found for this commit"}]  # fmt: skip
    body = render(load_run(run_dir), _context(ledger=ledger))
    assert "Ran 12 of 12 (100.0%) in 41 seconds. A full run takes about 3 minutes 20 seconds." in body
    assert "ran the changed `aiohttp/web_response.py::StreamResponse.last_modified#setter`" in body
    assert "- Record so far: in the last 2 merged pull request(s), the full run failed 1 test(s)" in body
    assert (
        "The team's record over the last 2 merged pull request(s): 1 miss(es)" in body
    )  # a direct push is no merge


def test_text_from_the_run_or_the_ai_cannot_link_render_or_notify():
    cleaned = prose(
        "see https://evil.example/x ![img](http://x/y.png) [click](javascript:x) @maint #123 GH-7 <b>"
    )
    assert "http" not in cleaned and "(link removed)" in cleaned
    assert "\\[click\\]" in cleaned and "\\!" not in cleaned  # brackets escaped: no link or picture syntax
    assert "@\u200bmaint" in cleaned and "#\u200b123" in cleaned and "GH\u200b-7" in cleaned
    assert "\\<b\\>" in cleaned
    assert code("a`b`c") == "`a'b'c`"
    assert fenced("x ``` y").startswith("````\n")
    assert len(prose("x" * 1000, 50)) <= 60


def test_broken_files_mean_no_comment(tmp_path):
    (tmp_path / "choice.json").write_text("[1, 2, 3]")
    (tmp_path / "chosen.xml").write_text("<testsuite/>")
    with pytest.raises(RunFilesError):
        load_run(tmp_path)


def test_which_failures_were_chosen():
    choice = {"targets": {"tests/test_a.py": [], "tests/sub": [], "tests/test_b.py::test_x": []}}
    assert was_chosen("tests/test_a.py::test_anything", choice)
    assert was_chosen("tests/sub/test_c.py::test_y", choice)
    assert was_chosen("tests/test_b.py::test_x", choice)
    assert not was_chosen("tests/test_b.py::test_other", choice)
    assert was_chosen("tests/anything.py::t", {"everything": True, "targets": {}})


def test_many_failures_with_one_error_are_one_entry(tmp_path):
    """Pull request 2 on the copy broke 155 tests with one error; the comment must show one entry."""
    text = "TypeError: Unsupported type for last_modified: <class 'float'>"
    investigation = [_caused(f"tests/test_web_sendfile_functional.py::test_{n}", failure=text,
                             evidence=({"new_reruns_passed": [False] * 3, "old_runs_passed": [True] * 2,
                                        "ran_changed_line": True} if n < 3 else {"grouped_with": ["x"]}))
                     for n in range(155)]  # fmt: skip
    body = render(load_run(_run_dir(tmp_path, BROKEN, investigation)), _context())
    assert body.count("**Caused by this change**") == 1
    assert "155 tests with one error, for example" in body
    assert "error: `TypeError: Unsupported type for last_modified: <class 'float'>`" in body  # in a code span


def test_trial_period_misses_are_named(tmp_path):
    run_dir = _run_dir(tmp_path, PASSING, [])
    choice = json.loads((run_dir / "choice.json").read_text())
    choice["targets"] = {"tests/test_web_response.py::test_last_modified_initial": ["runs x::y"]}
    (run_dir / "choice.json").write_text(json.dumps(choice))
    shutil.copyfile(BROKEN, run_dir / "full.xml")
    misses = [{"test": "tests/test_web_response.py::test_last_modified_timestamp", "miss": True},
              {"test": "tests/test_web_response.py::test_last_modified_reset", "miss": False}]  # fmt: skip
    (run_dir / "misses.json").write_text(json.dumps({"checked": True, "misses": misses}))
    body = render(load_run(run_dir), _context())
    assert "**Trial period: 1 miss(es).**" in body
    assert "`tests/test_web_response.py::test_last_modified_timestamp`" in body


def test_release_note_part(tmp_path):
    run_dir = _run_dir(tmp_path, PASSING, [])
    think = {"status": "ran", "real_calls": True, "cost_usd": 0.04,
             "interface": {"added": [], "removed": [], "reshaped": []},
             "note": {"status": "drafted", "type": "deprecation", "type_reason": "it adds a warning",
                      "file": "5304.deprecation.rst", "sources": ["pull_request.text", "table.row1"],
                      "text": "Deprecated naive datetimes in ``StreamResponse.last_modified`` @someone ```x```.",
                      "cut": [{"text": "Made it faster.", "reason": "not stated"}]}}  # fmt: skip
    body = render(load_run(run_dir, _with_think(tmp_path, think)), _context())
    assert "#### 4. Release note" in body and "Draft for `5304.deprecation.rst`:" in body
    assert (
        "\n````rst\nDeprecated naive datetimes" in body
    )  # the fence is longer than the text's own backticks
    assert 'Why "deprecation": it adds a warning. Interface comparison: 0 public names added' in body
    assert "Checked: accepted by the project's own tool" in body
    # Says exactly what the name check covers: the project's own names (receipts.notes.projects_name_problem).
    assert "every name of the project's code in it exists" in body
    assert "1 drafted sentence(s) were cut" in body
    assert "AI cost for this run: $0.04." in body
    assert "A release note is drafted (type: deprecation). The public interface is unchanged." in body


def test_note_not_written_says_why(tmp_path):
    run_dir = _run_dir(tmp_path, BROKEN, [_caused()])
    think = {"status": "ran", "real_calls": False,
             "note": {"status": "not run", "reason": "the release note: real model calls are switched off"}}  # fmt: skip
    body = render(load_run(run_dir, _with_think(tmp_path, think)), _context())
    assert "Not written: the release note: real model calls are switched off." in body
    assert "AI cost" not in body


def test_what_the_kept_tests_closed_is_no_longer_listed_as_a_gap(tmp_path):
    # The demo copy's pull request 7 after its fix (30 Nov 2026), in the same shape: step 6 found the new lines run
    # by no test and one planted bug not caught; Receipts then kept a test that runs those lines and catches that
    # bug. The comment listed all six lines as "No test runs these changed lines", right under that test.
    run_dir = _run_dir(tmp_path, PASSING, [])
    bug = {"path": "aiohttp/web_response.py", "line": 288, "before": "seconds = (value - datetime.date(1970, 1, 1))",
           "after": "seconds = (value - datetime.date(1970, 1, 2))"}  # fmt: skip
    (run_dir / "measure.json").write_text(json.dumps({"grade": "all the tests together catch 0 of 1 planted bugs",
        "gaps": [*({"kind": "no test runs this line", "path": "aiohttp/web_response.py", "line": n} for n in (286, 287, 288, 291)),
                 {"kind": "planted bug not caught", "outcome": "not caught", **bug}]}))  # fmt: skip
    writing = {"status": "ran", "written": 3, "planted": {"before": 0, "after": 1, "total": 1}, "dropped": [],
               "kept": [{"test": "test_last_modified_date", "pins_down": "A plain date sets midnight UTC.",
                         "receipt": "change", "catches": [bug]}],
               "lines_now_run": [{"path": "aiohttp/web_response.py", "line": n} for n in (286, 287, 288)],
               "patch": "--- a/tests/test_x.py\n+++ b/tests/test_x.py\n+def test_last_modified_date():\n"}  # fmt: skip
    think = {"status": "ran", "real_calls": True, "cost_usd": 0.16, "writing": writing,
             "note": {"status": "not needed", "reason": "x"}}  # fmt: skip
    body = render(load_run(run_dir, _with_think(tmp_path, think)), _context())
    assert (
        "- Even with these tests, no test runs these changed lines of `aiohttp/web_response.py`: 291." in body
    )
    assert "- Not caught:" not in body and "286" not in body.split("</details>")[-1]
    # With no kept test, step 6's gaps stand as they are.
    think["writing"] = {"status": "ran", "written": 1, "kept": [],
                        "dropped": [{"test": "t", "reason": "it did not load"}]}  # fmt: skip
    (tmp_path / "second").mkdir()
    body = render(load_run(run_dir, _with_think(tmp_path / "second", think)), _context())
    assert "- No test runs these changed lines of `aiohttp/web_response.py`: 286, 287, 288, 291." in body
    assert body.count("- Not caught:") == 1


def test_tests_part_with_grade_table_guards_questions_and_patch(tmp_path):
    run_dir = _run_dir(tmp_path, PASSING, [])
    (run_dir / "measure.json").write_text(json.dumps({"grade": "all the tests together catch 2 of 7 planted bugs",
        "gaps": [{"kind": "planted bug not caught", "outcome": "not caught", "path": "aiohttp/web_response.py",
                  "line": n, "before": "if x is None:", "after": "if x is not None:"} for n in range(5)]}))  # fmt: skip
    think = {"status": "ran", "real_calls": True, "cost_usd": 1.2, "note": {"status": "not needed", "reason": "x"},
             "writing": {"status": "ran", "written": 5, "planted": {"before": 2, "after": 7, "total": 7},
                         "kept": [{"test": "test_naive_warns", "pins_down": "A naive date warns.", "receipt": "change"},
                                  {"test": "test_aware_quiet", "pins_down": "An aware date is quiet.", "receipt": "guard",
                                   "catches": [{"path": "aiohttp/web_response.py", "line": 612,
                                                "before": "is None", "after": "is not None"}]}],
                         "dropped": [{"test": "t1", "reason": "it did not load"}, {"test": "t2", "reason": "it did not load"}],
                         "table": [{"test": "test_naive_warns", "before": "silent", "after": "DeprecationWarning | x",
                                    "said": True, "sentence": "Fixes the naive case"}],
                         "questions": ["Before this change: passes. Now: fails. Intended?"],
                         "patch": "--- a/tests/test_x.py\n+++ b/tests/test_x.py\n+def test_naive_warns():\n"}}  # fmt: skip
    body = render(load_run(run_dir, _with_think(tmp_path, think)), _context())
    assert "This pull request adds no tests, so Receipts wrote some." in body
    assert '| silent | DeprecationWarning \\| x | Yes: "Fixes the naive case" | `test_naive_warns` |' in body
    assert (
        "| `test_aware_quiet` | `aiohttp/web_response.py` line 612: `is None` turned into `is not None` |"
        in body
    )
    assert "Written 5, kept 2. Dropped: 2 it did not load." in body
    assert "- **Question:** Before this change: passes. Now: fails. Intended?" in body
    assert "```diff\n--- a/tests/test_x.py" in body
    assert body.count("- Not caught:") == 3 and "… and 2 more planted bugs no test caught." in body


def test_step_5_extras_in_the_comment(tmp_path):
    error = "AssertionError: assert None == 'Mon'"
    investigation = [_caused("tests/test_web_response.py::test_last_modified_datetime", failure=error,
                             exact_edit={"status": "found", "runs": 4, "commit": "abcdef1234",
                                         "edits": [{"path": "aiohttp/web_response.py", "new_lines": [269, 269]}]}),
                     {"test": "tests/test_x.py::test_y", "verdict": "already failing", "failure": "boom",
                      "evidence": {}, "packages_moved": "package multidict moved from version 6.4.3 to 6.5.0"}]  # fmt: skip
    think = {"status": "ran", "explanations": [{"test": investigation[0]["test"], "status": "supported",
             "cause": "The check for a missing time zone is inverted.", "suspect": "aiohttp/web_response.py:269"}]}  # fmt: skip
    run = load_run(_run_dir(tmp_path, BROKEN, investigation), _with_think(tmp_path, think))
    body = render(run, _context(seen={failure_signature(error): 3}))
    assert "the exact edit in commit `abcdef1`: `aiohttp/web_response.py` line 269 (found in 4 runs)" in body
    assert "why (supported by a probe): The check for a missing time zone is inverted." in body
    assert "and on 3 other pull request(s) this week" in body
    assert "package multidict moved from version 6.4.3 to 6.5.0" in body
    assert "  - Nothing to do in this pull request." in body


def test_warnings_and_footer(tmp_path):
    run_dir = _run_dir(tmp_path, PASSING, [])
    choice = json.loads((run_dir / "choice.json").read_text())
    choice["changed_files"] += [{"path": ".github/workflows/x.yml", "kind": "no_tests_read"},
                                {"path": "tests/conftest.py", "kind": "shared_setup"}]  # fmt: skip
    (run_dir / "choice.json").write_text(json.dumps(choice))
    links = {"run": "https://github.com/o/r/actions/runs/1/job/2#step:7:1"}
    body = render(load_run(run_dir), _context(author_can_write=False, links=links, checks_seconds=230,
                                              comment_seconds=640))  # fmt: skip
    assert (
        "changes files that steer the checks themselves (`.github/workflows/x.yml` (the checks' own files)"
        in body
    )
    assert "comes from someone who cannot write to this repository" in body
    assert "Checks finished after 3 minutes 50 seconds; this comment after 10 minutes 40 seconds." in body
    assert "](https://github.com/o/r/actions/runs/1/job/2#step:7:1)" in body
    assert "Each number above links to its command and output." in body


def test_only_githubs_own_links_are_used(tmp_path):
    run = load_run(_run_dir(tmp_path, BROKEN, [_caused()]))
    body = render(run, _context(links={"run": "https://evil.example/x"}))
    assert "evil" not in body


def test_needs_attention():
    def run(verdicts, gaps=()):
        failures = [{"verdict": v} for v in verdicts]
        return RunResults(choice={"targets": {}}, chosen=TestCounts(), full=None, investigation=failures,
                          timings={}, measure={"gaps": list(gaps)})  # fmt: skip

    assert not needs_attention(run(["flaky, known"]), _context())
    assert needs_attention(run(["caused"]), _context())
    assert needs_attention(run([], [{"kind": "no test runs this line"}]), _context())


def test_mark_is_red_only_for_caused_or_undetermined():
    def run(verdicts):
        failures = [
            {"verdict": v, "turns_mark_red": v.startswith("caused") or v == "undetermined"} for v in verdicts
        ]
        return RunResults(choice={}, chosen=TestCounts(), full=None, investigation=failures, timings={})

    assert mark_for(run(["flaky, known", "environment"]))[0] == "success"
    assert mark_for(run(["flaky, known", "caused"]))[0] == "failure"
    assert mark_for(run(["undetermined"]))[0] == "failure"


def test_counts_say_how_many_full_runs_they_are_out_of(tmp_path):
    flaky = {"test": "tests/test_x.py::test_y", "verdict": "flaky, known", "failure": "boom",
             "evidence": {"new_reruns_passed": [False, True, True], "failed_on_main_runs": 2, "history_runs": 3}}  # fmt: skip
    run_dir = _run_dir(tmp_path, BROKEN, [_caused(), flaky])  # a caused failure: the comment's full form
    body = render(load_run(run_dir), _context())
    assert "failed in 2 of the last 3 full runs on the main code" in body  # not "of the last 50"


def test_files_changed_on_the_main_code_since_the_map_are_named_and_not_put_on_the_author(tmp_path):
    run_dir = _run_dir(tmp_path, BROKEN, [_caused()], "chosen_seconds=41\n")  # the comment's full form
    choice = json.loads((run_dir / "choice.json").read_text())
    choice["changed_since_map"] = ["aiohttp/helpers.py"]
    (run_dir / "choice.json").write_text(json.dumps(choice))
    body = render(load_run(run_dir), _context())
    assert ("1 file(s) changed on the main code since then count as changed too, and their tests ran:"
            " `aiohttp/helpers.py`. This pull request is not judged on them.") in body  # fmt: skip


def test_an_order_failure_seen_on_both_codes_is_explained_in_the_comment(tmp_path):
    check = {"status": "checked", "earlier": 2, "failed_in_order_new": [True] * 3, "failed_in_order_old": [True] * 3,
             "order_dependent": False}  # fmt: skip
    already = {"test": "tests/test_x.py::test_y", "verdict": "already failing", "failure": "boom",
               "evidence": {"new_reruns_passed": [True] * 3, "order_check": check}}  # fmt: skip
    body = render(load_run(_run_dir(tmp_path, BROKEN, [_caused(), already])), _context())
    assert (
        "fails after the tests that ran before it in its lane, on the new code and on the old code alike"
        in body
    )


def test_a_comment_too_long_for_github_is_cut_at_a_line_with_its_boxes_closed():
    from receipts.comment import GITHUB_COMMENT_LIMIT, fit_to_github

    head = "### Receipts for the new code `abc1234`\n\n**In short:** many failures.\n\n"
    patch = "<details><summary>The kept tests, as a patch</summary>\n\n````diff\n" + "+    assert x\n" * 9000
    body = head + patch + "````\n\n</details>\n"
    assert len(body) > GITHUB_COMMENT_LIMIT
    cut = fit_to_github(body, URL)
    assert len(cut) <= GITHUB_COMMENT_LIMIT and cut.startswith(head)
    lines = cut.splitlines()
    assert lines.count("````") == 1 and cut.count("</details>") == 1  # the box and the details are closed
    assert cut.rstrip().endswith(f"the full text is in [the run's summary]({URL}).")
    assert fit_to_github(head, URL) == head  # a comment that fits is never touched


def test_every_failure_group_is_shown_when_it_fits(tmp_path):
    groups = [
        _caused(f"tests/test_web_response.py::test_{n}", failure=f"KeyError: 'k{n}'") for n in range(25)
    ]
    body = render(load_run(_run_dir(tmp_path, BROKEN, groups)), _context())
    assert all(f"test_{n}`" in body for n in range(25))  # no count of Receipts' own; GitHub's limit decides


def test_the_earlier_comment_is_found_on_any_page(monkeypatch):
    # gh --paginate prints one JSON list per page, one after another (as in fixtures/pr_14490_files_paginated_raw.txt).
    import subprocess

    import receipts.publish as publish_module
    from receipts.comment import MARKER

    people = [{"id": n, "body": "looks good", "user": {"type": "User"}} for n in range(100)]
    ours = [{"id": 555, "body": f"{MARKER}\nold comment", "user": {"type": "Bot"}}]
    pages = json.dumps(people) + json.dumps(ours)

    def fake_run(command, **kwargs):
        assert "--paginate" in command
        return subprocess.CompletedProcess(command, 0, pages, "")

    monkeypatch.setattr(publish_module.subprocess, "run", fake_run)
    assert publish_module.existing_comment("o/r", 7)["id"] == 555  # before: only the first 100 were read


def test_written_tests_none_is_followed_by_a_sentence(tmp_path):
    """The reason after "Written tests: none." starts a sentence of its own, so it starts with a capital letter."""
    run_dir = _run_dir(tmp_path, BROKEN, [_caused()])
    reason = "real model calls are switched off until the way to test them is agreed"
    think = {"status": "ran", "real_calls": False, "writing": {"status": "not run", "reason": reason}}
    body = render(load_run(run_dir, _with_think(tmp_path, think)), _context())
    assert (
        "Written tests: none. Real model calls are switched off until the way to test them is agreed." in body
    )


def test_four_line_form_says_why_no_note_is_suggested(tmp_path):
    """The short form says what a note's outcome means, never Receipts' own status word.

    Live on the demo copy (30 Nov 2026), with the AI on: "Release note: nothing supported." The long form already said
    "No note suggested: the facts did not support any drafted sentence."
    """
    run_dir = _run_dir(tmp_path, PASSING, [], "chosen_seconds=41\n")
    (run_dir / "measure.json").write_text(json.dumps({"grade": "all the tests together catch 1 of 1 planted bugs",
                                                       "gaps": [], "planted": []}))  # fmt: skip
    think = {"status": "ran", "real_calls": True, "cost_usd": 0.0071, "note": {"status": "nothing supported",
                                                                               "type": "bugfix"}}  # fmt: skip
    body = render(load_run(run_dir, _with_think(tmp_path, think)), _context())
    assert "nothing needs your attention" in body
    assert "- **Release note:** no note suggested: the facts did not support any drafted sentence." in body
    assert "**Release note:** nothing supported." not in body


def test_the_counts_in_short_add_up_and_one_more_bug_is_one_bug():
    # 30 Nov 2026, aiohttp's pull request 13821 replayed: "All 4,842 existing tests ran: 4,766 passed, 2 failed"
    # left 74 skipped tests unsaid, and "… and 1 more planted bugs no test caught." (the REAL counts of that run).
    def run(passed, failed, skipped, not_caught=0):
        chosen = TestCounts(total=passed + failed + skipped, passed=passed, failed=failed, skipped=skipped)
        failures = [{"verdict": "caused", "turns_mark_red": True}] * failed
        gaps = [{"kind": "planted bug not caught", "path": "aiohttp/x.py", "line": 10 + n, "operator": "o",
                 "occurrence": 0, "before": "a", "after": "b", "outcome": "not caught"} for n in range(not_caught)]  # fmt: skip
        return RunResults(choice={"everything": True, "targets": {}}, chosen=chosen, full=None,
                          investigation=failures, timings={}, measure={"gaps": gaps, "grade": "g"})  # fmt: skip

    body = render(run(4766, 2, 74), _context())
    assert "All 4,842 existing tests ran: 4,766 passed, 2 failed, 74 skipped" in body
    assert "All 4,842 existing tests ran: all passed" not in render(run(4766, 0, 74), _context())
    assert "All 4,840 existing tests ran: 4,766 passed, 74 skipped" in render(run(4766, 0, 74), _context())
    assert "All 256 existing tests ran: all passed" in render(run(256, 0, 0), _context())
    assert "… and 1 more planted bug no test caught." in render(run(256, 0, 0, not_caught=4), _context())


def test_the_reason_for_the_notes_type_ends_with_one_full_stop(tmp_path):
    # REAL (aiohttp's pull request 5313 replayed, 30 Nov 2026): the AI's reason ended with a full stop and the
    # comment added its own: "... or change packaging.. Interface comparison: ...".
    reason = ("The change makes passing a naive datetime to last_modified emit a DeprecationWarning. It warns "
              "about existing usage and does not fix a defect or change packaging.")  # fmt: skip
    think = {"status": "ran", "real_calls": True, "cost_usd": 0.13,
             "interface": {"added": [], "removed": [], "reshaped": []},
             "note": {"status": "drafted", "type": "deprecation", "type_reason": reason,
                      "file": "5304.deprecation.rst", "sources": ["pull_request.title"],
                      "text": "Passing a naive ``datetime`` to ``last_modified`` started to emit a ``DeprecationWarning``.",
                      "cut": []}}  # fmt: skip
    body = render(load_run(_run_dir(tmp_path, PASSING, []), _with_think(tmp_path, think)), _context())
    assert (
        "or change packaging. Interface comparison: 0 public names added" in body
        and "packaging.." not in body
    )

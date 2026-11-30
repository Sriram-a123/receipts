"""Tests for the proof's scripts (proof/): replay, scoring, the results table, verdict cases, plain Claude.

WHAT is tested, and WHY
    - Replay text: links, mentions and other-repository references are removed,
      so the original project gets no notification from the copy.
    - Replay trees: built with git's plumbing in real (temporary) repositories:
      upstream's tree without its GitHub automation, plus the copy's own files;
      in "hidden" mode the author's tests and notes are kept aside.
    - Replay waiting: a publish run is taken for a pull request only by the name
      the publisher gives it (the run it publishes and that run's commit); REAL
      publish runs made before that name existed are never taken; the comment is
      collected only when both publish runs have finished (REAL lists), or only
      the checks' when the AI job was switched off.
    - Side by side: a mode reuses the main code only when it is exactly the pull
      request's base (real git repositories).
    - The comparison: the author's, Receipts' and plain Claude's tests are counted
      on the same planted bugs (REAL results of one pull request), and a missing
      replay is reported.
    - Scoring reads saved replays (REAL JUnit reports of aiohttp's tests) and
      counts safety, savings, planted bugs and notes; a pull request that was not
      replayed is reported, never dropped.
    - The README table is written between its markers, and says "no results
      yet" before any run.
    - Verdict cases: failed tests are read from a CI log; a made already-failing
      case breaks the test at its first line; scoring counts a flaky failure
      blamed on the author.
    - Plain Claude: credential-shaped text is refused; its tests become a patch.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import pytest

PROOF = Path(__file__).parent.parent / "proof"
sys.path.insert(0, str(PROOF))

import compare
import plain_ai
import replay
import results_table
import score
import verdict_cases

FIXTURES = Path(__file__).parent / "fixtures"


def test_replay_text_has_no_links_mentions_or_cross_references():
    text = "Fixes aio-libs/aiohttp#5304, thanks @someone! See https://example.com/x and #12."
    assert replay.clean_text(text) == "Fixes issue 5304, thanks someone! See (link removed) and #12."


def test_hidden_mode_keeps_the_answer_key_aside():
    changed = [("M", "aiohttp/web.py"), ("A", "tests/test_web.py"), ("A", "CHANGES/1.bugfix.rst"),
               ("M", ".github/workflows/ci.yml")]  # fmt: skip
    applied, aside = replay.split_changes(changed, "hidden")
    assert applied == [("M", "aiohttp/web.py")]
    assert aside == [("A", "tests/test_web.py"), ("A", "CHANGES/1.bugfix.rst")]
    assert replay.split_changes(changed, "merged")[0] == changed[:3]


def test_the_replay_looks_for_the_name_the_publisher_gives_its_runs():
    # The run-name line of receipts-publish.yml, with GitHub's values put in, must be exactly the name the replay
    # waits for; a change to either one alone would make every replay wait until it gives up.
    workflow = (Path(__file__).parent.parent / ".github" / "workflows" / "receipts-publish.yml").read_text()
    run_name = next(
        line.split(":", 1)[1].strip() for line in workflow.splitlines() if line.startswith("run-name:")
    )
    sha = "8dc160cccbd5350e268b66f063ee10bcc6140e4a"
    for name in replay.PUBLISHED_RUNS:
        filled = run_name.replace("${{ github.event.workflow_run.name }}", name)
        filled = filled.replace("${{ github.event.workflow_run.head_sha }}", sha)
        assert filled == replay.publish_title(name, sha)


def test_publish_runs_without_that_name_are_never_taken_for_the_pull_requests():
    # REAL list of the first replay's two publish runs (30 Nov 2026), made before the publisher named its runs.
    # GitHub recorded both on the main code's commit as plain "receipts-publish", so nothing in them names the
    # pull request's commit: the replay keeps waiting instead of guessing which comment is finished.
    runs = json.loads((FIXTURES / "publish_runs" / "before_run_names.json").read_text())
    assert [r["displayTitle"] for r in runs] == ["receipts-publish", "receipts-publish"]
    assert all(r["status"] == "completed" for r in runs)
    assert replay.finished_publishing(runs, "8dc160cccbd5350e268b66f063ee10bcc6140e4a") is None


def test_the_replay_collects_only_after_both_publish_runs_have_finished():
    # REAL lists of the publish runs during the replay of aiohttp's pull request 13176 (30 Nov 2026), the first
    # with the named runs: at 17:01 the checks' part was published and the AI job was still running; at 17:06
    # both were published.
    sha = "076ec16aca38f36ea61d5e1faf3e123eeb0ae7a0"
    waiting = json.loads((FIXTURES / "publish_runs" / "while_ai_publish_unfinished.json").read_text())
    assert replay.finished_publishing(waiting, sha) is None
    done = json.loads((FIXTURES / "publish_runs" / "both_published.json").read_text())
    found = replay.finished_publishing(done, sha)
    assert found is not None
    assert [r["displayTitle"] for r in found] == [replay.publish_title(w, sha) for w in replay.PUBLISHED_RUNS]
    # Another commit's publish runs are never taken for this one.
    assert replay.finished_publishing(done, "8dc160cccbd5350e268b66f063ee10bcc6140e4a") is None
    # With the AI job switched off (its run ended "skipped") there is nothing more to publish after the checks.
    only_checks = replay.finished_publishing(waiting, sha, ai_skipped=True)
    assert only_checks is not None
    assert [r["displayTitle"] for r in only_checks] == [replay.publish_title("receipts-pr", sha)]


def test_a_slow_download_is_waited_for_and_one_that_stands_still_is_cut(tmp_path):
    # 30 Nov 2026: GitHub sent artifacts at about 55 KB/s, so a 38 MB artifact took about 12 minutes, and a time
    # limit on the whole download cut every try. Now only a download that sends nothing for a while is cut.
    # Real processes stand in for "gh api": one sends slowly but steadily, the other sends once and stands still.
    sends_slowly = "import sys, time\nfor _ in range(6):\n    sys.stdout.buffer.write(b'x' * 10)\n    sys.stdout.flush()\n    time.sleep(0.4)"
    slow = (sys.executable, "-c", sends_slowly)
    assert replay._fetch("unused", tmp_path / "slow", stall_seconds=1, poll=0.1, command=slow) is True
    assert (tmp_path / "slow").read_bytes() == b"x" * 60
    sends_once = "import sys, time\nsys.stdout.buffer.write(b'x')\nsys.stdout.flush()\ntime.sleep(60)"
    still = (sys.executable, "-c", sends_once)
    started = time.monotonic()
    assert replay._fetch("unused", tmp_path / "still", stall_seconds=1, poll=0.1, command=still) is False
    assert time.monotonic() - started < 10


def test_a_cut_download_is_made_again_and_a_missing_one_stops_the_replay(tmp_path):
    tries = []

    def cut_once(path, target, *, stall_seconds):
        tries.append((path, stall_seconds))
        if len(tries) == 1:
            target.write_bytes(b"PK half")  # what a cut download leaves
            return False
        with zipfile.ZipFile(target, "w") as packed:
            packed.writestr("measure.json", "{}")
        return True

    found = replay._download("o/r", 1, "receipts-run", tmp_path / "a", required=True, pause=0,
                             artifact_id=lambda *_: 7, fetch=cut_once)  # fmt: skip
    assert found is True and (tmp_path / "a" / "measure.json").exists()
    assert tries == [("repos/o/r/actions/artifacts/7/zip", 120)] * 2
    assert not (tmp_path / ".receipts-run.zip").exists()  # the archive is never left behind
    with pytest.raises(RuntimeError, match="could not be downloaded in 4 tries"):
        replay._download("o/r", 1, "receipts-run", tmp_path / "b", required=True, pause=0,
                         artifact_id=lambda *_: 7, fetch=lambda *_, **__: False)  # fmt: skip
    # The AI job keeps no file when it was switched off: nothing to download, and the replay goes on.
    assert replay._download("o/r", 1, "receipts-think", tmp_path / "c", required=False, pause=0,
                            artifact_id=lambda *_: None, fetch=cut_once) is False  # fmt: skip


def test_a_replay_picks_up_only_its_own_open_pull_request(tmp_path):
    # A replay started again with --resume picks up the pull request it opened before it stopped, but only when
    # that pull request is on this main code and holds this replay's code (real git repositories).
    copy = tmp_path / "copy"
    base = _repo(copy, {"pkg/a.py": "A = 1\n"})
    (copy / "pkg/a.py").write_text("A = 2\n")
    _git(copy, "commit", "-q", "-am", "the replayed change")
    head = _git(copy, "rev-parse", "HEAD")
    tree = _git(copy, "rev-parse", "HEAD^{tree}")
    assert replay.picked_up(copy, head, base, tree) == head
    with pytest.raises(SystemExit, match="other main code"):
        replay.picked_up(copy, head, head, tree)
    with pytest.raises(SystemExit, match="other code than this replay's"):
        replay.picked_up(copy, head, base, _git(copy, "rev-parse", f"{base}^{{tree}}"))


def test_the_main_code_is_reused_only_when_it_is_exactly_the_pull_requests_base(tmp_path):
    # Modes of one pull request run side by side: the second reuses the main code the first pushed, but only
    # when it is the very same tree; any other main code would compare the pull request with the wrong code.
    copy = tmp_path / "copy"
    first = _repo(copy, {"pkg/a.py": "A = 1\n"})
    _git(copy, "update-ref", "refs/remotes/origin/main", first)
    tree = _git(copy, "rev-parse", f"{first}^{{tree}}")
    assert replay.reusable_main(copy, tree) == first
    (copy / "pkg/a.py").write_text("A = 2\n")
    _git(copy, "commit", "-q", "-am", "another pull request's base")
    other = _git(copy, "rev-parse", "HEAD")
    _git(copy, "update-ref", "refs/remotes/origin/main", other)
    assert replay.reusable_main(copy, tree) is None


def test_a_patch_named_from_where_the_replay_started_is_applied_in_the_copy(tmp_path, monkeypatch):
    # 30 Nov 2026: the plain-ai replay of 13509 was given proof/results/plain-ai/13509/tests.patch, relative to
    # Receipts' folder; git ran inside the copy and found no such file. Real git repositories and a real patch.
    copy = tmp_path / "copy"
    _repo(copy, {"tests/test_a.py": "def test_a():\n    assert True\n"})
    tree = _git(copy, "rev-parse", "HEAD^{tree}")
    (copy / "tests/test_a.py").write_text("def test_a():\n    assert True\n\n\ndef test_b():\n    assert 1\n")
    patch = tmp_path / "work" / "tests.patch"
    patch.parent.mkdir()
    patch.write_text(_git(copy, "diff") + "\n")
    _git(copy, "checkout", "--", ".")
    monkeypatch.chdir(tmp_path / "work")
    patched = replay._with_patch(copy, tree, Path("tests.patch"))
    assert "def test_b" in _git(copy, "show", f"{patched}:tests/test_a.py")


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True, check=True
    ).stdout.strip()


def _repo(path: Path, files: dict[str, str]) -> str:
    path.mkdir()
    _git(path, "init", "-q", "-b", "main")
    _git(path, "config", "user.email", "proof@example.com")
    _git(path, "config", "user.name", "proof")
    for name, text in files.items():
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).write_text(text)
    _git(path, "add", "-A")
    _git(path, "commit", "-q", "-m", "start")
    return _git(path, "rev-parse", "HEAD")


def test_trees_are_upstream_without_its_automation_plus_the_copys_own_files(tmp_path):
    base = _repo(tmp_path / "upstream", {"pkg/a.py": "A = 1\n", "tests/test_a.py": "def test(): ...\n",
                                         ".github/workflows/ci.yml": "upstream ci\n"})  # fmt: skip
    up = tmp_path / "upstream"
    (up / "pkg/a.py").write_text("A = 2\n")
    (up / "tests/test_a.py").write_text("def test(): assert True\n")
    _git(up, "commit", "-q", "-am", "change")
    merge = _git(up, "rev-parse", "HEAD")
    copy = tmp_path / "copy"
    _repo(copy, {".github/receipts.toml": "x = 1\n", ".github/workflows/receipts-pr.yml": "ours\n",
                 "COPY-NOTICE.md": "a copy\n", "other.txt": "not copied\n"})  # fmt: skip
    _git(copy, "fetch", "-q", str(up), base, merge)
    tree = replay.overlay_tree(copy, base, None, None)
    names = set(_git(copy, "ls-tree", "-r", "--name-only", tree).splitlines())
    assert names == {"pkg/a.py", "tests/test_a.py", ".github/receipts.toml", ".github/workflows/receipts-pr.yml",
                     "COPY-NOTICE.md"}  # fmt: skip
    applied, _ = replay.split_changes([("M", "pkg/a.py"), ("M", "tests/test_a.py")], "hidden")
    head = replay.overlay_tree(copy, base, applied, merge)
    assert _git(copy, "cat-file", "-p", f"{head}:pkg/a.py") == "A = 2"
    assert _git(copy, "cat-file", "-p", f"{head}:tests/test_a.py") == "def test(): ..."  # kept aside
    patched = replay.with_files(copy, head, {"tests/test_new.py": "def test_new(): ...\n"})
    assert "tests/test_new.py" in _git(copy, "ls-tree", "-r", "--name-only", patched)


def _saved_replay(results: Path, number: int) -> None:
    run = results / f"{number}-hidden" / "receipts-run"
    run.mkdir(parents=True)
    shutil.copyfile(FIXTURES / "broken_setter" / "junit.xml", run / "full.xml")
    shutil.copyfile(FIXTURES / "broken_setter" / "junit.xml", run / "chosen.xml")
    (run / "choice.json").write_text(json.dumps({"everything": False, "targets": {}}))
    (run / "timings.txt").write_text("chosen_seconds=20\nfull_seconds=160\n")
    (run / "measure.json").write_text(json.dumps({"planted": [{"outcome": "caught", "path": "p", "line": 1},
                                                              {"outcome": "not caught", "path": "p", "line": 2}]}))  # fmt: skip
    think = results / f"{number}-hidden" / "receipts-think"
    think.mkdir()
    (think / "think.json").write_text(json.dumps({"cost_usd": 0.9, "note": {"status": "drafted", "type": "bugfix"},
                                                  "writing": {"written": 3, "kept": [{}], "planted": {"after": 2}}}))  # fmt: skip
    key = results / f"{number}-hidden" / "answer-key" / "CHANGES"
    key.mkdir(parents=True)
    (key / "123.bugfix.rst").write_text("Fixed it.\n")


def test_scores_come_from_the_saved_replays(tmp_path):
    _saved_replay(tmp_path, 101)
    split = tmp_path / "split.json"
    split.write_text(json.dumps({"groups": {"scored_ai": [101, 102]}}))
    result = score.score(tmp_path, split)
    totals = result["totals"]
    assert totals["replayed"] == 1 and totals["not_replayed"] == [102]
    assert totals["failures_found_by_chosen"] == "3 of 3"  # the real report of the broken setter: 3 failures
    row = result["rows"][0]
    assert row["planted"]["existing"] == 1 and row["planted"]["with_receipts"] == 2
    assert row["note"]["same_type"] is True and totals["note_agreement"] == "1 of 1"


def test_readme_table_before_and_after_results(tmp_path):
    readme = tmp_path / "README.md"
    readme.write_text("# Receipts\n")
    block = results_table.write(readme, tmp_path / "missing.json", tmp_path / "no-comparison.json")
    assert "No results yet" in block and readme.read_text().count(results_table.START) == 1
    scores = tmp_path / "scores.json"
    scores.write_text(json.dumps({"totals": {"replayed": 2, "failures_found_by_chosen": "5 of 5", "misses": [],
                                             "tests_saved_share": 0.95, "planted_gap_closed_median": 0.6,
                                             "note_agreement": "2 of 2", "not_replayed": []},
                                  "pass_marks": {"no miss": True}}))  # fmt: skip
    block = results_table.write(readme, scores, tmp_path / "no-comparison.json")
    assert "| Failures of the full run also found by the chosen tests | 5 of 5 |" in block
    assert "- no miss: passed" in block and readme.read_text().count(results_table.START) == 1


def test_readme_shows_the_side_by_side_before_the_whole_proof_has_run(tmp_path):
    # The comparison of REAL pull request 13509 (fixtures/comparison_13509), with no scores of the whole proof yet.
    readme = tmp_path / "README.md"
    readme.write_text("# Receipts\n")
    comparison = tmp_path / "comparison.json"
    comparison.write_text(json.dumps({"rows": [compare.one(FIXTURES / "comparison_13509", 13509)]}))
    block = results_table.write(readme, tmp_path / "missing.json", comparison)
    assert "### Five pull requests, three sets of tests" in block
    assert "| 13509 | 16 | 14 of 16 | 15 of 16 (9 test(s)) |" in block
    assert "| 13509 | bugfix | drafted (bugfix) | $0.04 | $0.10 |" in block
    assert "Why Receipts wrote no tests on 13509:" in block
    assert "No results yet" not in block and "has not been run yet" in block
    assert readme.read_text().count(results_table.START) == 1


def test_failed_tests_are_read_from_real_ci_log_lines():
    """aiohttp's real CI lines: timestamps, colour codes, a test name with spaces, pytest-timeout's message."""
    found = verdict_cases.failed_tests_in_log((FIXTURES / "ci_log" / "excerpt.log").read_text())
    idna = "tests/test_connector.py::test_tcp_connector_do_not_raise_connector_ssl_error[idna fully-qualified domain name]"
    assert set(found) == {idna, "tests/test_connector.py::test_start_tls_connection_returns_none",
                          "tests/test_connector.py::test_tcp_connector_uses_provided_local_addr"}  # fmt: skip
    assert found[idna].startswith("aiohttp.client_exceptions.ClientConnectorError")
    assert found["tests/test_connector.py::test_start_tls_connection_returns_none"].startswith(
        "Failed: Timeout (>120.0s) from pytest-timeout"
    )


def test_real_cases_only_where_the_same_code_passed_elsewhere(tmp_path):
    log = (FIXTURES / "ci_log" / "excerpt.log").read_text()
    for run, sha in (("100", "a" * 40), ("200", "b" * 40)):
        (tmp_path / run).mkdir()
        (tmp_path / run / "summary.json").write_text(json.dumps({"head_sha": sha, "kind": "failed"}))
        (tmp_path / run / "attempt-1-job-1.log").write_text(log)
    (tmp_path / "runs.jsonl").write_text(json.dumps({"head_sha": "a" * 40, "conclusion": "success"}) + "\n")
    cases, counts = verdict_cases.real_cases(tmp_path)
    assert counts == {"failed_runs_with_logs": 2, "left_out_cause_unknown": 1}
    assert {c["commit"] for c in cases} == {"a" * 40}
    truths = {c["test"]: c["truth"] for c in cases}
    # aiohttp's own per-test limit (pytest-timeout) fired, and the same code passed in another run: an
    # intermittent failure, not one of the box's machine problems (receipts.verdicts.environment_problem).
    assert truths["tests/test_connector.py::test_start_tls_connection_returns_none"] == "flaky"
    assert truths["tests/test_connector.py::test_tcp_connector_uses_provided_local_addr"] == "flaky"
    assert verdict_cases.agrees("machine problem", "environment")
    assert verdict_cases.agrees("machine problem", "flaky, known")
    assert not verdict_cases.agrees("machine problem", "caused")


def test_made_machine_problem_cases_on_both_sides_and_on_the_new_code_only():
    measure = {"planted": [{"outcome": "caught", "caught_by": ["tests/test_a.py::test_x"], "path": "p", "line": 1,
                            "operator": "o", "occurrence": 0}]}  # fmt: skip
    cases = {c["id"]: c for c in verdict_cases.made_cases(7, measure, "base")}
    assert (
        cases["made-7-machine"]["truth"] == "environment" and cases["made-7-machine"]["where"] == "main code"
    )
    assert cases["made-7-machine-new-only"]["truth"] == "caused"
    broken = verdict_cases.break_test(
        "def test_x():\n    assert 1\n", "tests/test_a.py::test_x", "MemoryError"
    )
    assert broken.splitlines()[1] == '    raise MemoryError("Receipts proof: a made case")'


def test_a_made_already_failing_case_breaks_the_test_at_its_first_line():
    source = "import pytest\n\n\n@pytest.mark.x\ndef test_a(x):\n    assert x\n"
    broken = verdict_cases.break_test(source, "tests/test_m.py::test_a[1]")
    assert broken.splitlines()[5] == '    raise AssertionError("Receipts proof: a made case")'
    with pytest.raises(ValueError):
        verdict_cases.break_test(source, "tests/test_m.py::test_missing")


def test_verdict_scoring_counts_flaky_failures_blamed_on_the_author(tmp_path):
    cases = [{"id": "r1", "truth": "flaky", "test": "tests/a.py::t1"},
             {"id": "m1", "truth": "caused", "test": "tests/a.py::t2"},
             {"id": "r2", "truth": "flaky", "test": "tests/a.py::t3"}]  # fmt: skip
    for case, verdict in (("r1", "caused"), ("m1", "caused")):
        folder = tmp_path / f"case-{case}" / "receipts-run"
        folder.mkdir(parents=True)
        test = next(c["test"] for c in cases if c["id"] == case)
        (folder / "investigation.json").write_text(
            json.dumps({"failures": [{"test": test, "verdict": verdict}]})
        )
    result = verdict_cases.score(cases, tmp_path)
    assert result["flaky_blamed_on_author"] == ["r1"] and not result["pass_mark_met"]
    assert result["did_not_reproduce"] == ["r2"]
    assert result["table"] == {"flaky": {"caused": 1}, "caused": {"caused": 1}}


def test_plain_claude_outputs_are_checked_and_its_tests_become_a_patch(tmp_path):
    before, after = tmp_path / "before", tmp_path / "after"
    (before / "tests").mkdir(parents=True)
    (before / "tests" / "test_a.py").write_text("def test_a(): ...\n")
    shutil.copytree(before, after)
    (after / "tests" / "test_new.py").write_text("def test_new():\n    assert 1\n")
    patch = plain_ai.tests_patch(before, after)
    assert "+++ b/tests/test_new.py" in patch and "test_a.py" not in patch


import judge_notes
import planted_200

SAMPLE = FIXTURES / "sample_last_modified"


def test_planted_200_reads_real_coverage_and_picks_the_same_bugs_every_time():
    executed = planted_200.lines_run(SAMPLE / "coverage.sqlite", SAMPLE, "aiohttp/")
    assert executed[("aiohttp/web_response.py", 262)]  # the setter's first line, run by its tests
    first = planted_200.pick(
        SAMPLE, executed, count=5
    )  # the 12 recorded tests run 9 lines that allow an edit
    assert first == planted_200.pick(SAMPLE, executed, count=5) and len(first) == 5
    assert len({(b["path"], b["line"]) for b in first}) == 5  # one bug per line
    assert all(b["path"] == "aiohttp/web_response.py" for b in first)  # the only source file in the fixture


def test_planted_200_finds_a_hole_in_the_map():
    chosen = {"tests/test_a.py::test_x", "tests/test_b.py"}
    ran = {"tests/test_a.py::test_x[1]", "tests/test_b.py::test_y", "tests/test_c.py::test_z"}
    assert planted_200.holes(ran, chosen) == ["tests/test_c.py::test_z"]


def test_planted_200_asks_step_3_for_one_changed_line():
    test_map = {"tests": ["tests/test_web_response.py::test_last_modified_reset"],
                "functions": {"aiohttp/web_response.py::StreamResponse.last_modified#setter": [0]}}  # fmt: skip
    bug = {"path": "aiohttp/web_response.py", "line": 262, "operator": "o", "occurrence": 0}
    chosen = planted_200.chosen_for(bug, SAMPLE, test_map, sources={})
    assert chosen == {"tests/test_web_response.py::test_last_modified_reset"}


def test_the_blind_judge_never_knows_which_note_is_which():
    from receipts.ai.model import StandInModel

    pair = {"pull": 13001, "author": "Fixed X.", "receipts": "Fixed X for users.", "title": "t", "text": "b"}
    note_a, note_b, receipts_is_a = judge_notes.blind(pair)
    assert judge_notes.blind(pair) == (note_a, note_b, receipts_is_a)  # the same draw every time
    model = StandInModel([{"better": "A", "reason": "clearer"}])
    judged = judge_notes.judge(model, [pair])
    assert judged[0]["preferred"] == ("receipts" if receipts_is_a else "author")
    shown = json.dumps(model.questions[0]["material"])
    assert "Receipts" not in shown and "author" not in shown  # nothing says whose note is whose
    sheet, key = judge_notes.sheet_for_a_person([pair])
    assert "Receipts" not in sheet and key == {
        "13001": "A is Receipts' draft" if receipts_is_a else "B is Receipts' draft"
    }


def test_scores_for_the_pilot_and_the_hidden_bug_group(tmp_path):
    _saved_replay(tmp_path, 101)
    (tmp_path / "101-hidden" / "replay.json").write_text(json.dumps({"comment_posted": True, "times": {
        "run_started": "2026-11-29T10:00:00Z", "checks_ended": "2026-11-29T10:04:00Z",
        "comment_ended": "2026-11-29T10:11:00Z"}}))  # fmt: skip
    bug = tmp_path / "101-hidden-bug" / "receipts-think"
    bug.mkdir(parents=True)
    (bug / "think.json").write_text(json.dumps({"writing": {"kept": [{"test": "test_last_modified_timestamp"}],
                                                            "questions": []}}))  # fmt: skip
    correct = tmp_path / "101-kept-on-correct" / "receipts-run"
    correct.mkdir(parents=True)
    shutil.copyfile(FIXTURES / "broken_setter" / "junit.xml", correct / "chosen.xml")  # it fails there
    split = tmp_path / "split.json"
    split.write_text(json.dumps({"groups": {"scored_ai": [101]}}))
    totals = score.score(tmp_path, split)["totals"]
    assert totals["comments_arrived"] == "1 of 1"
    assert totals["median_minutes_to_mark"] == 4.0 and totals["median_minutes_to_comment"] == 11.0
    assert totals["hidden_bugs_locked_in_without_question"] == "1 of 1"


def test_the_three_sets_of_tests_are_counted_on_the_same_planted_bugs():
    # REAL results of aiohttp's pull request 13509 (30 Nov 2026; fixtures/comparison_13509/NOTICE.md): 16 planted
    # bugs; the author's 9 tests and plain Claude's 2 tests each bring the caught bugs to 15; Receipts wrote no
    # tests, because the change broke a test and that failure comes first.
    row = compare.one(FIXTURES / "comparison_13509", 13509)
    planted = row["planted"]
    assert (planted["total"], planted["existing"]) == (16, 14)
    assert planted["author"] == {"tests": 9, "caught": 15, "fail_before_pass_after": 2}
    assert planted["plain_claude"]["tests"] == 2 and planted["plain_claude"]["caught"] == 15
    assert planted["receipts"]["written"] is None and planted["receipts"]["dropped"] == []
    assert planted["receipts"]["status"].startswith("a test fails because of this change")
    assert row["note"]["authors_files"] == ["13509.bugfix.rst"] and row["note"]["receipts_type"] == "bugfix"
    assert row["cost_usd"]["plain_claude"] == pytest.approx(0.0977, abs=0.0001)
    assert row["plain_claude_wrote_tests"] is True
    # Two of its four failed tests are in a file the author's pull request also changed (held back with the answer
    # key): that is why the change "broke" them, and why Receipts wrote no tests here.
    assert row["failures_in_files_the_author_changed"] == ["tests/test_multipart.py"]
    assert compare.why_no_tests([row]).startswith(
        "Why Receipts wrote no tests on 13509: there the author's pull"
    )
    assert "13509 (tests/test_multipart.py)" in compare.why_no_tests([row])
    line = compare.markdown([row]).splitlines()[-1]
    assert line.startswith(
        "| 13509 | 16 | 14 of 16 | 15 of 16 (9 test(s)) | no tests: a test fails because of this change"
    )
    assert line.endswith("| 15 of 16 (2 test(s)) |")
    # A pull request whose replays are not there is reported, never left out.
    assert compare.one(FIXTURES / "comparison_13509", 13001)["status"] == "the hidden replay is missing"


def test_a_pull_request_being_replayed_again_is_reported_from_its_earlier_results(tmp_path):
    # While a pull request is replayed again on a newer version, its earlier results sit in
    # results/earlier-version-<version>/ and the new ones arrive one replay at a time (REAL results of 13509).
    results = tmp_path / "results"
    earlier = results / "earlier-version-3ec2638"
    earlier.mkdir(parents=True)
    for mode in ("hidden", "merged", "plain-ai"):
        shutil.copytree(FIXTURES / "comparison_13509" / f"13509-{mode}", earlier / f"13509-{mode}")
    shutil.copytree(FIXTURES / "comparison_13509" / "plain-ai", results / "plain-ai")
    row = compare.one(results, 13509)
    assert row["status"] == "replayed" and row["replays"] == "earlier-version-3ec2638"
    assert row["planted"]["author"]["caught"] == 15 and row["cost_usd"]["plain_claude"] is not None
    # Two of its three new replays are in: still the earlier results, never a row mixed from two versions.
    for mode in ("hidden", "merged"):
        shutil.copytree(FIXTURES / "comparison_13509" / f"13509-{mode}", results / f"13509-{mode}")
    assert compare.one(results, 13509)["replays"] == "earlier-version-3ec2638"
    # All three are in: the new results.
    shutil.copytree(FIXTURES / "comparison_13509" / "13509-plain-ai", results / "13509-plain-ai")
    assert compare.one(results, 13509)["replays"] == "."
    # Nothing finished anywhere: reported as missing.
    assert compare.one(results, 13001)["status"] == "the hidden replay is missing"


def test_an_ai_job_that_was_stopped_is_reported_as_that(tmp_path):
    # 30 Nov 2026, aiohttp's pull request 13176 replayed again: the AI job was still running after 67 minutes and was
    # stopped; it kept no result file. The row must say so, not "did not run". (The REAL results of 13509, with the
    # AI job's file taken away and the replay's record saying how the job ended.)
    results = tmp_path / "results"
    shutil.copytree(FIXTURES / "comparison_13509", results)
    shutil.rmtree(results / "13509-hidden" / "receipts-think")
    record = results / "13509-hidden" / "replay.json"
    record.write_text(json.dumps({**json.loads(record.read_text()), "ai_conclusion": "cancelled"}))
    row = compare.one(results, 13509)
    assert row["planted"]["receipts"]["written"] is None
    assert row["planted"]["receipts"]["status"] == "the AI job ended as cancelled"
    assert "| no tests: the AI job ended as cancelled |" in compare.markdown([row])


def test_plain_claudes_tests_are_counted_whatever_their_shape():
    # REAL lines of the tests plain Claude wrote on 30 Nov 2026 (four of its seven): a plain function, an async
    # one, and two async methods of a test class. Counting only "+def test" at the start of a line found one.
    patch = (
        "+def test_absolute_url_ssl_connection() -> None:\n"
        "+async def test_timeout_property(make_client_request: _RequestMaker) -> None:\n"
        "+    async def test_empty_first_chunk_deflate(self, protocol: BaseProtocol) -> None:\n"
        "+    async def test_read_base64_multiline_decode(self) -> None:\n"
        "+    result = await obj.read_chunk()  # not a test: no def\n"
        " def test_already_there() -> None:\n"
    )
    assert plain_ai.tests_written(patch) == 4


def test_plain_claudes_folder_is_taken_only_after_the_jobs_secret_scan_marked_it(tmp_path):
    before, after, out = tmp_path / "before", tmp_path / "after", tmp_path / "out"
    (before / "tests").mkdir(parents=True)
    shutil.copytree(before, after)
    assert plain_ai.collect(before, after, out) == 1 and not out.exists()  # not scanned: nothing saved
    (after / plain_ai.SCANNED).write_text("gitleaks found nothing\n")
    assert plain_ai.collect(before, after, out) == 0 and (out / "tests.patch").exists()

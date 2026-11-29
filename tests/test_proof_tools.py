"""Tests for the proof's scripts (proof/): replay, scoring, the results table, verdict cases, plain Claude.

WHAT is tested, and WHY
    - Replay text: links, mentions and other-repository references are removed,
      so the original project gets no notification from the copy.
    - Replay trees: built with git's plumbing in real (temporary) repositories:
      upstream's tree without its GitHub automation, plus the copy's own files;
      in "hidden" mode the author's tests and notes are kept aside.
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
from pathlib import Path

import pytest

PROOF = Path(__file__).parent.parent / "proof"
sys.path.insert(0, str(PROOF))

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
    block = results_table.write(readme, tmp_path / "missing.json")
    assert "No results yet" in block and readme.read_text().count(results_table.START) == 1
    scores = tmp_path / "scores.json"
    scores.write_text(json.dumps({"totals": {"replayed": 2, "failures_found_by_chosen": "5 of 5", "misses": [],
                                             "tests_saved_share": 0.95, "planted_gap_closed_median": 0.6,
                                             "note_agreement": "2 of 2", "not_replayed": []},
                                  "pass_marks": {"no miss": True}}))  # fmt: skip
    block = results_table.write(readme, scores)
    assert "| Failures of the full run also found by the chosen tests | 5 of 5 |" in block
    assert "- no miss: passed" in block and readme.read_text().count(results_table.START) == 1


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
    assert truths["tests/test_connector.py::test_start_tls_connection_returns_none"] == "machine problem"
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
    assert plain_ai.has_credential("token sk-ant-oat01-abcdefghijkl")
    assert not plain_ai.has_credential("def test_x(): assert parse('sk') == 'sk'")
    before, after = tmp_path / "before", tmp_path / "after"
    (before / "tests").mkdir(parents=True)
    (before / "tests" / "test_a.py").write_text("def test_a(): ...\n")
    shutil.copytree(before, after)
    (after / "tests" / "test_new.py").write_text("def test_new():\n    assert 1\n")
    patch = plain_ai.tests_patch(before, after)
    assert "+++ b/tests/test_new.py" in patch and "test_a.py" not in patch

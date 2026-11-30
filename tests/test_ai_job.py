"""Tests for the AI job (`receipts think`), with stand-in models and parts (no real Claude call).

WHAT is tested, and WHY
    - With real calls switched off, the job still runs to the end: every AI step
      records "not run" with the reason, and nothing crashes. This is how the job
      behaves on GitHub until the way to test with Claude is agreed.
    - The public interface is compared on the old and the new code without
      running either: a new public name forces a "feature" note by rule.
    - A full pass with stand-in answers: the note is drafted from the facts,
      including the "before and after" rows that step 7 produced.
    - Page 02's conditions for writing tests: a failure caused by the change
      makes the writing wait; more than 400 changed lines of code means no
      writing; no gaps means nothing to write.
    - A note the pull request already adds is checked instead of drafting one.
    - The linked issue is read from "Fixes #N" wording.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

pytest.importorskip("langgraph")

from receipts.ai.job import JobInputs, JobParts, linked_issue, run_ai_job, writing_wanted
from receipts.ai.model import Budget, ClaudeModel, ModelError, StandInModel
from receipts.comment import Context, render
from receipts.notes import NotesRules
from receipts.publish import load_run
from receipts.settings import BoxSettings, Settings

TOWNCRIER = """[tool.towncrier]
directory = "CHANGES/"
filename = "CHANGES.rst"

[[tool.towncrier.type]]
directory = "feature"
name = "Features"
showcontent = true

[[tool.towncrier.type]]
directory = "bugfix"
name = "Bug fixes"
showcontent = true
"""
RULES = NotesRules(folder="CHANGES/", filename="{issue}.{type}.rst", types=["bugfix", "feature", "misc"],
                   contributor_types=["misc"])  # fmt: skip


def _project(root: Path, extra: str = "") -> None:
    (root / "pkg").mkdir(parents=True)
    (root / "pkg" / "__init__.py").write_text(f"def fetch(url):\n    return url\n{extra}")
    (root / "CHANGES").mkdir()
    (root / "CHANGES" / "README.rst").write_text("Notes go here.\n")
    (root / "pyproject.toml").write_text(TOWNCRIER)


def _inputs(tmp_path: Path, *, investigation=None, measure=None, changed=None, body="Fixes #12") -> JobInputs:
    old, new, run = tmp_path / "old", tmp_path / "new", tmp_path / "run"
    _project(old)
    _project(new, extra="\n\ndef fetch_all(urls):\n    return [fetch(u) for u in urls]\n")
    run.mkdir()
    changed = changed or [{"path": "pkg/__init__.py", "kind": "code", "status": "M", "functions": ["fetch_all"],
                           "added_lines": [4, 5, 6], "removed_count": 0}]  # fmt: skip
    (run / "choice.json").write_text(json.dumps({"base": "abc", "changed_files": changed, "targets": {}}))
    (run / "investigation.json").write_text(json.dumps({"failures": investigation or []}))
    if measure is not None:
        (run / "measure.json").write_text(json.dumps(measure))
    settings = Settings(package_prefix="pkg/", box=BoxSettings(image="x@sha256:0", install=[]), notes=RULES)
    return JobInputs(run_dir=run, new_dir=new, old_dir=old, record_dir=None, settings=settings,
                     pull={"title": "Add fetch_all", "body": body, "number": 7},
                     issue_text="Users want to fetch many URLs at once.", issue_number="12")  # fmt: skip


def _parts(model, explain=None, write_round=None, check_round=None) -> JobParts:
    def off(_):
        raise ModelError("not used in this test")

    return JobParts(small_model=model, budget=Budget(limit_usd=2.0), explain=explain or off,
                    write_round=write_round or off, check_round=check_round or off)  # fmt: skip


def test_with_real_calls_off_every_ai_step_says_not_run(tmp_path):
    model = ClaudeModel(model="claude-sonnet-5-5", max_budget_usd=0.5)  # real calls not allowed
    result = run_ai_job(_inputs(tmp_path), _parts(model), real_calls=False)
    assert result["note"]["status"] == "not run"
    assert "switched off" in result["note"]["reason"]
    assert result["interface"]["added"] == ["pkg.fetch_all"]  # read without running any code
    assert result["log"][0] == "fetch_evidence" and result["log"][-1] == "write_note"
    assert result["cost_usd"] == 0


def test_note_is_drafted_from_the_facts_including_step_7_rows(tmp_path):
    model = StandInModel([
        {"type": "feature", "type_reason": "a public name was added",
         "sentences": [{"text": "Added ``fetch_all`` to fetch many URLs at once.",
                        "sources": ["interface", "issue", "table.row1"]}]},
        {"supported": True, "reason": "the interface and the issue say so"},
    ])  # fmt: skip
    rounds = iter([2, 0])

    def write_round(state):
        return {"tests": [{"name": "test_fetch_all"}],
                "writing": {"status": "ran", "table": [{"test": "test_fetch_all", "before": "no fetch_all",
                                                        "after": "returns a list"}]}}  # fmt: skip

    def check_round(state):
        return {"gaps_left": next(rounds), "writing": state["writing"]}

    measure = {"gaps": [{"kind": "not caught", "path": "pkg/__init__.py", "line": 5}]}
    result = run_ai_job(
        _inputs(tmp_path, measure=measure),
        _parts(model, write_round=write_round, check_round=check_round),
        real_calls=False,
    )
    note = result["note"]
    assert note["status"] == "drafted", note
    assert note["file"] == "12.feature.rst"
    assert result["rounds"] == 2  # gaps were left after the first round, and budget too
    material = model.questions[0]["material"]
    assert material["table.row1"]["after"] == "returns a list"
    assert material["issue"].startswith("Users want")


def test_conditions_for_writing_tests():
    base = {"caused": [], "changed_lines_of_code": 10, "measure": {"gaps": [{"line": 1}]}}
    assert writing_wanted(base) == (True, "")
    assert "waits" in writing_wanted({**base, "caused": ["tests/test_a.py::test_x"]})[1]
    assert "more than 400" in writing_wanted({**base, "changed_lines_of_code": 401})[1]
    assert writing_wanted({**base, "measure": {"gaps": []}}) == (False, "step 6 found no gaps")
    assert writing_wanted({**base, "measure": None})[0] is False


def test_only_explainable_failures_reach_step_5_4(tmp_path):
    seen = []

    def explain(evidence):
        seen.extend(f["test"] for f in evidence["failures"])
        raise ModelError("the service is down")

    investigation = [
        {"test": "tests/test_a.py::test_caused", "verdict": "caused", "ai_explains": True},
        {"test": "tests/test_a.py::test_known", "verdict": "flaky, known", "ai_explains": False},
    ]
    model = StandInModel([])
    result = run_ai_job(_inputs(tmp_path, investigation=investigation), _parts(model, explain=explain),
                        real_calls=False)  # fmt: skip
    assert seen == ["tests/test_a.py::test_caused"]
    assert result["explanations"][0]["status"] == "not run"
    assert "the service is down" in result["explanations"][0]["reason"]
    assert result["writing"]["status"] == "not needed"  # step 6 did not run in this test


def test_existing_note_is_checked_instead_of_drafted(tmp_path):
    inputs = _inputs(tmp_path, changed=[
        {"path": "pkg/__init__.py", "kind": "code", "status": "M", "functions": ["fetch_all"],
         "added_lines": [4], "removed_count": 0},
        {"path": "CHANGES/12.bugfix.rst", "kind": "no_tests_read", "status": "A"},
    ])  # fmt: skip
    (inputs.new_dir / "CHANGES" / "12.bugfix.rst").write_text("Fixed ``fetch_all``.\n")
    model = StandInModel([{"supported": True, "reason": "matches"}])
    result = run_ai_job(inputs, _parts(model), real_calls=False)
    check = result["note"]["checks"][0]
    assert result["note"]["status"] == "checked existing"
    assert any("should be 'feature'" in p for p in check["problems"])  # a new public name is a feature


def test_linked_issue():
    assert linked_issue("This fixes #5304 and more") == "5304"
    assert linked_issue("Closes: #12") == "12"
    assert linked_issue("See #12 for context") == ""


def test_switched_off_parts_ask_the_model_nothing(tmp_path):
    from dataclasses import replace

    from receipts.settings import Parts

    inputs = _inputs(tmp_path, investigation=[{"test": "t", "verdict": "caused", "ai_explains": True}])
    inputs.settings = replace(inputs.settings, parts=Parts(release_note=False, explanations=False))
    model = StandInModel([])  # any question would fail: it has no answer
    result = run_ai_job(inputs, _parts(model), real_calls=False)
    assert result["note"]["status"] == "switched off"
    assert result["explanations"] == [] and model.questions == []


def test_size_limit_comes_from_the_settings():
    base = {"caused": [], "changed_lines_of_code": 50, "measure": {"gaps": [{"line": 1}]}}
    assert writing_wanted(base, size_limit=40)[1] == "the pull request changes 50 lines of code, more than 40"
    assert writing_wanted({**base, "measure": {"switched_off": True}})[0] is False


def test_a_step_not_run_is_named_once_in_the_comment(tmp_path):
    """A step that did not run says why in its own words, and the comment names the step once.

    Live on the demo copy, in dry mode (30 Nov 2026), the comment read "Release note: the release note: real model
    calls are switched off ...": the AI job put the step's name in front of the reason, and every place that shows a
    reason already names its step. The four-line comment is rendered here from this job's own result, as the
    publisher renders it from think.json.
    """
    model = ClaudeModel(model="claude-sonnet-5-5", max_budget_usd=0.5)  # real calls not allowed
    result = run_ai_job(_inputs(tmp_path / "job"), _parts(model), real_calls=False)
    reason = "real model calls are switched off until the way to test them is agreed"
    assert result["note"] == {"status": "not run", "reason": reason}
    fixtures = Path(__file__).parent / "fixtures"
    run_dir = tmp_path / "run-files"
    run_dir.mkdir()
    shutil.copyfile(fixtures / "publish" / "choice_setter.json", run_dir / "choice.json")
    shutil.copyfile(fixtures / "sample_last_modified" / "junit.xml", run_dir / "chosen.xml")
    (run_dir / "investigation.json").write_text(json.dumps({"failures": []}))
    (run_dir / "measure.json").write_text(json.dumps({"grade": "all the tests together catch 1 of 1 planted bugs",
                                                      "gaps": [], "planted": []}))  # fmt: skip
    think_dir = tmp_path / "think"
    think_dir.mkdir()
    (think_dir / "think.json").write_text(json.dumps({**result, "status": "ran"}))
    body = render(load_run(run_dir, think_dir), Context(run_url="https://github.com/o/r/actions/runs/1",
                                                        head_sha="3f9c2ab" + "0" * 33))  # fmt: skip
    assert f"- **Release note:** {reason}." in body
    assert "the release note: real model calls" not in body

"""The AI job (`receipts think`): steps 5.4, 7 and 8 for one pull request, run by the LangGraph flow.

WHAT this file does
    `run_ai_job(inputs, parts)` runs the flow of receipts.ai.flow with five real
    steps and returns one result (written to think.json for the publisher):

      fetch_evidence    reads the run job's files and the code, and gathers the
                        material every AI step needs (the RAG part): the
                        failures to explain, the gaps of step 6, the public
                        interface of the old and the new code, the notes the
                        pull request already adds
      explain_failures  step 5.4, for the failures whose verdict allows it
      write_tests       step 7, one round of the test-writing agent
      check_tests       step 7.3's gates on what the agent wrote
      write_note        step 8: a drafted note, or a check of the author's note

    Steps 5.4 and 7 are given as `parts` (functions), so the flow and its
    rules are tested here with stand-ins, and the real parts live in their own
    files.

WHY it exists
    All the AI work for a pull request happens in this one job (page 02, "The
    four jobs"): it is the only job that holds the AI key, it never holds the
    right to write on GitHub, and every piece of the pull request's code it
    runs, runs inside the sealed box.

WHY this particular way
    - The project's settings and its note tool are read from the OLD code (the
      main code the pull request starts from), never from the pull request: a
      pull request could otherwise change which box image runs, or plant a
      template that the note tool would execute here, next to the AI key.
    - A step whose model call fails (real calls switched off, the budget spent,
      the service down) records "not run" with the reason, and the other steps
      go on: an AI problem never hides the results that need no AI.
    - Step 7 runs only under page 02's conditions: there are gaps; no failure
      is caused by this change (the comment then leads with that failure and the
      writing waits); and at most 400 changed lines of the project's own code.
      The fourth condition (the author can already write to the repository) is
      checked by the workflow before this job starts.

EXAMPLE
    result = run_ai_job(inputs, parts)
    result["note"]["status"] -> "drafted"
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from griffe import GriffeError

from receipts.ai.model import STEP, Budget, Model, ModelError
from receipts.ai.note import check_existing_note, gather_facts, write_note
from receipts.ai.workspace import tracked_files
from receipts.choose import import_root
from receipts.interface import compare, public_interface
from receipts.notes import existing_notes, project_names
from receipts.settings import Settings
from receipts.verdicts import FLAKY_MAY_BE_NEW, failure_signature

MAX_CHANGED_LINES_FOR_TESTS = 400  # page 02, step 7: larger pull requests get no written tests
MAX_FILE_BYTES = 20_000_000
_LINKED_ISSUE = re.compile(r"\b(?:fix(?:es|ed)?|close[sd]?|resolve[sd]?)\s*:?\s*#(\d+)", re.IGNORECASE)


@dataclass
class JobInputs:
    """Everything the AI job reads. The run job's files are data from a box that ran the pull request."""

    run_dir: Path  # the run job's files (choice.json, investigation.json, measure.json)
    new_dir: Path  # the pull request's checkout
    old_dir: Path | None  # the main code the pull request starts from (a git worktree), trusted
    record_dir: Path | None  # step 1's record (the test map), for step 7's existing tests
    settings: Settings  # read from the old code
    pull: dict[str, Any]  # title, body, number
    issue_text: str = ""
    issue_number: str = ""


@dataclass
class JobParts:
    """The models and the step functions the flow calls. Each part may raise ModelError."""

    small_model: Model  # every small call: the note, its checks, claims, explanations
    budget: Budget
    explain: Callable[[dict[str, Any]], list[dict[str, Any]]]  # step 5.4, given the evidence
    write_round: Callable[[dict[str, Any]], dict[str, Any]]  # step 7.2, one round; given the flow state
    check_round: Callable[[dict[str, Any]], dict[str, Any]]  # step 7.3, gates; given the flow state
    log: list[str] = field(default_factory=list)


def read_json(path: Path, default: Any = None) -> Any:
    """A run job file, as data, with a size cap; `default` when the file is missing."""
    if not path.exists():
        return default
    if path.stat().st_size > MAX_FILE_BYTES:
        raise ValueError(f"{path.name} is larger than allowed")
    return json.loads(path.read_text())


def linked_issue(body: str) -> str:
    """The issue the pull request says it fixes ("Fixes #5304"), or ""."""
    match = _LINKED_ISSUE.search(body or "")
    return match.group(1) if match else ""


def _interface(inputs: JobInputs) -> dict[str, Any]:
    """Public names added, removed and reshaped (read without running any code)."""
    # The package is the prefix's last folder, found under the folders above it: "aiohttp/" is the package
    # aiohttp at the top; "src/receipts/" is the package receipts inside src/ (a "src layout").
    package = PurePosixPath(inputs.settings.package_prefix.strip("/")).name
    above = Path(import_root(inputs.settings.package_prefix))
    if inputs.old_dir is None:
        return {"added": [], "removed": [], "reshaped": [], "error": "the old code is not available"}
    try:
        old = public_interface(inputs.old_dir / above, package)
        new = public_interface(inputs.new_dir / above, package)
    except (GriffeError, ImportError, OSError, SyntaxError, ValueError) as error:  # the note step is told why
        return {"added": [], "removed": [], "reshaped": [], "error": f"{type(error).__name__}: {error}"[:300]}
    result: dict[str, Any] = compare(old, new)
    result["shapes"] = [old, new]  # for the release note's name check (receipts.notes.project_names)
    return result


def gather_evidence(inputs: JobInputs) -> dict[str, Any]:
    """The material of every AI step, read once (the RAG part: exact lookups, never a search by meaning)."""
    choice = read_json(inputs.run_dir / "choice.json", {})
    investigation = read_json(inputs.run_dir / "investigation.json", {}).get("failures", [])
    measure = read_json(inputs.run_dir / "measure.json", None)
    changed = choice.get("changed_files", [])
    interface = _interface(inputs)
    # The project's own names on both sides of the change, for the release note's name check: its public
    # interface, everything its code defines, its files' names, and the changed functions.
    package = PurePosixPath(inputs.settings.package_prefix.strip("/")).name
    sides = [d for d in (inputs.old_dir, inputs.new_dir) if d is not None]
    known = project_names(package, interface.get("shapes", []),
                          [d / inputs.settings.package_prefix.strip("/") for d in sides],
                          sorted({path for d in sides for path in tracked_files(d)}))  # fmt: skip
    for item in changed:
        known.update(item.get("functions", []))
        known.update(function.split(".")[-1].split("#")[0] for function in item.get("functions", []))
    rules = inputs.settings.notes
    added = [item["path"] for item in changed if item.get("status") == "A"]
    code_lines = sum(
        len(item.get("added_lines", [])) + int(item.get("removed_count", 0))
        for item in changed
        if item.get("kind") == "code"
    )
    return {
        "pull": {
            "title": str(inputs.pull.get("title") or ""),
            "body": str(inputs.pull.get("body") or ""),
            "number": inputs.pull.get("number"),
        },
        "issue": inputs.issue_text,
        "issue_number": inputs.issue_number,
        "choice": choice,
        "kinds": sorted({item.get("kind", "unknown") for item in changed}),
        "changed_lines_of_code": code_lines,
        "failures": [f for f in investigation if f.get("ai_explains")],
        "caused": [f["test"] for f in investigation if str(f.get("verdict", "")).startswith("caused")],
        "measure": measure,
        "interface": {k: interface.get(k, []) for k in ("added", "removed", "reshaped")},
        "interface_error": interface.get("error"),
        "known_names": sorted(known),
        "existing_notes": existing_notes(added, rules) if rules else [],
    }


def writing_wanted(
    evidence: dict[str, Any], size_limit: int = MAX_CHANGED_LINES_FOR_TESTS
) -> tuple[bool, str]:
    """Page 02's conditions for step 7 (the author's right to write is checked by the workflow)."""
    measure = evidence.get("measure")
    if measure is not None and measure.get("switched_off"):
        return False, "steps 6 and 7 are switched off in the settings"
    if measure is None:
        return False, "step 6 did not run, so there are no gaps to write tests for"
    if evidence["caused"]:
        return False, "a test fails because of this change: that failure comes first, and the writing waits"
    if evidence["changed_lines_of_code"] > size_limit:
        return (
            False,
            f"the pull request changes {evidence['changed_lines_of_code']} lines of code, more than {size_limit}",
        )
    if not measure.get("gaps"):
        return False, "step 6 found no gaps"
    return True, ""


def _note(inputs: JobInputs, parts: JobParts, evidence: dict[str, Any], table: list[dict[str, Any]]) -> dict:
    rules = inputs.settings.notes
    if rules is None:
        return {"status": "not run", "reason": "the project keeps no release notes"}
    kinds = set(evidence["kinds"])
    known = set(evidence["known_names"])
    facts = gather_facts(
        title=evidence["pull"]["title"],
        body=evidence["pull"]["body"],
        issue=evidence["issue"],
        interface_diff=evidence["interface"],
        table_rows=[{k: str(row.get(k, "")) for k in ("test", "before", "after")} for row in table],
    )
    if evidence["existing_notes"]:
        checks = []
        for note in evidence["existing_notes"]:
            path = inputs.new_dir / note["path"]
            text = path.read_text()[:4000] if path.is_file() else ""
            checks.append(
                check_existing_note(
                    parts.small_model, note, text, facts, rules, kinds=kinds, known_names=known
                )
            )
        return {"status": "checked existing", "checks": checks}
    # The project's own note tool runs on the OLD code's copy of its settings and template: a template
    # from the pull request would be executed here, in the job that holds the AI key.
    return write_note(
        parts.small_model,
        parts.small_model,
        facts,
        rules,
        kinds=kinds,
        known_names=known,
        project_root=inputs.old_dir,
        issue_number=evidence["issue_number"] or str(evidence["pull"]["number"] or "0"),
    )


def _guarded(action: Callable[[], Any], fallback: Callable[[str], Any]) -> Any:
    """Run one AI step; a model problem becomes a recorded "not run", never a crash of the job.

    The reason recorded is the problem alone. The step is known from where its result is kept (its own key in
    think.json), and every place that shows a reason already names its step: with the step's name in the reason
    too, the comment read "Release note: the release note: real model calls are switched off ..." (live, 30 Nov
    2026).
    """
    try:
        return action()
    except ModelError as error:
        return fallback(str(error))


def build_steps(inputs: JobInputs, parts: JobParts) -> dict[str, Callable[[dict[str, Any]], dict[str, Any]]]:
    """The five step functions the flow runs, bound to this pull request."""

    parts_on = inputs.settings.parts

    def fetch_evidence(state: dict[str, Any]) -> dict[str, Any]:
        evidence = gather_evidence(inputs)
        wanted, reason = writing_wanted(evidence, inputs.settings.limits.size_for_writing)
        evidence["writing_wanted"], evidence["tests_reason"] = wanted, reason
        if evidence["failures"] and parts_on.explanations and parts_on.failures:
            # The explanations run side by side with the writer. Their calls are few and small, and a failure is
            # the most urgent part of the comment, so their most is set aside before the writer holds its money:
            # per error group, one call for "flaky, may be new", two (a second try) for the others.
            groups = {
                (f["verdict"], failure_signature(str(f.get("failure", "")))) for f in evidence["failures"]
            }
            calls = sum(1 if verdict == FLAKY_MAY_BE_NEW else 2 for verdict, _ in groups)
            parts.budget.keep_for(
                "explain_failures", calls * float(getattr(parts.small_model, "max_budget_usd", 0.0))
            )
        gaps = len(evidence["measure"]["gaps"]) if wanted else 0
        return {"evidence": evidence, "gaps_left": gaps, "budget_left": parts.budget.left()}

    def explain_failures(state: dict[str, Any]) -> dict[str, Any]:
        evidence = state["evidence"]
        if not evidence["failures"] or not parts_on.explanations or not parts_on.failures:
            return {"explanations": []}
        explanations = _guarded(
            lambda: parts.explain(evidence),
            lambda reason: [
                {"test": f["test"], "status": "not run", "reason": reason} for f in evidence["failures"]
            ],
        )
        return {"explanations": explanations}

    def write_tests(state: dict[str, Any]) -> dict[str, Any]:
        evidence = state["evidence"]
        if not evidence["writing_wanted"]:
            return {"writing": {"status": "not needed", "reason": evidence["tests_reason"]}}
        return _guarded(
            lambda: parts.write_round(state),
            lambda reason: {"writing": {**state.get("writing", {}), "status": "not run", "reason": reason}},
        )

    def check_tests(state: dict[str, Any]) -> dict[str, Any]:
        writing = state.get("writing", {})
        if writing.get("status") in ("not needed", "not run"):
            return {"gaps_left": 0, "budget_left": parts.budget.left()}
        update = _guarded(
            lambda: parts.check_round(state),
            lambda reason: {"writing": {**writing, "status": "not run", "reason": reason}, "gaps_left": 0},
        )
        update["budget_left"] = parts.budget.left()
        return update

    def write_note_step(state: dict[str, Any]) -> dict[str, Any]:
        if not parts_on.release_note:
            return {
                "note": {
                    "status": "switched off",
                    "reason": "the release note is switched off in the settings",
                }
            }
        table = state.get("writing", {}).get("table", [])
        note = _guarded(
            lambda: _note(inputs, parts, state["evidence"], table),
            lambda reason: {"status": "not run", "reason": reason},
        )
        return {"note": note}

    def costed(
        name: str, step: Callable[[dict[str, Any]], dict[str, Any]]
    ) -> Callable[[dict[str, Any]], dict[str, Any]]:
        """The step, with every call it makes booked to its own line of the costs (receipts.ai.model.STEP)."""

        def run(state: dict[str, Any]) -> dict[str, Any]:
            token = STEP.set(name)
            try:
                return step(state)
            finally:
                STEP.reset(token)
                parts.budget.release(name)  # money set aside for this step and not used is free again

        return run

    return {
        "fetch_evidence": fetch_evidence,
        "explain_failures": costed("explain_failures", explain_failures),
        "write_tests": costed("write_tests", write_tests),
        "check_tests": costed("check_tests", check_tests),
        "write_note": costed("write_note", write_note_step),
    }


def run_ai_job(inputs: JobInputs, parts: JobParts, *, real_calls: bool) -> dict[str, Any]:
    """Run the flow once for this pull request and return the result for think.json."""
    from langgraph.checkpoint.memory import InMemorySaver  # the optional "ai" group

    from receipts.ai.flow import build_flow

    flow = build_flow(
        build_steps(inputs, parts), checkpointer=InMemorySaver(), max_rounds=inputs.settings.ai.rounds
    )
    thread = {"configurable": {"thread_id": f"pull-{inputs.pull.get('number')}"}}
    state = flow.invoke({"round": 0}, config=thread)
    evidence = state.get("evidence", {})
    return {
        "real_calls": real_calls,
        "cost_usd": round(parts.budget.spent_usd, 4),
        "cost_by_step": {
            (step or "outside the steps"): round(cost, 4) for step, cost in parts.budget.by_step.items()
        },
        "budget_usd": parts.budget.limit_usd,
        "explanations": state.get("explanations", []),
        "writing": state.get("writing", {}),
        "rounds": state.get("round", 0),
        "note": state.get("note", {}),
        "interface": evidence.get("interface", {}),
        "interface_error": evidence.get("interface_error"),
        "log": state.get("log", []),
    }

"""Step 7, "Write missing tests": the claims, the agent's rounds, the gates, the table and the patch.

WHAT this file does
    `TestWriting` gives the AI job (receipts.ai.job) its two step-7 parts:
      - `write_round(state)`: on the first round, lists what the pull request
        claims (7.1, one small AI call) and fetches the material: the change, the
        gaps, the pull request's text and the nearest existing tests with their
        shared setup, found through the test map (the RAG part of step 7). Then
        one round of the agent (7.2), through the five tools.
      - `check_round(state)`: the four gates (7.3, receipts.gates) on what the
        agent wrote, the "before and after" table with one small AI call marking
        each row "said" or "not said" (7.4), the screen for a test that fails on
        both versions (7.5), and the ready-to-apply patch (7.6).
    `BoxCandidateRunner` runs the written tests in the sealed box: on the new
    code, on the old code, with a planted bug, alone 5 times, and together with
    the chosen tests.

WHY this particular way
    - The agent writes; it decides nothing. What is kept is decided after it has
      stopped, by runs and fixed rules it does not control.
    - A small AI call can only mark a row "said" by quoting a sentence that
      really appears in the pull request's text; a quote that is not there makes
      the row "not said", and a row not said becomes a question to the author.
    - A test that fails on both versions becomes a question only after all four
      screens of page 02 (7.5), and at most one such question per pull request.

EXAMPLE
    writing = TestWriting(new_dir=Path("."), record_dir=Path("record"), small_model=sonnet, agent=agent,
                          runner=runner, stable=runner.stable, together=runner.together)
    parts = JobParts(..., write_round=writing.write_round, check_round=writing.check_round)
"""

from __future__ import annotations

import ast
import gzip
import json
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from coverage import CoverageData

from receipts.ai.agent import Agent
from receipts.ai.model import Model
from receipts.ai.note import CHECK_SCHEMA
from receipts.ai.workspace import Runner, Workspace, numbered_gaps
from receipts.box import TIMED_OUT_EXIT, single_run_args
from receipts.changes import folders_of_tests
from receipts.code_map import function_spans
from receipts.gates import Candidate, behaviour_rows, both_fail, decide, patch_for
from receipts.investigate import failures_from_report
from receipts.measure import NO_REPORT, OWN_CHECK, SECONDS_PER_BUG, clear_bytecode, outcome_of, planted_source
from receipts.record import context_to_node_id, relative_measured
from receipts.verdicts import failure_signature

# The material is bounded by what it is made of, not by numbers of Receipts' own: a pull request's or an issue's
# text by GitHub (65,536 characters at most), the changed code by step 7's own condition (at most settings
# [limits] size_for_writing changed lines), and the example tests by the change (one per changed function).

CLAIMS_SCHEMA = {
    "type": "object",
    "properties": {
        "claims": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"claim": {"type": "string"}, "sentence": {"type": "string"}},
                "required": ["claim", "sentence"],
            },
        }
    },
    "required": ["claims"],
}
ROWS_SCHEMA = {
    "type": "object",
    "properties": {
        "rows": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "row": {"type": "integer"},
                    "said": {"type": "boolean"},
                    "sentence": {"type": "string"},
                },
                "required": ["row", "said", "sentence"],
            },
        }
    },
    "required": ["rows"],
}
INSTRUCTIONS = (
    "Write pytest tests that close the gaps listed in the material. A planted bug is closed by a test that "
    "passes on the real code and fails with the bug in place. A claim is closed by a test that fails on the old "
    "code at its own check and passes on the new code. Use the existing tests in the material as the model for "
    "style, fixtures and imports; add each test to a copy of the test file it belongs with, using add_test, with "
    "one sentence saying what it pins down and the id of the gap or claim it targets. Call check after adding "
    "tests, fix or replace the ones that fail, and stop when the gaps are closed or no progress is possible."
)


def _normal(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def list_claims(model: Model, pull: dict[str, Any], issue: str, change: str) -> list[dict[str, Any]]:
    """7.1: what the pull request says it does; each claim must quote a sentence that is really there."""
    text = "\n".join([str(pull.get("title") or ""), str(pull.get("body") or ""), issue])
    inferred = not text.strip()
    material = {"pull_request.title": pull.get("title") or "", "pull_request.text": pull.get("body") or "",
                "issue": issue} if not inferred else {"change": change}  # fmt: skip
    answer = model.ask(
        # The title counts: on aiohttp's 5313 (30 Nov 2026) the title said what the change does ("Warn on naive
        # datetime passed to last_modified"), the text only "Fixes #5304", and no claim was listed.
        "List what this pull request says it does, as a short list: things that should now be true. For each, "
        "quote the words it comes from, word for word: from its title, its text or the issue it answers (the "
        "title's words count)."
        + (
            " There is no text: infer the claims from the change, and quote the changed line."
            if inferred
            else ""
        ),
        material,
        CLAIMS_SCHEMA,
    )
    source = _normal(change if inferred else text)
    claims = []
    for item in answer.get("claims", []):
        sentence = str(item.get("sentence", ""))
        if sentence.strip() and _normal(sentence) in source:
            claims.append({"claim": str(item.get("claim", ""))[:300], "sentence": sentence[:300],
                           "inferred": inferred})  # fmt: skip
    return claims


def _test_source(read_source: Callable[[str], str | None], test_id: str) -> str | None:
    """The code of one test (by its pytest id, parameters dropped)."""
    path, _, qualified = test_id.split("[")[0].partition("::")
    source = read_source(path)
    if source is None:
        return None
    wanted = qualified.replace("::", ".")
    for span in function_spans(source):
        if span.name == wanted:
            lines = source.splitlines()[span.start - 1 : span.end]
            return "\n".join(lines)
    return None


def nearest_tests(
    test_map: dict[str, Any] | None,
    changed: list[dict[str, Any]],
    read_source: Callable[[str], str | None],
) -> list[dict[str, str]]:
    """The nearest existing test of each changed function, found through the test map (an exact lookup).

    One per changed function, so the examples grow with the change and not with how many tests a busy function
    happens to have: the nearest is a test whose name mentions the function, then the shortest name. A renamed
    file is looked up under its old name, the one the map knows.
    """
    if not test_map:
        return []
    tests: list[dict[str, str]] = []
    shown: set[str] = set()
    for item in changed:
        mapped = item.get("old_path") or item["path"]
        for function in sorted(item.get("functions", [])):
            name = function.split(".")[-1].split("#")[0]
            ids = {
                test_map["tests"][i].split("[")[0]
                for i in test_map["functions"].get(f"{mapped}::{function}", [])
            }
            for test_id in sorted(ids, key=lambda t: (name not in t, len(t), t)):
                if test_id in shown:
                    break  # this function's nearest test is already among the examples
                code = _test_source(read_source, test_id)
                if code:
                    tests.append({"test": test_id, "code": code})
                    shown.add(test_id)
                    break
    return tests


def shared_setup(
    tests: list[dict[str, str]], read_source: Callable[[str], str | None]
) -> list[dict[str, str]]:
    """The fixtures those tests ask for, from the conftest.py files next to them."""
    wanted: set[str] = set()
    folders: set[str] = set()
    for test in tests:
        folders.add(test["test"].split("::")[0].rsplit("/", 1)[0])
        try:
            function = ast.parse(test["code"].strip()).body[0]
        except (SyntaxError, IndexError):
            continue
        if isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
            wanted.update(arg.arg for arg in function.args.args if arg.arg != "self")
    fixtures = []
    for folder in sorted(folders):
        source = read_source(f"{folder}/conftest.py")
        if not source:
            continue
        lines = source.splitlines()
        for span in function_spans(source):
            if span.name in wanted:
                fixtures.append({"fixture": span.name, "code": "\n".join(lines[span.start - 1 : span.end])})
    return fixtures


@dataclass
class TestWriting:
    """Step 7's two parts for the AI job, sharing one workspace across the rounds."""

    __test__ = False  # not a pytest test class, despite its name

    new_dir: Path
    record_dir: Path | None
    small_model: Model
    agent: Agent
    runner: Runner
    stable: Callable[[Candidate], list[bool]]
    together: Callable[[list[Candidate]], dict[str, bool]]
    prepare: Callable[[], None] | None = None  # sets up the box for the new and old code, when first needed
    disclosure: str = (
        ""  # page 02, 7.6: the line a project asks for when AI was used (settings [ai] disclosure)
    )
    evidence: dict[str, Any] = field(default_factory=dict)  # taken from the flow's state on the first round
    workspace: Workspace | None = None
    claims: list[dict[str, Any]] = field(default_factory=list)
    both_fail_history: dict[str, list[str]] = field(
        default_factory=dict
    )  # name -> failure signatures by round
    question_asked: bool = False
    agent_runs: list[dict[str, Any]] = field(default_factory=list)

    def _read(self, path: str) -> str | None:
        file = self.new_dir / path
        return file.read_text(errors="replace") if file.is_file() else None

    def _change_text(self) -> str:
        """The changed code, as the changed lines of each code file (from step 2)."""
        parts = []
        for item in self.evidence["choice"].get("changed_files", []):
            if item.get("kind") != "code" or not item.get("added_lines"):
                continue
            lines = (self._read(item["path"]) or "").splitlines()
            shown = [f"{n:>5}  {lines[n - 1]}" for n in item["added_lines"] if n <= len(lines)]
            parts.append(f"{item['path']} (changed lines):\n" + "\n".join(shown))
        return "\n\n".join(parts)

    def _test_map(self) -> dict[str, Any] | None:
        if self.record_dir and (self.record_dir / "test-map.json.gz").exists():
            with gzip.open(self.record_dir / "test-map.json.gz", "rt") as handle:
                return json.load(handle)
        return None

    def _material(self, feedback: str = "") -> dict[str, Any]:
        changed = self.evidence["choice"].get("changed_files", [])
        nearest = nearest_tests(self._test_map(), changed, self._read)
        material = {
            "change": self._change_text(),
            "gaps": self.workspace.list_gaps() if self.workspace else "",
            "pull_request.title": self.evidence["pull"]["title"],
            "pull_request.text": self.evidence["pull"]["body"],
            "issue": self.evidence["issue"],
            "existing_tests": nearest,
            "shared_setup": shared_setup(nearest, self._read),
        }
        if feedback:
            material["results_of_the_last_round"] = feedback
        return material

    def write_round(self, state: dict[str, Any]) -> dict[str, Any]:
        if self.workspace is None:
            self.evidence = state["evidence"]
            # The first model call comes before the box is set up: with real calls switched off (or the
            # budget spent) it stops here, and no minutes are spent installing packages for nothing.
            self.claims = list_claims(self.small_model, self.evidence["pull"], self.evidence["issue"],
                                      self._change_text())  # fmt: skip
            if self.prepare is not None:
                self.prepare()
            gaps = numbered_gaps(self.evidence["measure"]["gaps"], self.claims)
            self.workspace = Workspace(root=self.new_dir, gaps=gaps, runner=self.runner,
                                       test_folders=folders_of_tests(self._test_map()))  # fmt: skip
            feedback = ""
        else:
            self.workspace.round += 1
            feedback = state.get("writing", {}).get("feedback", "")
        written_before = set(self.workspace.candidates)
        self.agent_runs.append(self.agent.write(INSTRUCTIONS, self._material(feedback), self.workspace))
        new = [c for name, c in self.workspace.candidates.items() if name not in written_before]
        return {"tests": [{"name": c.name, "round": c.round} for c in new]}

    def _mark_rows(self, rows: list[dict[str, str]]) -> list[dict[str, Any]]:
        """7.4: one small AI call; "said" counts only with a sentence really found in the pull request's text."""
        if not rows:
            return []
        text = _normal(
            " ".join([self.evidence["pull"]["title"], self.evidence["pull"]["body"], self.evidence["issue"]])
        )
        answer = self.small_model.ask(
            # The title counts: on aiohttp's 5313 (30 Nov 2026) the title said "Warn on naive datetime passed to
            # last_modified", the text only "Fixes #5304", and asked about "the text" the model answered "not said".
            "For each row of this table of proven behaviour changes, say whether the pull request says this change "
            "is intended: in its title, in its text, or in the issue it answers. Quote the words that say so, word "
            "for word (the title's words count); quote nothing if it is not said.",
            {"rows": {str(n): row for n, row in enumerate(rows, start=1)},
             "pull_request.title": self.evidence["pull"]["title"],
             "pull_request.text": self.evidence["pull"]["body"], "issue": self.evidence["issue"]},
            ROWS_SCHEMA,
        )  # fmt: skip
        marks = {int(m.get("row", 0)): m for m in answer.get("rows", [])}
        marked = []
        for number, row in enumerate(rows, start=1):
            mark = marks.get(number, {})
            sentence = str(mark.get("sentence", ""))
            said = bool(mark.get("said")) and bool(sentence.strip()) and _normal(sentence) in text
            marked.append({**row, "said": said, "sentence": sentence[:300] if said else ""})
        return marked

    def _screen_both_fail(self, runs: dict[str, dict[str, Any]]) -> dict[str, str] | None:
        """7.5: a question only if all four screens hold, and at most one per pull request."""
        assert self.workspace is not None
        candidates = list(self.workspace.candidates.values())
        for candidate in both_fail(candidates, runs):
            signature = failure_signature(str(runs[candidate.name].get("new") or ""))
            self.both_fail_history.setdefault(candidate.name, []).append(signature)
        if self.question_asked:
            return None
        claims = {g["id"]: g for g in self.workspace.gaps if g["kind"] == "claim"}
        for name, signatures in sorted(self.both_fail_history.items()):
            candidate = self.workspace.candidates.get(name)
            if candidate is None or candidate.target not in claims:
                continue
            if len(signatures) < 2 or signatures[-1] != signatures[-2]:  # the retry still fails the same way
                continue
            verdict = self.small_model.ask(
                "Does this test check exactly this claim, and nothing more?",
                {"claim": claims[candidate.target]["claim"], "test": candidate.code},
                CHECK_SCHEMA,
            )
            if verdict.get("supported"):
                self.question_asked = True
                return {"test": name, "question": f"The pull request says: {claims[candidate.target]['claim']} "
                        "A test of this fails both before and after this change. Is it done?"}  # fmt: skip
        return None

    def check_round(self, state: dict[str, Any]) -> dict[str, Any]:
        assert self.workspace is not None
        ws = self.workspace
        ws.check()  # results for anything not yet checked
        candidates = list(ws.candidates.values())
        changed_functions = {f.split(".")[-1].split("#")[0]
                             for item in self.evidence["choice"].get("changed_files", []) for f in item.get("functions", [])}  # fmt: skip
        new_functions = {f for item in self.evidence["choice"].get("changed_files", [])
                         for f in item.get("new_functions", [])}  # fmt: skip
        runs: dict[str, dict[str, Any]] = {}
        for candidate in candidates:
            result = ws.results.get(candidate.name, {})
            runs[candidate.name] = {"new": result.get("new"), "old": result.get("old"),
                                    "caught": result.get("caught", [])}  # fmt: skip
        # Stability is the costly gate: run it only for tests that pass on the new code and could have a receipt.
        hopeful = [c for c in candidates if runs[c.name]["new"] is None and (
            outcome_of(runs[c.name]["old"]) == OWN_CHECK or runs[c.name]["caught"])]  # fmt: skip
        together = self.together(hopeful) if hopeful else {}
        for candidate in hopeful:
            runs[candidate.name]["stable"] = self.stable(candidate)
            runs[candidate.name]["together"] = together.get(candidate.name, False)
        decisions = decide(candidates, runs, changed_functions=changed_functions, new_functions=new_functions)
        kept = [c for c in candidates if decisions[c.name]["kept"]]
        dropped = [{"test": c.name, "reason": decisions[c.name].get("dropped", "")} for c in candidates
                   if not decisions[c.name]["kept"]]  # fmt: skip
        closed_by_kept = {gap for gap, test in ws.closed.items() if test in {c.name for c in kept}}
        gaps_left = sum(1 for g in ws.gaps if g["id"] not in closed_by_kept)
        rows = self._mark_rows(behaviour_rows(candidates, runs, kept_names={c.name for c in kept}))
        questions = [f"Before this change: {r['before'].rstrip('.')}. Now: {r['after'].rstrip('.')}"
                     f" (shown by {r['test']}). Intended?" for r in rows if not r["said"]]  # fmt: skip
        both = self._screen_both_fail(runs)
        if both:
            questions.append(both["question"])
        gaps_by_id = {g["id"]: g for g in ws.gaps}
        measure = self.evidence["measure"]
        planted = [p for p in measure.get("planted", []) if p.get("outcome") in ("caught", "not caught", "timed out",
                                                                                   "no test runs this line")]  # fmt: skip
        caught_before = sum(1 for p in planted if p["outcome"] in ("caught", "timed out"))
        newly = {gap_id for c in kept for gap_id in decisions[c.name].get("caught", [])}
        feedback = "\n".join(f"{d['test']}: dropped, {d['reason']}" for d in dropped) + "\n" + ws.report()
        writing = {
            "status": "ran",
            "rounds": ws.round,
            "claims": self.claims,
            "written": len(candidates),
            "kept": [
                {
                    "test": c.name,
                    "file": c.source_file,
                    "code": c.code,
                    "pins_down": c.pins_down,
                    "receipt": decisions[c.name]["receipt"],
                    "catches": [
                        _gap_place(gaps_by_id[g])
                        for g in decisions[c.name].get("caught", [])
                        if g in gaps_by_id
                    ],
                }
                for c in kept
            ],
            "dropped": dropped,
            "table": rows,
            "questions": questions,
            "patch": patch_for(kept, self._read, disclosure=self.disclosure),
            "planted": {"before": caught_before, "after": caught_before + len(newly), "total": len(planted)},
            # The changed lines no existing test ran that a kept test now runs: the comment no longer lists them
            # under "no test runs these changed lines" (30 Nov 2026: it listed them right under the tests).
            "lines_now_run": [
                {"path": g["path"], "line": g["line"]}
                for g in ws.gaps
                if g["kind"] == "no test runs this line" and g["id"] in closed_by_kept
            ],
            "agent": self.agent_runs,
            "feedback": feedback,
        }
        return {"writing": writing, "gaps_left": gaps_left}


def _gap_place(gap: dict[str, Any]) -> dict[str, Any]:
    """Where a planted bug a kept test catches sits, for the comment's guard table."""
    return {k: gap.get(k) for k in ("path", "line", "before", "after")}


@dataclass
class BoxCandidateRunner:
    """The runs step 7 needs, each in the sealed box, through the `receipts box pytest` command."""

    box_cli: list[str]
    new_dir: Path
    old_dir: Path
    chosen_targets: list[str]
    # The time limit of the run of the chosen tests together with the written ones: step 6's rule (60 s to start,
    # plus 3 times the measured time) over the chosen run's own test times; each written test adds its allowance.
    together_seconds: int = SECONDS_PER_BUG
    scratch: str = ".receipts-reruns"
    counter: int = 0
    _new_cache: dict[tuple[str, ...], tuple[dict[str, str | None], dict[str, set[tuple[str, int]]]]] = field(
        default_factory=dict
    )

    def _pytest(
        self,
        workdir: Path,
        tests: list[str],
        *,
        coverage: bool = False,
        seconds: int = SECONDS_PER_BUG,
        after_run: Callable[[], None] | None = None,
    ) -> dict[str, str | None]:
        """One box run of these tests; `after_run` is called after each box run that left a report.

        A run of several tests that leaves no report is run again one test at a time: one test stopped the
        whole run (it hung until the time limit, or broke pytest), and alone each test gets its own result.
        30 Nov 2026, aiohttp's pull request 13001: two written tests ran together, the run left no report, and
        both were dropped as "the box gave no result".
        """
        self.counter += 1
        (workdir / self.scratch).mkdir(exist_ok=True)
        report = workdir / self.scratch / f"written-{self.counter}.xml"
        report.unlink(missing_ok=True)  # an earlier report of the same name is never read as this run's
        words = single_run_args(workdir, keep_coverage=coverage)
        done = subprocess.run(
            [*self.box_cli, "pytest", "--time-limit", str(seconds), "--", *words,
             "-p", "no:cacheprovider", f"--junitxml={report}", *tests],
            cwd=workdir, check=False, capture_output=True, text=True, errors="replace",
        )  # fmt: skip
        if not report.exists():  # "no result", never a failure (receipts.measure.outcome_of)
            if len(tests) > 1:
                alone: dict[str, str | None] = {}
                for test in tests:
                    alone.update(self._pytest(workdir, [test], coverage=coverage, seconds=seconds,
                                              after_run=after_run))  # fmt: skip
                return alone
            why = (f"it did not finish within {seconds} s" if done.returncode == TIMED_OUT_EXIT
                   else (done.stderr or done.stdout)[-300:])  # fmt: skip
            return {t: f"{NO_REPORT}: {why}" for t in tests}
        if after_run is not None:
            after_run()
        failed = {f["test"].split("[")[0]: f["text"] for f in failures_from_report(report)}
        return {t: failed.get(t) for t in tests}

    @staticmethod
    def _by_name(results: dict[str, str | None]) -> dict[str, str | None]:
        return {test.split("::")[-1]: text for test, text in results.items()}

    def _run_new(self, candidates: list[Candidate]):
        key = tuple(sorted(c.node_id for c in candidates))
        if key not in self._new_cache:
            coverage_file = self.new_dir / ".coverage"
            coverage_file.unlink(missing_ok=True)
            lines: dict[str, set[tuple[str, int]]] = {}

            def collect() -> None:  # after each box run: the lines its tests ran, then the file is cleared
                if coverage_file.exists():
                    data = CoverageData(str(coverage_file))
                    data.read()
                    for path, measured in relative_measured(data, self.new_dir).items():
                        for line, contexts in data.contexts_by_lineno(measured).items():
                            for test in filter(None, map(context_to_node_id, contexts)):
                                lines.setdefault(test.split("[")[0].split("::")[-1], set()).add((path, line))
                    coverage_file.unlink(missing_ok=True)

            results = self._pytest(self.new_dir, list(key), coverage=True, after_run=collect)
            coverage_file.unlink(missing_ok=True)  # a run that left no report may still have left this file
            self._new_cache[key] = (self._by_name(results), lines)
        return self._new_cache[key]

    def on_new(self, candidates: list[Candidate]) -> dict[str, str | None]:
        return self._run_new(candidates)[0]

    def lines_run(self, candidates: list[Candidate]) -> dict[str, set[tuple[str, int]]]:
        return self._run_new(candidates)[1]

    def on_old(self, candidates: list[Candidate]) -> dict[str, str | None]:
        """The written tests, run on the old code: each copy file is the OLD version of its test file (empty if
        the file is new) plus the written tests, so a test file that imports something only the new code has
        does not stop a written test from loading on the old code. The copies are removed afterwards."""
        by_copy: dict[str, list[Candidate]] = {}
        for candidate in candidates:
            by_copy.setdefault(candidate.copy_file, []).append(candidate)
        try:
            for copy, members in by_copy.items():
                original = self.old_dir / members[0].source_file
                old_text = original.read_text() if original.is_file() else ""
                added = "".join(f"\n\n{c.code}" for c in sorted(members, key=lambda c: c.name))
                (self.old_dir / copy).parent.mkdir(parents=True, exist_ok=True)
                (self.old_dir / copy).write_text(old_text.rstrip("\n") + "\n" + added)
            return self._by_name(self._pytest(self.old_dir, [c.node_id for c in candidates]))
        finally:
            for copy in by_copy:
                (self.old_dir / copy).unlink(missing_ok=True)

    def catches(self, candidates: list[Candidate], gap: dict[str, Any]) -> set[str]:
        """The candidates that fail with this planted bug in place (the bug is always taken out again)."""
        file = self.new_dir / gap["path"]
        original = file.read_text()
        mutated = planted_source(original, gap["operator"], gap["occurrence"])
        if mutated is None:
            return set()
        try:
            file.write_text(mutated)
            clear_bytecode(file)
            results = self._pytest(self.new_dir, [c.node_id for c in candidates])
        finally:
            file.write_text(original)
            clear_bytecode(file)
        return {name for name, text in self._by_name(results).items() if text is not None}

    def stable(self, candidate: Candidate) -> list[bool]:
        """Five fresh runs, alone (each one a new container)."""
        return [self._pytest(self.new_dir, [candidate.node_id])[candidate.node_id] is None for _ in range(5)]

    def together(self, candidates: list[Candidate]) -> dict[str, bool]:
        """One run of the chosen tests and the candidates together."""
        seconds = self.together_seconds + SECONDS_PER_BUG * len(candidates)
        results = self._pytest(
            self.new_dir, [*self.chosen_targets, *(c.node_id for c in candidates)], seconds=seconds
        )
        return {c.name: results.get(c.node_id) is None for c in candidates}

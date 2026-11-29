"""Step 5.4, "Write the explanation, and test it by running": the AI words the cause; two calls test it.

WHAT this file does
    For each failure whose verdict allows an explanation (receipts.verdicts):
      1. `evidence_items(...)`: a numbered list of the evidence (the RAG part of
         5.4): the error; where the test stopped; the changed lines it ran; its
         result on the old code; the rerun counts; the test's own code; the
         exact edit of 5.3.
      2. The AI returns, in a fixed form: the cause in at most two sentences,
         one suspect file and line, the numbers of the evidence it relied on,
         whether the code or the test looks like the thing to change, and two
         short calls to the changed code, each with the result it expects on
         the old and on the new code.
      3. First check, fixed: every cited number exists, and the suspect line is
         one of the changed lines (for the test-order kind: a line of the
         earlier test that leaves something behind). Otherwise the sentence is
         dropped and the evidence is shown without it.
      4. Second check, by running: the pair is accepted only if the first call
         ("trigger") predicts a difference between old and new and the second
         ("control") predicts none, the trigger is not simply a copy of the
         failing test, and the trigger really runs the edited lines (measured).
         Then both calls run on both versions, in the sealed box. All four
         results as predicted: "supported". Otherwise one more try with the real
         results in front of the AI; still wrong: "not supported".
    For "flaky, may be new" the AI writes one cautious sentence with the counts,
    and no calls are run (an intermittent failure cannot be predicted).

WHY it exists
    An AI explanation can sound right and be wrong (26.3% of one published
    tool's explanations contained a wrong statement). Two calls that must come
    out as predicted catch a vague or wrong cause: "the new code is broken"
    predicts a difference everywhere, so the control call catches it.

WHY this particular way
    - The verdict is fixed by runs BEFORE the AI writes anything; the AI only
      words it, so it cannot blame the newest change by habit.
    - The calls run only in the sealed box: no network, no secrets. Their output
      is what they print; an exception counts as "raises <its type>".
    - The word is "supported", never "proven": two calls support a stated cause.
    - Edits that only run when a file is first loaded, or that only add a
      brand-new function, cannot be tested this way: "no check possible".

EXAMPLE (page 02's imagined case)
    trigger: setting last_modified to a naive datetime -> old "ok", new "raises ValueError"
    control: setting it to an aware datetime            -> old "ok", new "ok"
    -> "supported"
"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from receipts.ai.model import Model
from receipts.code_map import MODULE, enclosing_function, function_spans
from receipts.verdicts import CAUSED_TEST_ORDER, FLAKY_MAY_BE_NEW, failure_signature

PROBE = {
    "type": "object",
    "properties": {"code": {"type": "string"}, "old": {"type": "string"}, "new": {"type": "string"}},
    "required": ["code", "old", "new"],
}
EXPLAIN_SCHEMA = {
    "type": "object",
    "properties": {
        "cause": {"type": "string"},
        "suspect_file": {"type": "string"},
        "suspect_line": {"type": "integer"},
        "evidence": {"type": "array", "items": {"type": "integer"}},
        "fix": {"type": "string", "enum": ["code", "test"]},
        "trigger": PROBE,
        "control": PROBE,
    },
    "required": ["cause", "suspect_file", "suspect_line", "evidence", "fix", "trigger", "control"],
}
CAUTIOUS_SCHEMA = {
    "type": "object",
    "properties": {"cause": {"type": "string"}, "evidence": {"type": "array", "items": {"type": "integer"}}},
    "required": ["cause", "evidence"],
}
INSTRUCTIONS = (
    "A test failed, and runs have already shown that this pull request caused it. Using only the numbered "
    "evidence, state the cause in at most two sentences, name one suspect file and line, list the numbers of the "
    "evidence you relied on, and say whether the code or the test looks like the thing to change. Then give two "
    "short Python programs that use the changed code and print one line each: a 'trigger', whose printed result "
    "must differ between the old code and the new code if your cause is right, and a 'control', whose printed "
    "result must be the same on both. For each, give the exact line you expect it to print on the old code and on "
    "the new code; an exception prints as 'raises <ExceptionType>'. The trigger must not simply repeat the "
    "failing test. Programs run with no network and no files, within 60 seconds."
)
_PLACE = re.compile(r"^\s*([\w./-]+\.py):(\d+)")

# ProbeRun: run a program on one version of the code; returns (printed output, {path: lines run} or None).
ProbeRun = Callable[[str, bool], tuple[str, dict[str, list[int]] | None]]


def _where_it_stopped(text: str) -> str:
    places = [f"{m.group(1)}:{m.group(2)}" for m in map(_PLACE.match, text.splitlines()) if m]
    return places[-1] if places else "not shown in the error text"


def evidence_items(
    failure: dict[str, Any], test_code: str, lines_ran: list[str], exact_edit: dict[str, Any] | None
) -> list[str]:
    """The numbered evidence (item 1 is number 1)."""
    evidence = failure.get("evidence", {})
    new, old = evidence.get("new_reruns_passed", []), evidence.get("old_runs_passed", [])
    edits = (exact_edit or {}).get("edits", [])
    edit_text = (
        "; ".join(
            f"{e['path']} lines {e['new_lines'][0]}-{e['new_lines'][1]}: {e['before'].strip()[:300]!r} became "
            f"{e['after'].strip()[:300]!r}"
            for e in edits
        )
        or f"not narrowed down ({(exact_edit or {}).get('status', 'not run')})"
    )
    if failure.get("polluter"):
        edit_text += f"; the earlier test that leaves something behind: {failure['polluter']}"
    return [
        f"The error: {str(failure.get('failure', '')).strip()[:1500]}",
        f"Where the test stopped: {_where_it_stopped(str(failure.get('failure', '')))}",
        "The changed lines this test ran: " + ("; ".join(lines_ran[:30]) or "none recorded"),
        f"Its result on the old code: passed {sum(map(bool, old))} of {len(old)} runs",
        f"The reruns on the new code: passed {sum(map(bool, new))} of {len(new)}",
        f"The test's own code:\n{test_code[:4000]}",
        f"The exact edit: {edit_text}",
    ]


def allowed_lines(
    failure: dict[str, Any], changed: list[dict[str, Any]], polluter_lines: set[tuple[str, int]]
) -> set[tuple[str, int]]:
    """Where the suspect line may be: the exact edit's lines, else every changed line; the polluter for order."""
    if failure.get("verdict") == CAUSED_TEST_ORDER and polluter_lines:
        return polluter_lines
    edits = (failure.get("exact_edit") or {}).get("edits", [])
    if edits:
        found = set()
        for edit in edits:
            first, last = edit["new_lines"]
            found.update((edit["path"], n) for n in range(max(1, first - 1), max(first, last) + 1))
        return found
    return {
        (item["path"], n)
        for item in changed
        if item.get("kind") == "code"
        for n in item.get("added_lines", [])
    }


def fixed_problems(answer: dict[str, Any], count: int, allowed: set[tuple[str, int]]) -> list[str]:
    problems = []
    cited = answer.get("evidence", [])
    if not cited or any(not isinstance(n, int) or not 1 <= n <= count for n in cited):
        problems.append("it cites evidence that does not exist")
    if (str(answer.get("suspect_file", "")), answer.get("suspect_line")) not in allowed:
        problems.append("its suspect line is not one of the changed lines")
    if len(re.findall(r"[.!?](\s|$)", str(answer.get("cause", "")).strip())) > 2:
        problems.append("its cause is longer than two sentences")
    return problems


def _statements(code: str) -> set[str]:
    return {
        re.sub(r"\s+", "", line)
        for line in code.splitlines()
        if line.strip() and not line.strip().startswith("#")
    }


def pair_problems(answer: dict[str, Any], test_code: str, trigger_lines: dict[str, list[int]] | None,
                  edited: set[tuple[str, int]]) -> list[str]:  # fmt: skip
    """The three conditions for accepting the two calls, before their results are compared."""
    trigger, control = answer["trigger"], answer["control"]
    problems = []
    if _norm(trigger["old"]) == _norm(trigger["new"]):
        problems.append("the trigger does not predict a difference between the old and the new code")
    if _norm(control["old"]) != _norm(control["new"]):
        problems.append("the control predicts a difference")
    statements = _statements(trigger["code"])
    if statements and statements <= _statements(test_code):
        problems.append("the trigger is a copy of what the failing test already does")
    ran = {(path, line) for path, lines in (trigger_lines or {}).items() for line in lines}
    if not ran & edited:
        problems.append("the trigger does not run the edited lines")
    return problems


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", str(text)).strip()


def probe_possible(
    edits: list[dict[str, Any]], read_source: Callable[[str], str | None], new_functions: set[str]
) -> bool:
    """False when every edited line only runs at load time, or sits in a brand-new function."""
    for edit in edits:
        source = read_source(edit["path"]) or ""
        spans = function_spans(source) if source else []
        for line in range(edit["new_lines"][0], max(edit["new_lines"]) + 1):
            name = enclosing_function(spans, line)
            if name != MODULE and name not in new_functions:
                return True
    return False


@dataclass
class Explainer:
    """Step 5.4 for the AI job: words from the model, checks from fixed rules and runs."""

    model: Model
    probe: ProbeRun  # (program, on_new_code) -> (printed line, lines run on the new code)
    read_source: Callable[[str], str | None]
    lines_ran: Callable[[str], list[str]]  # test -> "path:line: code" of changed lines it ran
    test_code: Callable[[str], str]
    prepare: Callable[[], None] | None = None

    def _run_probe(self, code: str, on_new: bool) -> tuple[str, dict[str, list[int]] | None]:
        """Set up the box on the first call that needs it (never before a model has answered), then run."""
        if self.prepare is not None:
            self.prepare()
            self.prepare = None
        return self.probe(code, on_new)

    def explain(self, evidence: dict[str, Any]) -> list[dict[str, Any]]:
        changed = evidence["choice"].get("changed_files", [])
        new_functions = {f for item in changed for f in item.get("new_functions", [])}
        explanations, done = [], {}
        for failure in evidence["failures"]:
            # One cause appears once (page 02, 5.5): failures with the same verdict and error share one explanation.
            key = (failure["verdict"], failure_signature(str(failure.get("failure", ""))))
            if key in done:
                explanations.append({"test": failure["test"], "status": "same as", "same_as": done[key]})
                continue
            done[key] = failure["test"]
            explanations.append(self._one(failure, changed, new_functions))
        return explanations

    def _one(self, failure: dict[str, Any], changed: list[dict[str, Any]], new_functions: set[str]) -> dict:
        test = failure["test"]
        code = self.test_code(test)
        items = evidence_items(failure, code, self.lines_ran(test), failure.get("exact_edit"))
        material = {
            "evidence": {str(n): item for n, item in enumerate(items, start=1)},
            "verdict": failure["verdict"],
        }
        if failure["verdict"] == FLAKY_MAY_BE_NEW:
            answer = self.model.ask(
                "This test failed, then passed at least once when run again; it runs changed lines and has no "
                "earlier record. Say cautiously, in one sentence with the counts, what may be going on, citing the "
                "evidence numbers. Do not claim a cause.", material, CAUTIOUS_SCHEMA)  # fmt: skip
            if any(not isinstance(n, int) or not 1 <= n <= len(items) for n in answer.get("evidence", [])):
                return {"test": test, "status": "dropped", "reason": "it cites evidence that does not exist"}
            return {"test": test, "status": "cautious", "cause": str(answer.get("cause", ""))[:400],
                    "evidence": answer.get("evidence", [])}  # fmt: skip

        polluter_lines: set[tuple[str, int]] = set()
        if failure.get("polluter"):
            path, _, name = failure["polluter"].split("[")[0].partition("::")
            for span in function_spans(self.read_source(path) or ""):
                if span.name == name.replace("::", "."):
                    polluter_lines = {(path, n) for n in range(span.start, span.end + 1)}
        allowed = allowed_lines(failure, changed, polluter_lines)
        edits = (failure.get("exact_edit") or {}).get("edits", [])
        edited = {
            (e["path"], n) for e in edits for n in range(e["new_lines"][0], max(e["new_lines"]) + 1)
        } or allowed
        feedback = ""
        for attempt in (1, 2):
            ask_material = {**material, **({"results_of_your_last_calls": feedback} if feedback else {})}
            answer = self.model.ask(INSTRUCTIONS, ask_material, EXPLAIN_SCHEMA)
            problems = fixed_problems(answer, len(items), allowed)
            result = {"test": test, "cause": str(answer.get("cause", ""))[:600],
                      "suspect": f"{answer.get('suspect_file')}:{answer.get('suspect_line')}",
                      "evidence": answer.get("evidence", []), "fix": answer.get("fix"), "attempts": attempt}  # fmt: skip
            if problems:
                return {"test": test, "status": "dropped", "reason": "; ".join(problems)}
            if failure["verdict"] == CAUSED_TEST_ORDER or not probe_possible(
                edits, self.read_source, new_functions
            ):
                return {**result, "status": "no probe possible"}
            trigger_new, trigger_lines = self._run_probe(answer["trigger"]["code"], True)
            pair = pair_problems(answer, code, trigger_lines, edited)
            if pair:
                feedback = "the pair was not accepted: " + "; ".join(pair)
                if attempt == 2:
                    return {**result, "status": "not supported", "reason": feedback}
                continue
            actual = {
                "trigger": {"old": self._run_probe(answer["trigger"]["code"], False)[0], "new": trigger_new},
                "control": {"old": self._run_probe(answer["control"]["code"], False)[0],
                            "new": self._run_probe(answer["control"]["code"], True)[0]},
            }  # fmt: skip
            result["calls"] = {name: {"code": answer[name]["code"][:1500], "expected": {k: answer[name][k] for k in
                               ("old", "new")}, "actual": actual[name]} for name in ("trigger", "control")}  # fmt: skip
            if all(
                _norm(answer[name][side]) == _norm(actual[name][side])
                for name in actual
                for side in ("old", "new")
            ):
                return {**result, "status": "supported"}
            feedback = json.dumps({"your_calls": {"trigger": answer["trigger"], "control": answer["control"]},
                                   "real_results": actual})[:3000]  # fmt: skip
        return {**result, "status": "not supported"}


HARNESS = '''"""Receipts' harness for one call of step 5.4: run it, print nothing else, record the lines it ran."""
import contextlib, io, json, os, sys

probe_file, result_file, measure = sys.argv[1], sys.argv[2], sys.argv[3] == "measure"
code = open(probe_file).read()
buffer = io.StringIO()
cov = None
if measure:
    import coverage
    cov = coverage.Coverage(data_file=None, config_file=False)
    cov.start()
try:
    with contextlib.redirect_stdout(buffer):
        exec(compile(code, "probe", "exec"), {"__name__": "__probe__"})
except BaseException as error:
    buffer.write(f"raises {type(error).__name__}")
finally:
    if cov is not None:
        cov.stop()
lines = {}
if cov is not None:
    data = cov.get_data()
    for name in data.measured_files():
        relative = os.path.relpath(name)
        if not relative.startswith(".."):
            lines[relative] = sorted(data.lines(name) or [])
with open(result_file, "w") as handle:
    json.dump({"output": buffer.getvalue().strip()[-2000:], "lines": lines}, handle)
'''


@dataclass
class BoxProbe:
    """Runs one call of 5.4 in the sealed box, on the new or the old code."""

    box_cli: list[str]
    new_dir: Path
    old_dir: Path
    scratch: str = ".receipts-reruns"
    counter: int = 0

    def __call__(self, code: str, on_new: bool) -> tuple[str, dict[str, list[int]] | None]:
        self.counter += 1
        workdir = self.new_dir if on_new else self.old_dir
        folder = workdir / self.scratch
        folder.mkdir(exist_ok=True)
        (folder / "probe_harness.py").write_text(HARNESS)
        probe = folder / f"probe-{self.counter}.py"
        result = folder / f"probe-{self.counter}.json"
        result.unlink(missing_ok=True)  # an earlier result of the same name is never read as this call's
        probe.write_text(code)
        subprocess.run(
            [*self.box_cli, "python", str(folder / "probe_harness.py"), str(probe), str(result),
             "measure" if on_new else "plain"],
            cwd=workdir, check=False, capture_output=True, text=True, errors="replace",
        )  # fmt: skip
        if not result.exists():
            return "the call did not finish", None
        data = json.loads(result.read_text())
        return str(data.get("output", "")), data.get("lines") if on_new else None

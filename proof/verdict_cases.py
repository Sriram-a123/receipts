"""The failures with a known cause, for scoring step 5's verdicts (page 02's proof, "The groups of cases").

WHAT this script does
    cases  builds proof/data/verdict-cases.json:
             - REAL cases from aiohttp's own CI (proof/collect_failed_runs.py):
               a test that failed on code that passed in another run. Its true
               verdict is "flaky", or "machine problem" when its error names
               one (aiohttp's logs show pytest-timeout's "Timeout (>120.0s)");
               never "caused".
             - MADE cases, each labelled as made, built on a scored pull request:
               "caused"           one planted bug that an existing test catches,
                                  added to the pull request's change
               "already failing"  the test that caught that bug is made to fail
                                  on the main code itself, so the pull request
                                  inherits the failure
               "environment"      the test is made to raise MemoryError on the
                                  main code itself (old and new both show it)
               "caused"           the same, but only with the pull request's
                                  change: a machine problem the old code does
                                  not have is the change's fault
               "caused: test order"  the pull request adds two tests: the first
                                  leaves a mark behind, the second fails if it
                                  finds that mark; each passes alone
    run    replays one case on the copy (through proof/replay.run_on_copy):
             the main code as of the case's commit, and a pull request with the
             case's change; real cases add only a comment line to the failing
             test's file, so the test is chosen and nothing else changes.
    score  compares Receipts' verdicts with the true ones: a table of true
           against given verdicts, the cases that did not reproduce, and the
           count that must be zero: flaky failures blamed on the author.

WHY it exists
    "Is the verdict right?" can only be answered on failures whose cause is
    known. Real ones are used where they exist; made ones are labelled as made.

WHY this particular way
    - A real flaky failure may not fail again when replayed; such a case is
      reported as "did not reproduce", never dropped silently or relabelled.
    - The made bugs come from cosmic-ray (the same rule-based tool as step 6),
      never from the AI.

EXAMPLE
    uv run python proof/verdict_cases.py cases --ci ~/code/receipts-data/aiohttp-ci
    uv run python proof/verdict_cases.py score
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

HERE = Path(__file__).parent
CASES = HERE / "data" / "verdict-cases.json"
RESULTS = HERE / "results"
FLAKY = {"flaky, known", "flaky, not linked", "flaky, may be new"}
CAUSED = {"caused", "caused: cannot start", "caused: test order"}
_TIMESTAMP = re.compile(r"^\S+Z\s")  # GitHub's timestamp at the start of every log line
_COLOUR = re.compile(r"\x1b\[[0-9;]*m")  # pytest colours FAILED and the test's name in CI logs
_SUMMARY = re.compile(r"^FAILED (tests/\S.*?::.+?)(?: - (.*))?$")  # "FAILED tests/x.py::test - Error: ..."
_PROGRESS = re.compile(
    r"^\[gw\d+\]\s*\[\s*\d+%\]\s*FAILED (tests/\S.*?::.+?)\s*$"
)  # "[gw2] [ 27%] FAILED ..."

ORDER_TESTS = """

_RECEIPTS_MARK: list[str] = []


def test_receipts_case_leaves_a_mark():
    _RECEIPTS_MARK.append("left behind")
    assert _RECEIPTS_MARK


def test_receipts_case_expects_no_mark():
    assert not _RECEIPTS_MARK, "an earlier test left a mark behind"
"""


def failed_tests_in_log(log: str) -> dict[str, str]:
    """The tests a CI job's log names as FAILED, each with its error (from pytest's summary line, if any).

    GitHub puts a timestamp before every line and pytest colours the words, so
    both are removed first; test names may contain spaces inside their
    parameters ("[idna fully-qualified domain name]").
    """
    found: dict[str, str] = {}
    for raw in log.splitlines():
        line = _COLOUR.sub("", _TIMESTAMP.sub("", raw)).strip()
        summary = _SUMMARY.match(line)
        if summary:
            found[summary.group(1).strip()] = (summary.group(2) or "").strip()
            continue
        progress = _PROGRESS.match(line)
        if progress:
            found.setdefault(progress.group(1).strip(), "")
    return found


def real_cases(ci: Path) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """Real failures from aiohttp's CI whose cause is known: the same code passed in another run.

    A failure on code that also passed elsewhere is never the code's fault: its
    true verdict is "flaky", or "machine problem" when the error shows one of the
    box's machine problems by an exact signal (receipts.verdicts.environment_problem:
    a MemoryError, a full disk's error number). aiohttp's own per-test limit
    (pytest-timeout) is not one of them: such a failure, passing elsewhere, is
    flaky. A failure on code that never passed is left out, because its cause is
    not known. Returns the cases and the counts.
    """
    from receipts.verdicts import environment_problem

    passed = set()
    for line in (ci / "runs.jsonl").read_text().splitlines() if (ci / "runs.jsonl").exists() else []:
        run = json.loads(line)
        if run.get("conclusion") == "success":
            passed.add(run.get("head_sha"))
    cases: list[dict[str, Any]] = []
    counts = {"failed_runs_with_logs": 0, "left_out_cause_unknown": 0}
    for summary_file in sorted(ci.glob("*/summary.json")):
        summary = json.loads(summary_file.read_text())
        folder = summary_file.parent
        logs = sorted(folder.glob("attempt-*-job-*.log"))
        if not logs:
            continue
        counts["failed_runs_with_logs"] += 1
        commit = summary.get("head_sha")
        if summary.get("kind") != "intermittent" and commit not in passed:
            counts["left_out_cause_unknown"] += 1
            continue
        for log in logs:
            for test, error in failed_tests_in_log(log.read_text(errors="replace")).items():
                problem = environment_problem(error)
                cases.append({"id": f"real-{folder.name}-{len(cases)}", "kind": "real",
                              "truth": "machine problem" if problem else "flaky", "commit": commit, "test": test,
                              "error": error[:300],
                              "source": f"aiohttp CI run {folder.name}; the same code passed in another run"})  # fmt: skip
    return cases, counts


def made_cases(pull: int, measure: dict[str, Any], base: str) -> list[dict[str, Any]]:
    """Made cases on one scored pull request, from its step 6 results (planted bugs that a test catches)."""
    caught = [p for p in measure.get("planted", []) if p.get("outcome") == "caught" and p.get("caught_by")]
    cases = []
    if caught:
        bug = caught[0]
        common = {"pull": pull, "bug": {k: bug[k] for k in ("path", "line", "operator", "occurrence")},
                  "test": bug["caught_by"][0], "kind": "made"}  # fmt: skip
        cases.append({**common, "id": f"made-{pull}-caused", "truth": "caused", "where": "pull request"})
        cases.append({**common, "id": f"made-{pull}-already", "truth": "already failing", "where": "main code",
                      "commit": base})  # fmt: skip
        # Machine problems: out of memory on the old AND the new code is the environment; the same problem only
        # with the change is the change's fault (page 02: a named problem counts only if the old code has it too).
        cases.append({**common, "id": f"made-{pull}-machine", "truth": "environment", "where": "main code",
                      "break_with": "MemoryError"})  # fmt: skip
        cases.append({**common, "id": f"made-{pull}-machine-new-only", "truth": "caused", "where": "pull request",
                      "break_with": "MemoryError"})  # fmt: skip
    cases.append({"id": f"made-{pull}-order", "kind": "made", "pull": pull, "truth": "caused: test order",
                  "test": "tests/test_receipts_case_order.py::test_receipts_case_expects_no_mark",
                  "adds_file": {"tests/test_receipts_case_order.py": ORDER_TESTS.lstrip("\n")}})  # fmt: skip
    return cases


def break_test(source: str, test_id: str, error: str = "AssertionError") -> str:
    """The test file with one test made to raise `error` at its very first line (a made case)."""
    import ast

    name = test_id.split("[")[0].split("::")[-1]
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            first = node.body[0]
            lines = source.splitlines(keepends=True)
            raise_line = f'{" " * first.col_offset}raise {error}("Receipts proof: a made case")\n'
            lines.insert(first.lineno - 1, raise_line)
            return "".join(lines)
    raise ValueError(f"{name} is not in the file")


def run_case(case: dict[str, Any], *, copy: Path, upstream: Path, repo: str, go: bool) -> int:
    """Replay one case on the copy; the run's files land in proof/results/case-<id>/."""
    from replay import RESULTS as REPLAYS
    from replay import file_in_tree, overlay_tree, run_on_copy, with_files

    from receipts.measure import planted_source

    if case["kind"] == "real":
        base, changes, merge = case["commit"], None, None
    else:
        replay_info = json.loads((REPLAYS / f"{case['pull']}-hidden" / "replay.json").read_text())
        base, merge = replay_info["base"], replay_info["merge"]
        changes = [tuple(c) for c in replay_info["applied"]]
    print(json.dumps({"case": case["id"], "truth": case["truth"], "base": base}, indent=1))
    if not go:
        print("(plan only: add --go to replay it)")
        return 0
    from replay import _git

    _git(copy, "fetch", "--quiet", str(upstream), *(x for x in (base, merge) if x))

    def head_tree() -> str:
        tree = overlay_tree(copy, base, changes, merge)
        if case["kind"] == "real":
            path = case["test"].split("::")[0]
            text = file_in_tree(copy, tree, path) + f"\n# Receipts proof: verdict case {case['id']}\n"
            return with_files(copy, tree, {path: text})
        if case.get("adds_file"):
            return with_files(copy, tree, case["adds_file"])
        bug = case["bug"]
        planted = planted_source(file_in_tree(copy, tree, bug["path"]), bug["operator"], bug["occurrence"])
        return with_files(copy, tree, {bug["path"]: planted}) if planted else tree

    title = f"Receipts proof, verdict case {case['id']}"
    text = f"A made case for scoring Receipts' verdicts ({case['truth']})." if case["kind"] == "made" else (
        f"A real case for scoring Receipts' verdicts: {case['source']}.")  # fmt: skip
    base_files = None
    make_head = head_tree
    error = case.get("break_with", "AssertionError")
    path = case["test"].split("::")[0]
    if case.get("where") == "main code":
        # Made to fail on the main code itself, so the old and the new code both fail it
        # ("already failing"; or, with MemoryError, "environment").
        broken = break_test(
            file_in_tree(copy, overlay_tree(copy, base, None, None), path), case["test"], error
        )
        base_files = {path: broken}

        def make_head() -> str:  # the pull request's change, on top of the broken main code
            return with_files(copy, overlay_tree(copy, base, changes, merge), base_files)

    elif case.get("break_with"):  # made to fail only with the pull request's change

        def make_head() -> str:
            tree = overlay_tree(copy, base, changes, merge)
            return with_files(
                copy, tree, {path: break_test(file_in_tree(copy, tree, path), case["test"], error)}
            )

    done = run_on_copy(copy=copy, repo=repo, base=base, head_tree=make_head, title=title, text=text,
                       out=REPLAYS / f"case-{case['id']}", branch=f"case-{case['id']}",
                       base_files=base_files)  # fmt: skip
    print(json.dumps(done, indent=1))
    return 0


def agrees(truth: str, given: str) -> bool:
    if truth == "flaky":
        return given in FLAKY
    if truth == "machine problem":  # a real one is either seen again on the old code, or does not come back
        return given == "environment" or given in FLAKY
    return given == truth


def score(cases: list[dict[str, Any]], results: Path = RESULTS) -> dict[str, Any]:
    table: dict[str, dict[str, int]] = {}
    not_reproduced, wrong, blamed = [], [], []
    for case in cases:
        investigation = results / f"case-{case['id']}" / "receipts-run" / "investigation.json"
        failures = json.loads(investigation.read_text()).get("failures", []) if investigation.exists() else []
        given = next(
            (f["verdict"] for f in failures if f["test"].split("[")[0] == case["test"].split("[")[0]), None
        )
        if given is None:
            not_reproduced.append(case["id"])
            continue
        table.setdefault(case["truth"], {}).setdefault(given, 0)
        table[case["truth"]][given] += 1
        if not agrees(case["truth"], given):
            wrong.append({"case": case["id"], "truth": case["truth"], "given": given})
        if case["truth"] == "flaky" and given in CAUSED:
            blamed.append(case["id"])
    return {"table": table, "wrong": wrong, "did_not_reproduce": not_reproduced,
            "flaky_blamed_on_author": blamed, "pass_mark_met": not blamed}  # fmt: skip


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("cases")
    build.add_argument(
        "--ci", type=Path, required=True, help="the folder proof/collect_failed_runs.py filled"
    )
    build.add_argument(
        "--made-from", type=Path, default=RESULTS, help="hidden replays whose step 6 gives bugs"
    )
    commands.add_parser("score")
    one = commands.add_parser("run")
    one.add_argument("--case", required=True)
    one.add_argument("--upstream", type=Path, required=True, help="a local clone of aiohttp (read only)")
    one.add_argument("--copy", type=Path, required=True, help="a local clone of the copy")
    one.add_argument("--repo", required=True, help="the copy on GitHub, owner/name")
    one.add_argument("--go", action="store_true", help="really push, open and close; without it, plan only")
    args = parser.parse_args(argv)
    if args.command == "run":
        sys.path.insert(0, str(HERE))
        cases = {c["id"]: c for c in json.loads(CASES.read_text())}
        return run_case(cases[args.case], copy=args.copy, upstream=args.upstream, repo=args.repo, go=args.go)
    if args.command == "cases":
        cases, counts = real_cases(args.ci)
        print(
            f"aiohttp CI: {counts['failed_runs_with_logs']} failed runs with logs; "
            f"{counts['left_out_cause_unknown']} left out (the same code never passed, so the cause is unknown)"
        )
        split = json.loads((HERE / "data" / "split.json").read_text())
        for pull in split["groups"]["scored_ai"]:
            replay = args.made_from / f"{pull}-hidden"
            measure_file = replay / "receipts-run" / "measure.json"
            if measure_file.exists():
                base = json.loads((replay / "replay.json").read_text())["base"]
                cases += made_cases(pull, json.loads(measure_file.read_text()), base)
        CASES.write_text(json.dumps(cases, indent=1) + "\n")
        print(
            f"{sum(c['kind'] == 'real' for c in cases)} real cases, {sum(c['kind'] == 'made' for c in cases)} made"
        )
        return 0
    result = score(json.loads(CASES.read_text()) if CASES.exists() else [])
    print(json.dumps(result, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())

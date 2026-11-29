"""Page 02's "200 planted bugs": does the test map tie every bug to a test that catches it?

WHAT this script does
    Runs inside a GitHub job on the copy of aiohttp (proof workflow
    receipts-proof-planted.yml), after a full run with per-test recording:
      1. picks 200 small bugs with cosmic-ray across the package, one per line,
         only on lines the full run executed, with a fixed seed;
      2. for each, asks step 3 which tests it would choose if that one line had
         changed (the function's tests from the map, or the file rule for a line
         outside every function), and compares them with every test that ran
         that line in the full run: a test that ran the line but would not be
         chosen is a hole in the map ("static" check, no run needed);
      3. plants the bug and runs every test that ran its line, in the box: a
         test that catches it but would not have been chosen is a miss.
    It writes planted-200.json: the counts, every hole and every miss by name.

WHY it exists
    Page 02 says the map works per function, and that this "is not left to
    belief": the proof plants 200 bugs across the project and checks that the
    map ties every one of them to a test that catches it.

WHY this particular way
    - A test that never runs a line cannot notice a bug planted in it, so the
      tests that ran the line in the full run are exactly the ones that could
      catch it; comparing them with step 3's choice needs no extra full runs.
    - The bugs come from the same rule-based tool as step 6, never from the AI;
      the pick is seeded, so anyone gets the same 200.

EXAMPLE (inside the proof workflow)
    python proof/planted_200.py --root . --record record --coverage .coverage --junit junit.xml \
        --out planted-200.json --go
"""

from __future__ import annotations

import argparse
import gzip
import json
import random
import sys
from pathlib import Path
from typing import Any

from coverage import CoverageData

from receipts.changes import CODE, ChangedFile, Changes
from receipts.choose import choose_tests, import_root
from receipts.code_map import MODULE, enclosing_function, function_spans
from receipts.measure import candidate_edits, planted_source
from receipts.record import context_to_node_id, relative_measured

SEED = "receipts-proof-200"
COUNT = 200


def lines_run(coverage_file: Path, root: Path, package_prefix: str) -> dict[tuple[str, int], set[str]]:
    """Every executed line of the package, with the tests that ran it in the full run."""
    data = CoverageData(str(coverage_file))
    data.read()
    found: dict[tuple[str, int], set[str]] = {}
    for path, measured in relative_measured(data, root).items():
        if not (path.startswith(package_prefix) and path.endswith(".py")):
            continue
        for line, contexts in data.contexts_by_lineno(measured).items():
            tests = {t for t in map(context_to_node_id, contexts) if t}
            if tests:
                found[(path, line)] = tests
    return found


def pick(root: Path, executed: dict[tuple[str, int], set[str]], count: int = COUNT) -> list[dict[str, Any]]:
    """One cosmic-ray edit per line, on executed lines only, `count` in all, the same every time."""
    by_file: dict[str, set[int]] = {}
    for path, line in executed:
        by_file.setdefault(path, set()).add(line)
    options = []
    for path in sorted(by_file):
        if not (
            root / path
        ).is_file():  # measured but not in this checkout (generated code): nothing to plant
            continue
        seen = set()
        for operator, occurrence, line in candidate_edits((root / path).read_text(), by_file[path]):
            if line not in seen:  # the first edit cosmic-ray offers on each line
                seen.add(line)
                options.append({"path": path, "line": line, "operator": operator, "occurrence": occurrence})
    return sorted(
        random.Random(SEED).sample(options, min(count, len(options))), key=lambda b: (b["path"], b["line"])
    )


def chosen_for(
    bug: dict[str, Any], root: Path, test_map: dict[str, Any], sources: dict[str, str]
) -> set[str]:
    """The tests step 3 would choose if only this bug's line had changed (the always-run groups left out)."""
    function = enclosing_function(function_spans((root / bug["path"]).read_text()), bug["line"])
    changed = ChangedFile(path=bug["path"], status="M", kind=CODE, added_lines=[bug["line"]],
                          functions=set() if function == MODULE else {function},
                          outside_functions=function == MODULE)  # fmt: skip
    choice = choose_tests(Changes(base="", head="", files=[changed]), {**test_map, "unmapped_tests": []}, [],
                          sources, always_run=[], root=import_root(test_map.get("package_prefix", "")))  # fmt: skip
    return set(choice.targets)


def holes(tests_that_ran: set[str], chosen: set[str]) -> list[str]:
    """Tests that ran the line but would not be chosen (parameters dropped: the map keeps whole names)."""

    def covered(test: str) -> bool:
        base = test.split("[")[0]
        return test in chosen or base in chosen or any(test.startswith(c + "::") or base.startswith(c + "::")
                                                       for c in chosen)  # fmt: skip

    return sorted(t for t in tests_that_ran if not covered(t))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--root", type=Path, default=Path("."))
    parser.add_argument("--record", type=Path, required=True, help="the record made from the same full run")
    parser.add_argument("--coverage", type=Path, required=True, help="the full run's per-test coverage file")
    parser.add_argument(
        "--junit", type=Path, required=True, help="the full run's JUnit report (each test's time)"
    )
    parser.add_argument("--settings", type=Path, default=Path(".github/receipts.toml"))
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--go", action="store_true", help="also plant each bug and run its tests in the box")
    args = parser.parse_args(argv)
    from receipts.investigate import box_tests_runner
    from receipts.measure import clear_bytecode, time_limit
    from receipts.record import read_durations
    from receipts.settings import load_settings

    settings = load_settings(args.settings)
    durations = read_durations(args.junit)  # step 6's rule for time limits: measured, never guessed
    with gzip.open(args.record / "test-map.json.gz", "rt") as handle:
        test_map = json.load(handle)
    executed = lines_run(args.coverage, args.root, settings.package_prefix)
    sources = {p.as_posix(): p.read_text() for p in Path(settings.package_prefix).rglob("*.py")}
    bugs = pick(args.root, executed)
    reruns = args.root / ".receipts-reruns"
    reruns.mkdir(exist_ok=True)
    from receipts.cli import RECEIPTS

    run = box_tests_runner([*RECEIPTS, "box", "--settings", str(args.settings.resolve())], args.root, reruns)
    results: list[dict] = []

    def save() -> None:
        """The counts and every result so far: written after each bug, so a run that is stopped keeps its work."""
        summary = {"planted": len(results), "of": len(bugs),
                   "lines_with_a_hole": sum(1 for r in results if r["holes"]),
                   "caught": sum(1 for r in results if r.get("caught_by")),
                   "caught_but_not_chosen": [r for r in results if r.get("missed_by_choice")],
                   "results": results}  # fmt: skip
        args.out.write_text(json.dumps(summary, indent=1) + "\n")

    for bug in bugs:
        ran = executed[(bug["path"], bug["line"])]
        chosen = chosen_for(bug, args.root, test_map, sources)
        entry = {**bug, "tests_that_ran": len(ran), "holes": holes(ran, chosen)}
        if args.go:
            file = args.root / bug["path"]
            original = file.read_text()
            try:
                file.write_text(planted_source(original, bug["operator"], bug["occurrence"]) or original)
                clear_bytecode(file)
                outcome = run(sorted(ran), time_limit(sorted(ran), durations))
            finally:
                file.write_text(original)
                clear_bytecode(file)
            entry["caught_by"] = outcome.get("failed", [])
            entry["box_error"] = outcome.get("box_error")
            entry["missed_by_choice"] = holes(set(entry["caught_by"]), chosen)
        results.append(entry)
        save()
        print(f"{len(results)} of {len(bugs)}: {bug['path']}:{bug['line']} holes {len(entry['holes'])}"
              + (f", caught by {len(entry.get('caught_by', []))}" if args.go else ""), flush=True)  # fmt: skip
    save()
    summary = json.loads(args.out.read_text())
    print(
        json.dumps({k: (len(v) if isinstance(v, list) else v) for k, v in summary.items() if k != "results"})
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

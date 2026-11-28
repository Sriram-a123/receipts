"""The `receipts` command.

WHAT this file does
    Gives each step a sub-command that a GitHub workflow can call. So far:

    receipts record --coverage .coverage --junit junit.xml --root . \
        --package-prefix aiohttp/ --commit <sha> \
        [--history-in previous/history.json] [--packages packages.txt] --out record/

    It writes three files into the --out folder:
        test-map.json.gz  which tests run which function (step 1's test map)
        history.json      the last 50 full runs on the main code (only non-passing tests stored)
        packages.txt      the installed packages of this run, copied as given

    receipts choose --record record/ --base <sha> --head HEAD --out choice/
        (step 3) writes choice/choice.json (the chosen tests with their reasons, or
        "every test") and choice/pytest-args.txt (one pytest target per line, for
        pytest's "@file" option; empty when every test runs).

WHY it exists
    The workflow that runs after every merge (step 1, and step 10 which is the
    same run) needs one command that turns a full run's files into Receipts'
    memory, carrying the previous history forward.

WHY this particular way
    - The test map is gzip-compressed JSON: for aiohttp it lists thousands of
      tests, and the compressed file is small enough for GitHub's cache.
    - The previous history is optional: on the very first run there is none.
    - The command only reads and writes files. It runs outside the sealed box,
      on files the box produced, so it needs no network and no secrets.

EXAMPLE
    receipts record --coverage .coverage --junit junit.xml --root . \
        --package-prefix aiohttp/ --commit 1290e69 --out record/
"""

from __future__ import annotations

import argparse
import gzip
import json
import shutil
import sys
from pathlib import Path

from receipts.box import Layout, freeze_command, install_command, pytest_command, run_box
from receipts.changes import find_changes
from receipts.choose import choose_tests
from receipts.record import add_to_history, build_test_map, read_junit
from receipts.settings import load_settings


def _record(args: argparse.Namespace) -> int:
    out: Path = args.out
    out.mkdir(parents=True, exist_ok=True)

    test_map = build_test_map(args.coverage, args.root, package_prefix=args.package_prefix)
    test_map["commit"] = args.commit
    results = read_junit(args.junit)
    # Tests that ran in the full run but ran no line of the package: the map has no entry for them,
    # so step 3 cannot tie them to a change. Page 02, step 3.2: such tests always run.
    # Tests SKIPPED in the full run are left out: they ran nothing, and would only be skipped again.
    # (The first recording, run 46151829233, had 470 skipped or xfailed tests that would otherwise
    # have been "always run" on every pull request, crowding the comment for no information.)
    ran = {test for test, outcome in results.items() if outcome != "skipped"}
    test_map["unmapped_tests"] = sorted(ran - set(test_map["tests"]))
    with gzip.open(out / "test-map.json.gz", "wt") as handle:
        json.dump(test_map, handle, separators=(",", ":"))

    previous = json.loads(args.history_in.read_text()) if args.history_in and args.history_in.exists() else []
    history = add_to_history(previous, {"commit": args.commit, "results": results})
    (out / "history.json").write_text(json.dumps(history, indent=1) + "\n")

    if args.packages:
        shutil.copyfile(args.packages, out / "packages.txt")

    print(
        f"test map: {len(test_map['tests'])} tests, {len(test_map['functions'])} functions,"
        f" {len(test_map['unmapped_tests'])} tests with no entry"
        f" ({len(test_map['missing_sources'])} measured files without source);"
        f" history: {len(history)} runs, newest {history[-1]['totals']}"
    )
    return 0


def _choose(args: argparse.Namespace) -> int:
    """Step 3 for the checked-out pull request: read the record, find the changes, choose the tests."""
    settings = load_settings(args.settings)
    with gzip.open(args.record / "test-map.json.gz", "rt") as handle:
        test_map = json.load(handle)
    history_file = args.record / "history.json"
    history = json.loads(history_file.read_text()) if history_file.exists() else []
    base = args.base or test_map["commit"]
    changes = find_changes(Path("."), base=base, head=args.head, package_prefix=settings.package_prefix)
    sources = {path.as_posix(): path.read_text() for path in Path(settings.package_prefix).rglob("*.py")}
    choice = choose_tests(
        changes, test_map, history, sources, always_run=settings.always_run, widen=args.widen
    )

    args.out.mkdir(parents=True, exist_ok=True)
    document = {
        "base": base,
        "head": args.head,
        "everything": choice.everything,
        "reasons_for_everything": choice.reasons_for_everything,
        "targets": {target: reasons for target, reasons in sorted(choice.targets.items())},
        "changed_files": [
            {"path": f.path, "kind": f.kind, "status": f.status, "functions": sorted(f.functions),
             "outside_functions": f.outside_functions, "new_functions": sorted(f.new_functions)}
            for f in changes.files
        ],
        "total_tests_in_map": len(test_map["tests"]) + len(test_map.get("unmapped_tests", [])),
    }  # fmt: skip
    (args.out / "choice.json").write_text(json.dumps(document, indent=1) + "\n")
    (args.out / "pytest-args.txt").write_text("".join(f"{t}\n" for t in choice.pytest_targets()))
    chosen = "every test" if choice.everything else f"{len(choice.targets)} targets"
    print(f"changed files: {len(changes.files)}; chosen: {chosen}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="receipts")
    commands = parser.add_subparsers(dest="command", required=True)

    record = commands.add_parser("record", help="step 1: build the test map and the history from a full run")
    record.add_argument("--coverage", type=Path, required=True, help="coverage file recorded per test")
    record.add_argument("--junit", type=Path, required=True, help="JUnit report of the same run")
    record.add_argument("--root", type=Path, required=True, help="the project's checked-out folder")
    record.add_argument("--package-prefix", required=True, help='the package folder, e.g. "aiohttp/"')
    record.add_argument("--commit", required=True, help="the commit the run tested")
    record.add_argument("--history-in", type=Path, help="history.json from the previous record, if any")
    record.add_argument("--packages", type=Path, help="installed packages of this run (pip freeze)")
    record.add_argument("--out", type=Path, required=True, help="folder to write the record into")
    record.set_defaults(handler=_record)

    choose = commands.add_parser("choose", help="step 3: choose the tests for the checked-out pull request")
    choose.add_argument(
        "--settings", type=Path, default=Path(".github/receipts.toml"), help="the settings file"
    )
    choose.add_argument(
        "--record", type=Path, required=True, help="folder with test-map.json.gz and history.json"
    )
    choose.add_argument("--base", help="the mapped main commit (default: the test map's own commit)")
    choose.add_argument("--head", default="HEAD", help="the pull request's commit")
    choose.add_argument("--widen", type=int, default=0, help="widening after a miss: 0, 1 or 2 (step 10)")
    choose.add_argument("--out", type=Path, required=True, help="folder to write choice.json into")
    choose.set_defaults(handler=_choose)

    # `receipts box install | pytest [args...] | freeze --out FILE`
    # The sealed box (receipts.box), configured by the project's .github/receipts.toml.
    box = commands.add_parser("box", help="run the project's install or tests inside the sealed box")
    box.add_argument("--settings", type=Path, default=Path(".github/receipts.toml"), help="the settings file")
    box_actions = box.add_subparsers(dest="box_action", required=True)
    box_actions.add_parser("install", help="install the test packages into .venv (network on, no secrets)")
    run_tests = box_actions.add_parser("pytest", help="run pytest in the box (no network, no secrets)")
    run_tests.add_argument("pytest_args", nargs=argparse.REMAINDER, help="extra arguments for pytest")
    freeze = box_actions.add_parser("freeze", help="write the installed packages to a file")
    freeze.add_argument("--out", type=Path, required=True)
    box.set_defaults(handler=_box)

    args = parser.parse_args(argv)
    return args.handler(args)


def _box(args: argparse.Namespace) -> int:
    settings = load_settings(args.settings)
    layout = Layout.from_runner()
    if args.box_action == "install":
        return run_box(install_command(settings.box, layout=layout)).returncode
    if args.box_action == "pytest":
        extra = [a for a in args.pytest_args if a != "--"]
        return run_box(pytest_command(settings.box, extra, layout=layout)).returncode
    completed = run_box(freeze_command(settings.box, layout=layout), capture=True)
    args.out.write_text(completed.stdout)
    return completed.returncode


if __name__ == "__main__":
    sys.exit(main())

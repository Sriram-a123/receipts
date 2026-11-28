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
from receipts.record import add_to_history, build_test_map, read_junit
from receipts.settings import load_settings


def _record(args: argparse.Namespace) -> int:
    out: Path = args.out
    out.mkdir(parents=True, exist_ok=True)

    test_map = build_test_map(args.coverage, args.root, package_prefix=args.package_prefix)
    test_map["commit"] = args.commit
    with gzip.open(out / "test-map.json.gz", "wt") as handle:
        json.dump(test_map, handle, separators=(",", ":"))

    previous = json.loads(args.history_in.read_text()) if args.history_in and args.history_in.exists() else []
    history = add_to_history(previous, {"commit": args.commit, "results": read_junit(args.junit)})
    (out / "history.json").write_text(json.dumps(history, indent=1) + "\n")

    if args.packages:
        shutil.copyfile(args.packages, out / "packages.txt")

    print(
        f"test map: {len(test_map['tests'])} tests, {len(test_map['functions'])} functions"
        f" ({len(test_map['missing_sources'])} measured files without source);"
        f" history: {len(history)} runs, newest {history[-1]['totals']}"
    )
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

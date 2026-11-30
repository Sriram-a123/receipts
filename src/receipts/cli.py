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

    receipts publish --run-dir receipts-run --repo o/r --head-sha <sha> ... --run-url <url>
        (step 9, in the publisher job) builds the comment, scans it for secrets,
        finds the one pull request with exactly that commit, posts or updates.

    receipts misses --run-dir receipts-out
        (step 10, trial period) every test left out by step 3 that failed in the
        full run is rerun on the new code and run on the old code; a miss fails
        again on the new code and passes on the old. Writes misses.json.

    receipts investigate --run-dir receipts-out --record record
        (step 5, first half) for every failed chosen test: reruns alone (3 on the
        new code, 2 on the old code), the changed-line check, the history, and
        the verdict; writes receipts-out/investigation.json. The old code is set
        up only when something failed.

    receipts think --run-dir receipts-run --record record \
        --event "$GITHUB_EVENT_PATH" --repo o/r --out receipts-think [--real-calls]
        (the AI job: steps 5.4, 7 and 8) runs the LangGraph flow and writes
        think.json. Without --real-calls no model is ever called, and every AI
        step records "not run" with the reason.

    receipts measure --run-dir receipts-out
        (step 6, no AI) runs the pull request's own tests on the old and the new
        code, plants small bugs in the changed lines (cosmic-ray), runs the tests
        that ran each line against each bug, and writes measure.json with the
        gaps and the grade.

    receipts start --event "$GITHUB_EVENT_PATH" --out receipts-out --github-output "$GITHUB_OUTPUT"
        (first, on every pull request) whether Receipts runs on it, by the
        project's [start] settings; writes gate.json and "run=true|false".

    receipts setup [--write]
        reads the project's own files and proposes .github/receipts.toml, for a
        person to correct (receipts.setup).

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
import re
import shutil
import subprocess
import sys
from pathlib import Path

from receipts.ai.model import ModelError

# Receipts calling itself (each box run is its own `receipts box ...` process): through this very Python, so it
# is always the same Receipts, whatever else is on the PATH.
RECEIPTS = [sys.executable, "-m", "receipts.cli"]
from receipts.box import (
    Layout,
    freeze_command,
    install_command,
    pytest_command,
    python_command,
    run_box,
    single_run_args,
)
from receipts.changes import find_changes
from receipts.choose import Choice, choose_tests
from receipts.investigate import (
    box_replay,
    box_runner,
    box_tests_runner,
    failures_from_report,
    investigate,
    tests_that_ran_lines,
)
from receipts.ledger import add_entry, after_merge_misses, widen_level
from receipts.misses import find_misses
from receipts.order import read_order
from receipts.publish import (
    RunFilesError,
    author_can_write,
    existing_comment,
    find_pull_request,
    load_run,
    mark_for,
    post_or_update,
    run_facts,
    set_mark,
)
from receipts.record import add_to_history, build_test_map, read_junit
from receipts.settings import load_settings


def _record(args: argparse.Namespace) -> int:
    out: Path = args.out
    out.mkdir(parents=True, exist_ok=True)

    package_prefix = args.package_prefix or load_settings(args.settings).package_prefix
    test_map = build_test_map(args.coverage, args.root, package_prefix=package_prefix)
    test_map["commit"] = args.commit
    results = read_junit(args.junit)
    if results and not test_map["tests"]:
        # Tests ran, yet the coverage names none of them: it was not recorded per test. A map made from it would
        # be empty, and every step after would read that as "no test runs this code" (30 Nov 2026: the replays of
        # aiohttp's older versions, whose own pytest settings do not ask for it). Stop here and say so.
        print("refused: the coverage was not recorded per test, so no test map can be made. Add"
              ' "--cov=<the package>" and "--cov-context=test" to [box] pytest_args in .github/receipts.toml'
              " (`receipts setup` proposes them when the project's own pytest settings lack them).")  # fmt: skip
        return 1
    # Page 02, step 1's results: the number of tests and how long a full run takes (the comment shows both).
    test_map["tests_total"] = len(results)
    if args.seconds is not None:
        test_map["full_seconds"] = args.seconds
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
    # Page 02, 1.3: how long each test took (step 6 bases its time limits on it).
    from receipts.record import read_durations

    (out / "durations.json").write_text(json.dumps(read_durations(args.junit), separators=(",", ":")))

    print(
        f"test map: {len(test_map['tests'])} tests, {len(test_map['functions'])} functions,"
        f" {len(test_map['unmapped_tests'])} tests with no entry"
        f" ({len(test_map['missing_sources'])} measured files without source);"
        f" history: {len(history)} runs, newest {history[-1]['totals']}"
    )
    return 0


def _commit_of(ref: str) -> str | None:
    """The full commit id that a name (HEAD, HEAD^1, a branch, a short id) stands for, or None."""
    done = subprocess.run(["git", "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}"], capture_output=True,
                          text=True, errors="replace", check=False)  # fmt: skip
    return done.stdout.strip() or None if done.returncode == 0 else None


def _merge_base(first: str, second: str) -> str | None:
    done = subprocess.run(
        ["git", "merge-base", first, second], capture_output=True, text=True, errors="replace", check=False
    )
    return done.stdout.strip() or None if done.returncode == 0 else None


def _choose(args: argparse.Namespace) -> int:
    """Step 3 for the checked-out pull request: read the record, find the changes, choose the tests.

    Without a test map (the first run, or the storage was cleared) every test
    runs and the comment says why (page 02). Any error while choosing also means
    every test runs, with the error named: choosing must never make a run smaller
    because of a fault of Receipts' own.
    """
    from receipts.changes import NO_TESTS, folders_of_tests
    from receipts.choose import import_root
    from receipts.settings import LEVELS

    settings = load_settings(args.settings)
    map_file = args.record / "test-map.json.gz"
    test_map = None
    if map_file.exists():
        with gzip.open(map_file, "rt") as handle:
            test_map = json.load(handle)
    history_file = args.record / "history.json"
    history = json.loads(history_file.read_text()) if history_file.exists() else []
    head = _commit_of(args.head)
    if head is None:
        print(f"error: {args.head} is not a commit of this repository", file=sys.stderr)
        return 2
    # The old code (page 02): the main code as it was just before the pull request's change. In the pull
    # request workflow the checkout is GitHub's trial merge of the pull request into the main code, and the
    # workflow passes --base HEAD^1, its first parent. Without --base: where the head meets the test map's
    # commit (git merge-base), or the head's first parent when there is no map.
    record_commit = test_map["commit"] if test_map else None
    base = (
        _commit_of(args.base) if args.base else (_merge_base(record_commit, head) if record_commit else None)
    )
    base = base or _commit_of(f"{head}^1")
    if base is None:
        print("error: the old code's commit could not be found", file=sys.stderr)
        return 2

    def changes_from(start: str):
        return find_changes(Path("."), base=start, head=head, package_prefix=settings.package_prefix,
                            run_everything=settings.run_everything, no_tests_read=settings.no_tests_read,
                            test_folders=folders_of_tests(test_map))  # fmt: skip

    # What the pull request itself changes: everything it is judged on (steps 2, 5 to 8 and the comment).
    changes = changes_from(base)
    # What changed since the test map was made: the map only knows the code of its own commit, so the tests
    # are chosen for this, which also covers files changed on the main code since then (a superset).
    since_map, map_error = changes, None
    if record_commit and record_commit != base:
        try:
            since_map = changes_from(record_commit)
        except Exception as error:  # noqa: BLE001 - e.g. the map's commit is not in this checkout's history
            map_error = f"the test map's commit could not be compared with this code ({type(error).__name__})"
    # Step 10.3: after a recorded miss the choice widens by itself, until a person records a review;
    # the project's own level of detail (settings [choice]) is the narrowest it may be.
    ledger_file = args.record / "misses.json"
    ledger = json.loads(ledger_file.read_text()) if ledger_file.exists() else []
    widen = max(
        args.widen, LEVELS.index(settings.level), widen_level(ledger, settings.misses_reviewed_through)
    )
    if test_map is None:
        choice = Choice()
        choice.run_everything("there is no test map yet: the recorder has not run on the main code")
    elif map_error:
        choice = Choice()
        choice.run_everything(f"{map_error}, so every test runs")
    else:
        try:
            sources = {
                path.as_posix(): path.read_text() for path in Path(settings.package_prefix).rglob("*.py")
            }
            choice = choose_tests(since_map, test_map, history, sources, always_run=settings.always_run,
                                  widen=widen, root=import_root(settings.package_prefix))  # fmt: skip
        except Exception as error:  # noqa: BLE001 - any error while choosing means every test runs (page 02)
            choice = Choice()
            choice.run_everything(
                f"Receipts had an error while choosing ({type(error).__name__}), so every test runs"
            )

    args.out.mkdir(parents=True, exist_ok=True)
    own = {f.path for f in changes.files}
    document = {
        "base": base,  # the old code: the pull request's own starting point
        "head": head,
        "everything": choice.everything,
        "reasons_for_everything": choice.reasons_for_everything,
        "targets": {target: reasons for target, reasons in sorted(choice.targets.items())},
        "changed_files": [
            {"path": f.path, "old_path": f.old_path, "kind": f.kind, "status": f.status,
             "functions": sorted(f.functions),
             "outside_functions": f.outside_functions, "new_functions": sorted(f.new_functions),
             "added_lines": f.added_lines if f.kind in ("code", "test") else [],
             "removed_count": len(f.removed_lines) if f.kind == "code" else 0}
            for f in changes.files
        ],
        "total_tests_in_map": (len(test_map["tests"]) + len(test_map.get("unmapped_tests", []))) if test_map else None,
        "full_seconds_on_main": test_map.get("full_seconds") if test_map else None,
        "map_commit": test_map["commit"] if test_map else None,
        "history_runs": len(history),  # full runs on the main code in step 1's history (50 at most)
        # Files that differ between the map's commit and the old code (changed on the main code since the
        # map was made): their tests were chosen too, but the pull request is not judged on them.
        "changed_since_map": sorted({f.path for f in since_map.files if f.kind != NO_TESTS} - own)
        if since_map is not changes else [],  # files no test reads change no choice, so they are not named
        "widen_level": widen,
    }  # fmt: skip
    (args.out / "choice.json").write_text(json.dumps(document, indent=1) + "\n")
    (args.out / "pytest-args.txt").write_text("".join(f"{t}\n" for t in choice.pytest_targets()))
    chosen = "every test" if choice.everything else f"{len(choice.targets)} targets"
    print(f"changed files: {len(changes.files)}; chosen: {chosen}")
    return 0


def old_code_dir(new_dir: Path) -> Path:
    """Where the old code goes: NEXT TO the checkout, never inside it, so the new code's tests (whose box sees
    the whole checkout) can never change the old code that their verdicts are compared with."""
    new_dir = new_dir.resolve()
    return new_dir.parent / f"{new_dir.name}-receipts-old-code"


def _old_worktree(base: str, base_dir: Path) -> bool:
    """Check out the old code at `base` (a git worktree, with its submodules); no install.

    A worktree already there is reused only when it holds that very commit; otherwise it is replaced.
    """
    if (base_dir / ".git").exists():
        head = subprocess.run(["git", "-C", str(base_dir), "rev-parse", "HEAD"], capture_output=True, text=True, errors="replace",
                              check=False).stdout.strip()  # fmt: skip
        if head and head == _commit_of(base):
            return True
        subprocess.run(
            ["git", "worktree", "remove", "--force", str(base_dir)], capture_output=True, check=False
        )
    steps = [
        ["git", "worktree", "add", "--force", "--detach", str(base_dir), base],
        ["git", "-C", str(base_dir), "submodule", "update", "--init", "--depth", "1"],
    ]
    return all(subprocess.run(step, check=False).returncode == 0 for step in steps)


def _install_box(code_dir: Path, settings: Path) -> bool:
    """Install the project's test packages into code_dir/.venv, in the box (network on, no secrets)."""
    if (code_dir / ".venv" / "bin" / "python").exists():
        return True
    install = subprocess.run(
        [*RECEIPTS, "box", "--settings", str(settings), "install"], cwd=code_dir, check=False
    )
    return install.returncode == 0


def _prepare_old_code(base: str, base_dir: Path, settings: Path) -> bool:
    """Check out the old code next to the new code (a git worktree) and install its packages in the box.

    The settings file comes from the pull request's own checkout: an old commit
    of the project may not have Receipts' settings file at all.
    """
    return _old_worktree(base, base_dir) and _install_box(base_dir, settings)


def _durations(record: Path, *reports: Path) -> dict[str, float]:
    """Each test's measured time, for the box runs' time limits: the record's full run on the main code, then
    the given reports of this pull request (newer, so they win). A file's time is the sum of its tests' times,
    for the runs of a whole file (does it load on the old code?)."""
    from receipts.record import read_durations

    durations: dict[str, float] = {}
    recorded = record / "durations.json"
    if recorded.exists():
        try:
            durations.update({k: float(v) for k, v in json.loads(recorded.read_text()).items()})
        except (ValueError, TypeError, AttributeError):
            pass  # an unreadable record only means the box runs get the plain allowance
    for report in reports:
        if report.exists():
            durations.update(read_durations(report))
    files: dict[str, float] = {}
    for test, seconds in durations.items():
        if "::" in test:
            files[test.split("::")[0]] = files.get(test.split("::")[0], 0.0) + seconds
    return {**files, **durations}


def _investigate(args: argparse.Namespace) -> int:
    out = args.run_dir / "investigation.json"
    if not load_settings(args.settings).parts.failures:
        out.write_text(json.dumps({"switched_off": True, "failures": []}, indent=1) + "\n")
        print("step 5 is switched off in the settings ([parts] failures = false)")
        return 0
    report = args.run_dir / "chosen.xml"
    failures = failures_from_report(report) if report.exists() else []
    if not failures:
        out.write_text(json.dumps({"failures": []}, indent=1) + "\n")
        print("no failed tests: nothing to investigate")
        return 0

    choice = json.loads((args.run_dir / "choice.json").read_text())
    changed_lines = {
        f["path"]: f["added_lines"]
        for f in choice["changed_files"]
        if f.get("added_lines") and f.get("kind") == "code"
    }
    ran_changed = tests_that_ran_lines(args.run_dir / "chosen.coverage", changed_lines)
    # Added lines are checked in step 4's fresh coverage. Removed lines no longer exist in the new
    # code, so for them the record's test map answers instead: which tests ran the changed function
    # on the main code. Pull request 2 on the copy only REMOVED lines from a setter; without this,
    # every failing test was reported as running "none of the changed lines", which was wrong.
    map_file = args.record / "test-map.json.gz"
    if map_file.exists():
        with gzip.open(map_file, "rt") as handle:
            test_map = json.load(handle)
        for changed in choice["changed_files"]:
            mapped = (
                changed.get("old_path") or changed["path"]
            )  # the map knows a renamed file by its old name
            for function in changed.get("functions", []):
                for index in test_map["functions"].get(f"{mapped}::{function}", []):
                    ran_changed.add(test_map["tests"][index])
    history_file = args.record / "history.json"
    history = json.loads(history_file.read_text()) if history_file.exists() else []

    settings = args.settings.resolve()
    box_cli = [*RECEIPTS, "box", "--settings", str(settings)]
    new_dir = Path.cwd()
    (new_dir / ".receipts-reruns").mkdir(exist_ok=True)
    durations = _durations(args.record, args.run_dir / "chosen.xml")  # each box run's time limit is measured
    run_new = box_runner(box_cli, new_dir, new_dir / ".receipts-reruns", durations)

    base_dir = old_code_dir(new_dir)
    run_old = None
    if _prepare_old_code(choice["base"], base_dir, settings):
        (base_dir / ".receipts-reruns").mkdir(exist_ok=True)
        run_old = box_runner(box_cli, base_dir, base_dir / ".receipts-reruns", durations)
    else:
        print("the old code could not be set up: verdicts that need it will be 'undetermined'")

    loads_on_old = None
    if run_old:
        from receipts.measure import CANNOT_LOAD, NO_RESULT, outcome_of

        loaded: dict[str, bool] = {}

        def loads_on_old(test: str) -> bool:
            """Whether the failed test's file loads on the old code: passing or failing, its tests ran there.
            Asked once per file (each file that could not be collected is its own question)."""
            file = test.split("::")[0]
            if file not in loaded:
                passed, text = run_old(file)
                loaded[file] = passed or outcome_of(text) not in (CANNOT_LOAD, NO_RESULT)
            return loaded[file]

    # Step 4.4's order (from the verbose log of the chosen run), for the order check of 5.1.
    log = args.run_dir / "chosen-log.txt"
    order = read_order(log.read_text(errors="replace")) if log.exists() else {}
    replay_new = box_replay(box_cli, new_dir, new_dir / ".receipts-reruns", durations)
    replay_old = box_replay(box_cli, base_dir, base_dir / ".receipts-reruns", durations) if run_old else None

    results = investigate(
        failures=failures, run_new=run_new, run_old=run_old,
        ran_changed_line=ran_changed, history=history, loads_on_old=loads_on_old,
        order=order or None, replay_new=replay_new, replay_old=replay_old,
    )  # fmt: skip
    needs_packages = any(r["verdict"] in ("already failing", "environment") for r in results)
    old_packages = _freeze(base_dir, settings) if (needs_packages and run_old) else None
    _compare_packages(results, args.record / "packages.txt", args.run_dir / "packages.txt", old_packages)
    _exact_edits(results, choice, run_new, replay_new, order, new_dir)
    out.write_text(json.dumps({"failures": results}, indent=1) + "\n")
    for result in results:
        print(f"{result['test']}: {result['verdict']}")
    return 0


def _freeze(code_dir: Path, settings: Path) -> Path | None:
    """The packages installed in code_dir's box environment (uv pip freeze), or None if it cannot be listed."""
    target = code_dir / ".receipts-reruns" / "packages.txt"
    target.parent.mkdir(exist_ok=True)
    done = subprocess.run([*RECEIPTS, "box", "--settings", str(settings), "freeze", "--out", str(target)],
                          cwd=code_dir, capture_output=True, text=True, errors="replace", check=False)  # fmt: skip
    return target if done.returncode == 0 and target.exists() else None


def _compare_packages(results: list[dict], record_file: Path, new_file: Path, old_file: Path | None) -> None:
    """5.1: for "already failing" and "environment", name the packages that moved, and say who moved them.

    The old and the new code, both installed today in the same box, show what the
    pull request itself moves; the old code today against the last good full run
    on the main code shows what moved underneath everyone (page 02, 5.1).
    """
    from receipts.packages import describe, moved, parse_freeze

    if not new_file.exists():
        return
    new = parse_freeze(new_file.read_text())
    record = parse_freeze(record_file.read_text()) if record_file.exists() else None
    if old_file is not None and old_file.exists():
        old = parse_freeze(old_file.read_text())
        words = describe(moved(record, old) if record is not None else [], moved(old, new))
    elif record is not None:
        words = describe(moved(record, new), None)
    else:
        return
    for result in results:
        if words and result["verdict"] in ("already failing", "environment"):
            result["packages_moved"] = words


def _exact_edits(results: list[dict], choice: dict, run_new, replay_new, order: dict, new_dir: Path) -> None:
    """5.3: for each failure caused by the change (one per group of the same error), the exact edit."""
    from receipts.exact_edit import FAIL, PASS, UNRESOLVED, find_exact_edit
    from receipts.measure import CANNOT_LOAD, NO_RESULT, PASSES, clear_bytecode, outcome_of
    from receipts.order import earlier_in_lane, find_polluter
    from receipts.verdicts import CAUSED_CANNOT_START, CAUSED_TEST_ORDER, failure_signature

    base = choice["base"]
    code_files = [f for f in choice["changed_files"] if f.get("kind") == "code" and f.get("status") != "D"]
    paths = [f["path"] for f in code_files]
    old_paths = {f["path"]: f.get("old_path") or f["path"] for f in code_files}  # a renamed file's old name

    def git_text(commit: str, path: str) -> str:
        """The file's text at that commit, under its name or its old name; "" where it did not exist yet."""
        for name in dict.fromkeys([path, old_paths.get(path, path)]):
            done = subprocess.run(
                ["git", "show", f"{commit}:{name}"],
                capture_output=True,
                text=True,
                errors="replace",
                check=False,
            )
            if done.returncode == 0:
                return done.stdout
        return ""

    files = {path: (git_text(base, path), (new_dir / path).read_text()) for path in paths}
    # The pull request's own commits. The checkout is GitHub's trial merge of the pull request into the main
    # code: its first parent is the old code and its second parent the pull request's last commit. Outside
    # such a merge, the commits between the old code and the head. find_exact_edit uses them only when the
    # last one holds exactly the tested code (not so if the main code changed the same files meanwhile).
    parents = subprocess.run(["git", "rev-list", "--parents", "-n", "1", "HEAD"], capture_output=True, text=True, errors="replace",
                             check=False).stdout.split()  # fmt: skip
    last = parents[2] if len(parents) == 3 and parents[1] == base else "HEAD"
    shas = subprocess.run(["git", "rev-list", "--reverse", "--first-parent", f"{base}..{last}"],
                          capture_output=True, text=True, errors="replace", check=False).stdout.split()  # fmt: skip
    commits = [{"sha": sha, **{p: git_text(sha, p) for p in paths}} for sha in shas] if len(shas) > 1 else []

    def runner_for(result: dict):
        kind = result["verdict"]

        def outcome(texts: dict[str, str]) -> str:
            originals = {path: (new_dir / path).read_text() for path in texts}
            try:
                for path, text in texts.items():
                    (new_dir / path).write_text(text)
                    clear_bytecode(new_dir / path)
                if kind == CAUSED_TEST_ORDER:
                    return FAIL if replay_new([result["polluter"], result["test"]]) else PASS
                passed, text = run_new(result["test"])
                state = PASSES if passed else outcome_of(text)
                if state == NO_RESULT:  # the box failed: this combination tells nothing
                    return UNRESOLVED
                if kind == CAUSED_CANNOT_START:
                    return FAIL if state == CANNOT_LOAD else PASS
                return {PASSES: PASS, CANNOT_LOAD: UNRESOLVED}.get(state, FAIL)
            finally:
                for path, text in originals.items():
                    (new_dir / path).write_text(text)
                    clear_bytecode(new_dir / path)

        return outcome

    import time

    from receipts.exact_edit import edits_between
    from receipts.measure import SECONDS_IN_ALL

    single = len([e for path, (old, new) in files.items() for e in edits_between(path, old, new)]) == 1
    # One search per group of failures with the same error; all searches together get step 6's budget of
    # time, on the same basis (never longer than the project's own checks). A group left past it is said so.
    started = time.monotonic()
    done_groups: dict[tuple[str, str], dict] = {}
    for result in results:
        if not result["verdict"].startswith("caused") or not paths:
            continue
        key = (result["verdict"], failure_signature(result.get("failure", "")))
        if key in done_groups:
            result["exact_edit"] = {"same_as": done_groups[key]["test"]}
            continue
        if time.monotonic() - started > SECONDS_IN_ALL:
            result["exact_edit"] = {"status": "not searched", "edits": [],
                                    "reason": f"step 5.3's time ({SECONDS_IN_ALL // 60} minutes in all) was used up"}  # fmt: skip
            continue
        if result["verdict"] == CAUSED_TEST_ORDER:
            found = find_polluter(result["test"], earlier_in_lane(order, result["test"]) or [], replay_new)
            result["polluter"] = found.get("polluter")
            added = {f["path"] for f in choice["changed_files"] if f.get("kind") == "test"}
            if not result["polluter"] or result["polluter"].split("::")[0] in added:
                result["exact_edit"] = {"status": "the earlier test" if result["polluter"] else "not found",
                                        "polluter": result["polluter"], **found}  # fmt: skip
                done_groups[key] = result
                continue
        result["exact_edit"] = find_exact_edit(files, commits, runner_for(result))
        if single and result["exact_edit"].get("status") == "found":
            result["exact_edit"]["only_edit"] = True
        done_groups[key] = result


def _main_settings(repo: str):
    """The project's settings as they are on its main code (trusted), read through GitHub's API; defaults if none."""
    from receipts.settings import SettingsError, parse_settings

    done = subprocess.run(["gh", "api", f"repos/{repo}/contents/.github/receipts.toml",
                           "-H", "Accept: application/vnd.github.raw"], capture_output=True, text=True, errors="replace", check=False)  # fmt: skip
    try:
        return parse_settings(done.stdout) if done.returncode == 0 else None
    except (SettingsError, ValueError):
        return None


def _seconds_between(start: str, end: str | None) -> int | None:
    from datetime import datetime

    try:
        first = datetime.fromisoformat(start)  # GitHub's times end in "Z", which Python 3.11+ reads
        last = datetime.fromisoformat(end) if end else datetime.now(first.tzinfo)
    except (ValueError, AttributeError, TypeError):
        return None
    return max(0, int((last - first).total_seconds()))


def _publish(args: argparse.Namespace) -> int:
    """Step 9. Fail-open: any problem means no comment and a reason in the run's summary, never a red mark."""
    from datetime import date

    from receipts.comment import Context, fit_to_github, needs_attention, render_full
    from receipts.memory import add_spend, remember, seen_elsewhere
    from receipts.verdicts import failure_signature

    summary = Path(args.summary) if args.summary else None

    def log(message: str) -> None:
        print(message)
        if summary:
            with summary.open("a") as handle:
                handle.write(message + "\n")

    def mark(conclusion: str, title: str) -> None:
        if args.dry_run:
            return
        try:
            set_mark(args.repo, args.head_sha, conclusion, title)
        except RuntimeError as error:  # the mark is a convenience: its failure never stops the comment
            print(f"the mark could not be set: {error}")

    def note(message: str) -> int:
        log(f"Receipts posted nothing: {message}")
        mark("neutral", f"Receipts had a problem and says nothing: {message}")
        return 0

    if args.from_github:  # find both runs (checks, AI job) for this commit; whichever exists is posted
        from receipts.runs import fetch

        folder = Path(args.from_github)
        found = fetch(args.repo, args.head_sha, folder)
        if "pr" not in found or not found["pr"]["files"]:
            log("Receipts posted nothing: the checks' run for this commit has no files yet")
            return 0
        args.run_dir = folder / "receipts-run"
        args.think_dir = folder / "receipts-think" if found.get("ai", {}).get("files") else None
        args.run_id, args.run_url = str(found["pr"]["id"]), found["pr"]["url"]
        args.run_started = found["pr"]["started"]
        args.ai_run = found.get("ai")
    if args.run_dir is None:
        return note("no run's files were given (--run-dir or --from-github)")
    gate_file = args.run_dir / "gate.json"
    if gate_file.exists():
        try:
            gate = json.loads(gate_file.read_text())
        except ValueError:
            gate = {}
        if gate.get("run") is False:  # the project's [start] settings: nothing to post, nothing wrong
            log(f"Receipts did not run on this pull request: {str(gate.get('reason', ''))[:300]}")
            return 0
    try:
        run = load_run(args.run_dir, args.think_dir)
    except (RunFilesError, ValueError, OSError) as error:
        return note(f"the run's files could not be read ({error})")
    pull = None
    if not args.dry_run:
        pull = find_pull_request(
            args.repo, head_sha=args.head_sha, head_branch=args.head_branch, head_owner=args.head_owner
        )
        if pull is None:
            return note("no single open pull request has exactly this commit at its head")
    # 5.5: the failure memory, kept by the publisher: counts only, never a verdict.
    memory_file = args.memory_in / "memory.json" if args.memory_in else None
    memory = json.loads(memory_file.read_text()) if memory_file and memory_file.exists() else []
    memory = memory if isinstance(memory, list) else []
    today = date.today().isoformat()
    seen = {}
    for failure in run.investigation:
        signature = failure_signature(str(failure.get("failure", "")))
        seen[signature] = seen_elsewhere(memory, signature, pull or 0, today)
    # Step 10's record of misses (and the team's record): from the main code's record, never from the run's files.
    ledger_file = args.record / "misses.json" if args.record else None
    ledger = json.loads(ledger_file.read_text()) if ledger_file and ledger_file.exists() else []
    log_file = args.run_dir / "chosen-log.txt"
    config = (
        re.search(r"configfile: (\S+)", log_file.read_text(errors="replace")[:20000])
        if log_file.exists()
        else None
    )
    facts = {"links": {}, "checks_ended": None}
    if not args.dry_run and args.run_id:
        try:
            facts = run_facts(args.repo, args.run_id, args.run_url)
            ai_run = getattr(args, "ai_run", None)
            if ai_run:  # the AI job's steps live in their own run
                facts["links"].update(run_facts(args.repo, str(ai_run["id"]), ai_run["url"])["links"])
        except RuntimeError as error:
            print(f"the run's steps could not be read ({error}); the comment has no step links")
    context = Context(
        run_url=args.run_url,
        head_sha=args.head_sha,
        links=facts["links"],
        seen=seen,
        ledger=ledger if isinstance(ledger, list) else [],
        checks_seconds=_seconds_between(args.run_started, facts["checks_ended"])
        if args.run_started
        else None,
        comment_seconds=_seconds_between(args.run_started, None) if args.run_started else None,
        author_can_write=author_can_write(args.repo, pull) if pull else None,
        test_settings_file=config.group(1) if config else None,
    )
    full = render_full(run, context)
    body = fit_to_github(
        full, context.run_url
    )  # GitHub's limit for one comment; the full text goes to the summary
    if args.out:
        args.out.write_text(body)
    # The secret scan: nothing that looks like a key or password is ever posted. If the scanner is
    # missing, nothing is posted either; only a local preview (--dry-run) may go on without it.
    try:
        scan = subprocess.run(  # the full text: it also goes to the run's summary
            ["gitleaks", "stdin", "--no-banner", "--redact", "--exit-code", "1"],
            input=full, capture_output=True, text=True, errors="replace", check=False,
        )  # fmt: skip
        scan_code, scan_error = scan.returncode, scan.stderr.strip()[:200]
    except FileNotFoundError:
        scan_code, scan_error = None, "gitleaks is not installed"
    if scan_code == 1:
        return note("the secret scan found something that looks like a secret in the comment")
    if scan_code != 0 and not args.dry_run:
        return note(f"the secret scan could not run ({scan_error})")
    if args.dry_run:
        print(body)
        return 0
    # When the comment appears (page 02, 9.5): always; only when there is something to say; or never (log only).
    settings = _main_settings(args.repo)
    when = settings.comment_when if settings else "always"
    if when == "never" or (when == "when_needed" and not needs_attention(run, context)
                           and existing_comment(args.repo, pull) is None):  # fmt: skip
        log(f"Receipts' comment, kept in this log (settings [comment] when = {when}):\n\n{full}")
    else:
        print(f"comment {post_or_update(args.repo, pull, body)} on pull request {pull}")
        if body != full and summary:
            with summary.open("a") as handle:
                handle.write(f"## Receipts' comment in full\n\n{full}\n")
    if args.memory_out:
        args.memory_out.mkdir(parents=True, exist_ok=True)
        updated = remember(memory, pull, run.investigation, today)
        (args.memory_out / "memory.json").write_text(json.dumps(updated) + "\n")
        spend_file = args.memory_in / "spend.json" if args.memory_in else None
        spend = json.loads(spend_file.read_text()) if spend_file and spend_file.exists() else {}
        cost = float((run.think or {}).get("cost_usd") or 0.0)
        (args.memory_out / "spend.json").write_text(
            json.dumps(add_spend(spend, today, cost, args.head_sha)) + "\n"
        )
    mark(*mark_for(run))
    return 0


def _results_by_test(report: Path, ids: list[str]) -> dict[str, str | None]:
    """For each test id (without parameters): None if every variant passed, else a failure text."""
    if not report.exists():
        return {test: "no result" for test in ids}
    outcomes = read_junit(report)
    texts = {f["test"]: f["text"] for f in failures_from_report(report)}
    results: dict[str, str | None] = {}
    for test in ids:
        variants = [t for t in outcomes if t == test or t.startswith(test + "[")]
        failed = [t for t in variants if outcomes[t] in ("failed", "error")]
        results[test] = "no result" if not variants else (texts.get(failed[0], "failed") if failed else None)
    return results


def _measure(args: argparse.Namespace) -> int:
    """Step 6 in the run job (no AI): the pull request's own tests on the old and new code, then planted bugs."""
    from receipts.measure import (
        NOT_RUN_LIMIT,
        gaps_and_grade,
        line_runs,
        own_test_ids,
        own_test_results,
        plan_planted_bugs,
        run_planted_bugs,
        time_limit,
    )
    from receipts.record import read_durations

    out = args.run_dir / "measure.json"
    project = load_settings(args.settings)
    if not project.parts.tests_for_this_change:
        out.write_text(json.dumps({"switched_off": True}) + "\n")
        print("step 6 is switched off in the settings ([parts] tests_for_this_change = false)")
        return 0
    choice = json.loads((args.run_dir / "choice.json").read_text())
    chosen_report = args.run_dir / "chosen.xml"
    durations = read_durations(chosen_report) if chosen_report.exists() else {}
    workdir = Path.cwd()
    changed_lines = {
        f["path"]: f["added_lines"]
        for f in choice["changed_files"]
        if f.get("kind") == "code" and f.get("status") != "D" and f.get("added_lines")
    }
    sources = {path: (workdir / path).read_text() for path in changed_lines}
    settings = args.settings.resolve()
    box_cli = [*RECEIPTS, "box", "--settings", str(settings)]
    reruns = workdir / ".receipts-reruns"
    reruns.mkdir(exist_ok=True)

    # 6.1: the pull request's own tests, on the new code (step 4's report) and on the old code.
    def read_source(path: str) -> str | None:
        file = workdir / path
        return file.read_text() if file.is_file() else None

    own_ids = own_test_ids(choice["changed_files"], read_source)

    def run_on_old(ids: list[str]) -> dict[str, str | None]:
        base_dir = old_code_dir(workdir)
        if not _prepare_old_code(choice["base"], base_dir, settings):
            return {test: "the old code could not be set up" for test in ids}
        # The new test files are put into the old code for this run only, then the old files come back.
        files = sorted({test.split("::")[0] for test in ids})
        saved = {f: (base_dir / f).read_text() if (base_dir / f).exists() else None for f in files}
        try:
            for f in files:
                (base_dir / f).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(workdir / f, base_dir / f)
            (base_dir / ".receipts-reruns").mkdir(exist_ok=True)
            report = base_dir / ".receipts-reruns" / "own-tests-old.xml"
            subprocess.run(
                [*box_cli, "pytest", "--time-limit", str(time_limit(ids, durations)), "--",
                 *single_run_args(base_dir), "-p", "no:cacheprovider", f"--junitxml={report}", *ids],
                cwd=base_dir, check=False, capture_output=True, text=True, errors="replace",
            )  # fmt: skip
            return _results_by_test(report, ids)
        finally:
            for f, text in saved.items():
                if text is None:
                    (base_dir / f).unlink(missing_ok=True)
                else:
                    (base_dir / f).write_text(text)

    own = own_test_results(own_ids, _results_by_test(args.run_dir / "chosen.xml", own_ids), run_on_old)

    # 6.2 and 6.3: planted bugs in the changed lines, each run against the tests that ran its line (for a line
    # that ran only while its file was loaded: against every test that used the file), never against a test that
    # already fails in step 4's run.
    runs = line_runs(args.run_dir / "chosen.coverage", changed_lines)
    lines = runs.by_line
    if changed_lines and not runs.per_test:
        # Without the tests' names in the coverage, every changed line would read "no test runs this line" and
        # every planted bug "not caught": false statements (30 Nov 2026, the replays of aiohttp's older versions,
        # whose own pytest settings do not record coverage per test). Say what is true, and plant nothing.
        grade = ("the tests could not be graded: this run's coverage was not recorded per test"
                 " (add --cov-context=test to [box] pytest_args in .github/receipts.toml)")  # fmt: skip
        result = {"own_tests": own, "planted": [], "candidates": 0, "sampled": False, "gaps": [], "grade": grade,
                  "no_per_test_coverage": True}  # fmt: skip
        out.write_text(json.dumps(result, indent=1) + "\n")
        print(f"step 6: {grade}")
        return 0
    bugs, candidates, sampled = plan_planted_bugs(sources, changed_lines, project.limits.planted_bugs)
    run_new = box_tests_runner(box_cli, workdir, reruns)
    failing = {f["test"] for f in failures_from_report(chosen_report)} if chosen_report.exists() else set()
    planted = run_planted_bugs(bugs, workdir, lines, run_new, durations=durations, at_load=runs.at_load,
                               tests_of_file=runs.by_file, already_failing=failing)  # fmt: skip
    sampled = sampled or any(p["outcome"] == NOT_RUN_LIMIT for p in planted)
    gaps, grade = gaps_and_grade(changed_lines, lines, planted, own, sources, at_load=runs.at_load)
    result = {
        "own_tests": own,
        "planted": planted,
        "candidates": candidates,
        "sampled": sampled,
        "gaps": gaps,
        "grade": grade,
    }
    out.write_text(json.dumps(result, indent=1) + "\n")
    print(f"step 6: {grade}; {len(gaps)} gap(s){' (sampled)' if sampled else ''}")
    return 0


def _misses(args: argparse.Namespace) -> int:
    """Step 10.2 in the trial period: check every left-out test that failed in the full run."""
    out = args.run_dir / "misses.json"
    choice = json.loads((args.run_dir / "choice.json").read_text())
    full = args.run_dir / "full.xml"
    if choice.get("everything") or not full.exists():
        out.write_text(json.dumps({"checked": False, "misses": []}, indent=1) + "\n")
        print("every test was chosen, or there was no full run: no misses possible")
        return 0
    full_failures = [f["test"] for f in failures_from_report(full)]
    settings = args.settings.resolve()
    box_cli = [*RECEIPTS, "box", "--settings", str(settings)]
    new_dir = Path.cwd()
    (new_dir / ".receipts-reruns").mkdir(exist_ok=True)
    durations = _durations(args.record, full)  # each rerun's time limit is measured: the trial run's times
    run_new = box_runner(box_cli, new_dir, new_dir / ".receipts-reruns", durations)
    base_dir = old_code_dir(new_dir)
    run_old = None
    needs_old = any(f for f in full_failures)
    if needs_old and _prepare_old_code(choice["base"], base_dir, settings):
        (base_dir / ".receipts-reruns").mkdir(exist_ok=True)
        run_old = box_runner(box_cli, base_dir, base_dir / ".receipts-reruns", durations)
    results = find_misses(full_failures, choice, run_new, run_old)
    out.write_text(
        json.dumps({"checked": True, "full_failures": len(full_failures), "misses": results}, indent=1) + "\n"
    )
    confirmed = [r["test"] for r in results if r["miss"]]
    print(f"left-out tests that failed: {len(results)}; confirmed misses: {len(confirmed)}")
    return 0


def _find_merged_run(repo: str, commit: str, folder: Path) -> tuple[int | None, Path | None]:
    """The pull request merged as this commit, and its newest Receipts runs' files (downloaded into folder).

    The checks' files (receipts-run) come from its receipts-pr run, the AI's
    (receipts-think, into folder/think) from its receipts-ai run, each the newest
    finished one for the pull request's last commit (receipts.runs).
    """
    from receipts.runs import ARTIFACTS, fetch

    done = subprocess.run(["gh", "api", f"repos/{repo}/commits/{commit}/pulls"], capture_output=True, text=True, errors="replace",
                          check=False)  # fmt: skip
    pulls = json.loads(done.stdout or "[]") if done.returncode == 0 else []
    merged = [p for p in pulls if p.get("merged_at")]
    if not merged:
        return None, None
    pull = merged[0]
    downloads = folder.parent / f"{folder.name}-downloads"
    found = fetch(repo, pull["head"]["sha"], downloads)  # the same runs the publisher used for its comment
    if not found.get("pr", {}).get("files"):
        return pull["number"], None
    shutil.rmtree(folder, ignore_errors=True)
    shutil.copytree(downloads / ARTIFACTS["pr"], folder)
    if found.get("ai", {}).get("files"):
        shutil.copytree(downloads / ARTIFACTS["ai"], folder / "think")
    return pull["number"], folder if (folder / "choice.json").exists() else None


def _ledger(args: argparse.Namespace) -> int:
    """Step 10 after a merge: add this merge to the record of misses (misses.json in the record)."""
    previous_ledger = args.previous / "misses.json"
    ledger = json.loads(previous_ledger.read_text()) if previous_ledger.exists() else []
    previous_history = args.previous / "history.json"
    history = json.loads(previous_history.read_text()) if previous_history.exists() else []
    pull, run_dir = _find_merged_run(args.repo, args.commit, Path(args.download_dir))
    entry: dict = {"commit": args.commit, "pull_request": pull, "trial_misses": [], "after_merge_misses": []}
    if run_dir is None:
        entry["note"] = "no merged pull request with a Receipts run was found for this commit"
    else:
        choice = json.loads((run_dir / "choice.json").read_text())
        trial = run_dir / "misses.json"
        if trial.exists():
            found = json.loads(trial.read_text()).get("misses", [])
            entry["trial_misses"] = [m["test"] for m in found if m.get("miss")]
        entry["after_merge_misses"] = after_merge_misses(read_junit(args.junit), choice, history)
    if pull is not None:  # 10.4: objections, and what the merged code took from the suggestions
        from receipts.ledger import applied, objections

        done = subprocess.run(["gh", "api", f"repos/{args.repo}/issues/{pull}/comments?per_page=100"],
                              capture_output=True, text=True, errors="replace", check=False)  # fmt: skip
        entry["objections"] = objections(json.loads(done.stdout) if done.returncode == 0 else [])
        think_file = Path(args.download_dir) / "think" / "think.json"
        if think_file.exists():
            think = json.loads(think_file.read_text())
            root = Path(args.checkout)

            def read(path: str) -> str | None:
                file = (root / path).resolve()
                return (
                    file.read_text(errors="replace")
                    if file.is_file() and root.resolve() in file.parents
                    else None
                )

            entry.update(applied(think, lambda path: read(path) is not None, read))
    ledger = add_entry(ledger, entry)
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "misses.json").write_text(json.dumps(ledger, indent=1) + "\n")
    print(
        f"merge of pull request {pull}: trial misses {len(entry['trial_misses'])},"
        f" after-merge misses {len(entry['after_merge_misses'])}; record holds {len(ledger)} merges"
    )
    return 0


# One small call (a claim list, a sentence check, an explanation) may spend at most this much. Basis: such a
# call reads at most about 40,000 tokens (a pull request's and an issue's text are each at most 65,536
# characters on GitHub, and the change at most step 7's size limit) and writes about 2,000; at Claude Sonnet
# 5.5's list price ($2 and $10 per million, page 02) that is about $0.10, so $0.50 stops only a call gone wrong.
SMALL_CALL_USD = 0.5


def _fetch_issue(repo: str, number: str) -> str:
    """The linked issue's title and text, read with the job's read-only token; "" if it cannot be read."""
    done = subprocess.run(
        ["gh", "api", f"repos/{repo}/issues/{number}"],
        capture_output=True,
        text=True,
        errors="replace",
        check=False,
    )
    if done.returncode != 0:
        return ""
    issue = json.loads(done.stdout)
    return f"{issue.get('title') or ''}\n\n{issue.get('body') or ''}"[:6000]


def _box_ready(settings_file: Path, old_dir: Path):
    """Set up the box for the new and the old code once, the first time an AI step needs to run code."""
    state: dict[str, bool] = {}

    def prepare() -> None:
        if "ok" not in state:
            state["ok"] = _install_box(Path.cwd(), settings_file) and _install_box(old_dir, settings_file)
        if not state["ok"]:
            raise ModelError("the sealed box could not be set up for the new and the old code")

    return prepare


def _explainer(args, settings_file: Path, old_dir: Path, choice: dict, small, prepare):
    """Step 5.4's part: explanations from the model, checked by fixed rules and two calls run in the box."""
    from receipts.ai.explain import BoxProbe, Explainer
    from receipts.ai.write_tests import _test_source
    from receipts.measure import runners_by_line

    new_dir = Path.cwd()

    def read(path: str) -> str | None:
        file = new_dir / path
        return file.read_text(errors="replace") if file.is_file() else None

    changed_lines = {f["path"]: f["added_lines"] for f in choice.get("changed_files", [])
                     if f.get("kind") == "code" and f.get("added_lines")}  # fmt: skip
    by_line = runners_by_line(args.run_dir / "chosen.coverage", changed_lines)

    def lines_ran(test: str) -> list[str]:
        base = test.split("[")[0]
        found = []
        for path, lines in sorted(by_line.items()):
            text = (read(path) or "").splitlines()
            for line, tests in sorted(lines.items()):
                if any(t.split("[")[0] == base for t in tests):
                    found.append(f"{path}:{line}: {text[line - 1].strip() if line <= len(text) else ''}")
        return found

    return Explainer(
        model=small,
        probe=BoxProbe(
            box_cli=[*RECEIPTS, "box", "--settings", str(settings_file)], new_dir=new_dir, old_dir=old_dir
        ),
        read_source=read,
        lines_ran=lines_ran,
        test_code=lambda test: _test_source(read, test) or "",
        prepare=prepare,
    )


def _test_writing(args, settings_file: Path, settings, old_dir: Path, choice: dict, small, budget, prepare):
    """Step 7's parts, with the agent and the box runs; the box is set up only if tests are written."""
    from receipts.ai.agent import ClaudeAgent
    from receipts.ai.workspace import Runner
    from receipts.ai.write_tests import BoxCandidateRunner, TestWriting

    new_dir = Path.cwd()
    # "Together with the chosen tests": every test, when every test was chosen, named by the folders the
    # project's tests live in (learned from the test map), never by a folder name assumed here.
    test_map = None
    if args.record and (args.record / "test-map.json.gz").exists():
        with gzip.open(args.record / "test-map.json.gz", "rt") as handle:
            test_map = json.load(handle)
    from receipts.changes import folders_of_tests

    chosen = (
        sorted(folders_of_tests(test_map)) if choice.get("everything") else sorted(choice.get("targets", {}))
    )
    from receipts.measure import time_limit
    from receipts.record import read_durations

    chosen_report = args.run_dir / "chosen.xml"
    chosen_times = read_durations(chosen_report) if chosen_report.exists() else {}
    runner = BoxCandidateRunner(
        box_cli=[*RECEIPTS, "box", "--settings", str(settings_file)],
        new_dir=new_dir,
        old_dir=old_dir,
        chosen_targets=chosen,
        together_seconds=time_limit(sorted(chosen_times), chosen_times),
    )

    return TestWriting(
        new_dir=new_dir,
        record_dir=args.record if args.record and args.record.exists() else None,
        small_model=small,
        agent=ClaudeAgent(
            model=settings.ai.writer_model,
            budget=budget,
            allow_real_calls=args.real_calls,
            max_turns=settings.ai.turns,
        ),
        disclosure=settings.ai.disclosure,
        runner=Runner(
            on_new=runner.on_new, on_old=runner.on_old, lines_run=runner.lines_run, catches=runner.catches
        ),
        stable=runner.stable,
        together=runner.together,
        prepare=prepare,
    )


def _think(args: argparse.Namespace) -> int:
    """The AI job. Writes think.json in every case, so the publisher can say what happened."""
    from receipts.ai.job import JobInputs, JobParts, linked_issue, read_json, run_ai_job
    from receipts.ai.model import Budget, ClaudeModel

    args.out.mkdir(parents=True, exist_ok=True)
    out = args.out / "think.json"

    def stop(reason: str) -> int:
        out.write_text(json.dumps({"status": "not run", "reason": reason}, indent=1) + "\n")
        print(f"AI job not run: {reason}")
        return 0

    gate = read_json(args.run_dir / "gate.json", None)
    if isinstance(gate, dict) and gate.get("run") is False:
        return stop(f"Receipts did not start on this pull request: {str(gate.get('reason', ''))[:300]}")
    choice = read_json(args.run_dir / "choice.json", None)
    if not isinstance(choice, dict) or "base" not in choice:
        return stop("the run job's files could not be read")
    old_dir = (args.old_code or old_code_dir(Path.cwd())).resolve()
    if not _old_worktree(choice["base"], old_dir):
        return stop("the main code the pull request starts from could not be checked out")
    settings_file = old_dir / ".github" / "receipts.toml"
    if not settings_file.exists():
        return stop("the main code has no Receipts settings file")
    # Settings come from the main code, never from the pull request (see receipts.ai.job).
    settings = load_settings(settings_file)
    event = json.loads(args.event.read_text())
    pull = event.get("pull_request") or {}
    issue_number = linked_issue(pull.get("body") or "")
    issue_text = _fetch_issue(args.repo, issue_number) if issue_number and args.repo else ""

    # Page 02: a limit for each pull request AND a limit for each day (all pull requests together). The day's
    # spend is kept by the publisher next to the failure memory; this job only reads it.
    from datetime import date

    from receipts.memory import spent_today

    spend = json.loads(args.spend_file.read_text()) if args.spend_file and args.spend_file.exists() else {}
    daily = args.daily_limit if args.daily_limit is not None else settings.ai.budget_per_day
    per_pull = args.budget if args.budget is not None else settings.ai.budget_per_pull_request
    left_today = max(0.0, daily - spent_today(spend, date.today().isoformat()))
    if args.real_calls and left_today <= 0:
        return stop(f"today's AI limit of ${daily:.2f} for all pull requests is reached")
    budget = Budget(limit_usd=min(per_pull, left_today))
    # One small call may spend at most SMALL_CALL_USD (it is also held to what is left of the budget).
    small = ClaudeModel(
        model=settings.ai.small_model,
        max_budget_usd=SMALL_CALL_USD,
        allow_real_calls=args.real_calls,
        budget=budget,
    )
    inputs = JobInputs(
        run_dir=args.run_dir,
        new_dir=Path.cwd(),
        old_dir=old_dir,
        record_dir=args.record if args.record and args.record.exists() else None,
        settings=settings,
        pull={"title": pull.get("title"), "body": pull.get("body"), "number": pull.get("number")},
        issue_text=issue_text,
        issue_number=issue_number,
    )
    prepare = _box_ready(settings_file, old_dir)
    writing = _test_writing(args, settings_file, settings, old_dir, choice, small, budget, prepare)
    explainer = _explainer(args, settings_file, old_dir, choice, small, prepare)
    parts = JobParts(
        small_model=small,
        budget=budget,
        explain=explainer.explain,
        write_round=writing.write_round,
        check_round=writing.check_round,
    )
    result = run_ai_job(inputs, parts, real_calls=args.real_calls)
    result["status"] = "ran"
    out.write_text(json.dumps(result, indent=1) + "\n")
    print(f"AI job: steps {result['log']}; note: {result['note'].get('status')}; cost ${result['cost_usd']}")
    return 0


def _start(args: argparse.Namespace) -> int:
    """Whether Receipts runs on this pull request ([start] settings); writes gate.json and the job's output."""
    from receipts.settings import SettingsError, parse_settings
    from receipts.start import should_start

    event = json.loads(args.event.read_text()) if args.event.exists() else {}
    pull = event.get("pull_request") or {}
    base = _commit_of(args.base) or ""
    # The [start] settings come from the main code (the old code), so a pull request cannot switch Receipts
    # off for itself; only a pull request that adds Receipts to a project has none there, and uses its own.
    shown = subprocess.run(["git", "show", f"{base}:{args.settings.as_posix()}"], capture_output=True, text=True, errors="replace",
                           check=False) if base else None  # fmt: skip
    try:
        settings = parse_settings(shown.stdout) if shown is not None and shown.returncode == 0 else None
    except (SettingsError, ValueError):
        settings = None
    settings = settings or load_settings(args.settings)
    # Both names of a moved file count ("--no-renames"); -z gives every name exactly, never quoted.
    diff = subprocess.run(["git", "diff", "-z", "--name-only", "--no-renames", base, "HEAD"], capture_output=True,
                          text=True, errors="replace", check=False) if base else None  # fmt: skip
    changed = [n for n in diff.stdout.split("\0") if n] if diff is not None and diff.returncode == 0 else []
    run, reason = should_start(settings.start, pull, changed, action=str(event.get("action", "")),
                               added_label=str((event.get("label") or {}).get("name", "")))  # fmt: skip
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "gate.json").write_text(json.dumps({"run": run, "reason": reason}) + "\n")
    if args.github_output:
        with Path(args.github_output).open("a") as handle:
            handle.write(f"run={'true' if run else 'false'}\n")
    print(f"Receipts {'runs' if run else 'does not run'} on this pull request: {reason}")
    return 0


def _fingerprint(args: argparse.Namespace) -> int:
    """A hash of everything that can change this pull request's results (receipts.runs.code_fingerprint)."""
    from receipts.runs import code_fingerprint

    map_file = args.record / "test-map.json.gz"
    test_map = None
    if map_file.exists():
        with gzip.open(map_file, "rt") as handle:
            test_map = json.load(handle)
    value = code_fingerprint(Path("."), load_settings(args.settings), test_map, args.salt)
    if args.github_output:
        with Path(args.github_output).open("a") as handle:
            handle.write(f"fingerprint={value}\n")
    print(value)
    return 0


def _fetch(args: argparse.Namespace) -> int:
    """Download this commit's newest finished Receipts runs' files (waiting for one workflow first, if asked)."""
    from receipts.runs import fetch, wait_for

    if args.wait_for and wait_for(args.repo, args.head_sha, args.wait_for, minutes=args.minutes) is None:
        print(f"{args.wait_for} did not finish for {args.head_sha} within {args.minutes} minutes")
        return 1
    found = fetch(args.repo, args.head_sha, args.out)
    (args.out / "runs.json").write_text(json.dumps(found, indent=1) + "\n")
    print(json.dumps(found))
    return 0


def _setup(args: argparse.Namespace) -> int:
    """Propose .github/receipts.toml from the project's own files; print it, or write it if there is none."""
    from receipts.setup import propose

    text = propose(args.root)
    target = args.root / ".github" / "receipts.toml"
    if not args.write:
        print(text, end="")
        return 0
    if target.exists():
        print(f"{target} already exists: nothing written (the proposal is printed below)\n")
        print(text, end="")
        return 1
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text)
    print(f"wrote {target}: read every line and correct it before use")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="receipts")
    commands = parser.add_subparsers(dest="command", required=True)

    record = commands.add_parser("record", help="step 1: build the test map and the history from a full run")
    record.add_argument("--coverage", type=Path, required=True, help="coverage file recorded per test")
    record.add_argument("--junit", type=Path, required=True, help="JUnit report of the same run")
    record.add_argument("--root", type=Path, required=True, help="the project's checked-out folder")
    record.add_argument(
        "--package-prefix", help="the package folder (default: the settings file's package_prefix)"
    )
    record.add_argument("--settings", type=Path, default=Path(".github/receipts.toml"))
    record.add_argument("--seconds", type=int, help="how long the full run took (the comment shows it)")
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
    choose.add_argument("--base", help="the old code: the main commit the pull request starts from (in the pull "
                        "request workflow, HEAD^1 of GitHub's trial merge; default: where the head meets the test "
                        "map's commit)")  # fmt: skip
    choose.add_argument("--head", default="HEAD", help="the pull request's commit")
    choose.add_argument("--widen", type=int, default=0, help="widening after a miss: 0, 1 or 2 (step 10)")
    choose.add_argument("--out", type=Path, required=True, help="folder to write choice.json into")
    choose.set_defaults(handler=_choose)

    investigate_cmd = commands.add_parser(
        "investigate", help="step 5, first half: evidence and verdict per failure"
    )
    investigate_cmd.add_argument("--settings", type=Path, default=Path(".github/receipts.toml"))
    investigate_cmd.add_argument(
        "--run-dir", type=Path, required=True, help="folder with choice.json and chosen.xml"
    )
    investigate_cmd.add_argument("--record", type=Path, required=True, help="folder with history.json")
    investigate_cmd.set_defaults(handler=_investigate)

    publish = commands.add_parser("publish", help="step 9: build the comment and post it (the publisher job)")
    publish.add_argument("--run-dir", type=Path, help="the run job's files (downloaded artifact)")
    publish.add_argument(
        "--from-github", default="", help="a folder: find and download this commit's runs there"
    )
    publish.add_argument("--repo", required=True, help="owner/name of the repository")
    publish.add_argument("--head-sha", required=True, help="GitHub's own record of the run's commit")
    publish.add_argument("--head-branch", default="", help="GitHub's own record of the run's branch")
    publish.add_argument("--head-owner", default="", help="owner of the repository the branch is in")
    publish.add_argument("--run-url", default="", help="link to the run, shown in the footer")
    publish.add_argument("--think-dir", type=Path, help="the AI job's files (think.json), if it ran")
    publish.add_argument("--record", type=Path, help="the main code's record (misses.json: step 10's record)")
    publish.add_argument("--run-id", default="", help="the run's id, to link each number to its step's log")
    publish.add_argument(
        "--run-started", default="", help="when the run started (workflow_run.run_started_at)"
    )
    publish.add_argument(
        "--memory-in", type=Path, help="folder with the failure memory (memory.json), if any"
    )
    publish.add_argument("--memory-out", type=Path, help="folder to write the updated failure memory into")
    publish.add_argument("--summary", default="", help="file for the run's summary (GITHUB_STEP_SUMMARY)")
    publish.add_argument("--out", type=Path, help="also write the comment to this file")
    publish.add_argument("--dry-run", action="store_true", help="print the comment instead of posting it")
    publish.set_defaults(handler=_publish)

    measure = commands.add_parser("measure", help="step 6: plant small bugs in the changed lines (no AI)")
    measure.add_argument("--settings", type=Path, default=Path(".github/receipts.toml"))
    measure.add_argument("--run-dir", type=Path, required=True, help="folder with choice.json and chosen.xml")
    measure.set_defaults(handler=_measure)

    misses_cmd = commands.add_parser(
        "misses", help="step 10, trial period: confirm left-out tests that failed"
    )
    misses_cmd.add_argument("--settings", type=Path, default=Path(".github/receipts.toml"))
    misses_cmd.add_argument(
        "--run-dir", type=Path, required=True, help="folder with choice.json and full.xml"
    )
    misses_cmd.add_argument("--record", type=Path, default=Path("record"),
                            help="the main code's record (its test times, for the reruns' time limits)")  # fmt: skip
    misses_cmd.set_defaults(handler=_misses)

    ledger_cmd = commands.add_parser(
        "ledger", help="step 10 after a merge: add this merge to the record of misses"
    )
    ledger_cmd.add_argument("--previous", type=Path, required=True, help="the previous record folder")
    ledger_cmd.add_argument("--out", type=Path, required=True, help="the new record folder")
    ledger_cmd.add_argument("--junit", type=Path, required=True, help="the after-merge full run's report")
    ledger_cmd.add_argument("--commit", required=True)
    ledger_cmd.add_argument("--repo", required=True)
    ledger_cmd.add_argument(
        "--download-dir", default="merged-pr-run", help="where the merged PR's run is saved"
    )
    ledger_cmd.add_argument(
        "--checkout", default=".", help="the merged main code (to see which suggestions it took)"
    )
    ledger_cmd.set_defaults(handler=_ledger)

    think = commands.add_parser("think", help="the AI job: steps 5.4, 7 and 8 (no real call unless asked)")
    think.add_argument(
        "--run-dir", type=Path, required=True, help="the run job's files (downloaded artifact)"
    )
    think.add_argument("--record", type=Path, help="step 1's record folder (the test map)")
    think.add_argument(
        "--old-code", type=Path, default=None, help="where the main code goes (default: next to the checkout)"
    )
    think.add_argument("--event", type=Path, required=True, help="the pull request event (GITHUB_EVENT_PATH)")
    think.add_argument("--repo", default="", help="owner/name, to read the linked issue")
    think.add_argument(
        "--budget", type=float, help="dollars this pull request may spend (default: settings [ai])"
    )
    think.add_argument("--real-calls", action="store_true", help="allow real model calls (off by default)")
    think.add_argument(
        "--spend-file", type=Path, help="the day's AI spend so far (spend.json, from the publisher)"
    )
    think.add_argument(
        "--daily-limit", type=float, help="dollars per day, all pull requests (default: settings [ai])"
    )
    think.add_argument("--out", type=Path, required=True, help="folder to write think.json into")
    think.set_defaults(handler=_think)

    start = commands.add_parser("start", help="whether Receipts runs on this pull request ([start] settings)")
    start.add_argument("--settings", type=Path, default=Path(".github/receipts.toml"))
    start.add_argument("--event", type=Path, required=True, help="the pull request event (GITHUB_EVENT_PATH)")
    start.add_argument("--base", default="HEAD^1", help="the old code: its [start] settings and the changed files"
                       " are read against it (default: HEAD^1, the main code in GitHub's trial merge)")  # fmt: skip
    start.add_argument("--out", type=Path, required=True, help="folder to write gate.json into")
    start.add_argument("--github-output", default="", help="the job's output file (GITHUB_OUTPUT)")
    start.set_defaults(handler=_start)

    fingerprint = commands.add_parser("fingerprint", help="a hash of everything that can change the results")
    fingerprint.add_argument("--settings", type=Path, default=Path(".github/receipts.toml"))
    fingerprint.add_argument("--record", type=Path, required=True, help="step 1's record folder")
    fingerprint.add_argument("--salt", default="", help="Receipts' own version (the pinned source)")
    fingerprint.add_argument("--github-output", default="", help="the job's output file (GITHUB_OUTPUT)")
    fingerprint.set_defaults(handler=_fingerprint)

    fetch_cmd = commands.add_parser("fetch", help="download this commit's newest Receipts runs' files")
    fetch_cmd.add_argument("--repo", required=True)
    fetch_cmd.add_argument("--head-sha", required=True)
    fetch_cmd.add_argument("--out", type=Path, required=True)
    fetch_cmd.add_argument("--wait-for", default="", help="first wait for this workflow's run to finish")
    fetch_cmd.add_argument("--minutes", type=int, default=60, help="how long to wait")
    fetch_cmd.set_defaults(handler=_fetch)

    setup = commands.add_parser("setup", help="propose .github/receipts.toml from the project's own files")
    setup.add_argument("--root", type=Path, default=Path("."), help="the project's checked-out folder")
    setup.add_argument("--write", action="store_true", help="write the file (never over an existing one)")
    setup.set_defaults(handler=_setup)

    # `receipts box install | pytest [args...] | freeze --out FILE`
    # The sealed box (receipts.box), configured by the project's .github/receipts.toml.
    box = commands.add_parser("box", help="run the project's install or tests inside the sealed box")
    box.add_argument("--settings", type=Path, default=Path(".github/receipts.toml"), help="the settings file")
    box_actions = box.add_subparsers(dest="box_action", required=True)
    box_actions.add_parser("install", help="install the test packages into .venv (network on, no secrets)")
    run_python = box_actions.add_parser(
        "python", help="run one Python file in the box (no network, no secrets)"
    )
    run_python.add_argument("script", help="the file to run, inside the checked-out folder")
    run_python.add_argument("script_args", nargs=argparse.REMAINDER, help="arguments for the file")
    run_tests = box_actions.add_parser("pytest", help="run pytest in the box (no network, no secrets)")
    run_tests.add_argument("--time-limit", type=int, default=0, help="seconds before pytest is stopped")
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
        command = pytest_command(settings.box, extra, layout=layout, time_limit=args.time_limit or None)
        return run_box(command).returncode
    if args.box_action == "python":
        extra = [a for a in args.script_args if a != "--"]
        return run_box(python_command(settings.box, args.script, extra, layout=layout)).returncode
    completed = run_box(freeze_command(settings.box, layout=layout), capture=True)
    args.out.write_text(completed.stdout)
    return completed.returncode


if __name__ == "__main__":
    sys.exit(main())

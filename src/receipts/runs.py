"""Finding a pull request's Receipts runs on GitHub, and a fingerprint of its code (for reusing results).

WHAT this file does
    - `finished_runs(runs)` / `newest_runs(runs)`: from GitHub's list of runs for
      one commit, the finished runs of each of Receipts' workflows, newest first
      ("receipts-pr", the checks without AI; "receipts-ai", the AI job).
    - `fetch(repo, head_sha, out)`: downloads, for each workflow, the files of
      the newest finished run that has results ("receipts-run", "receipts-think")
      into a folder, as data, and says which runs they came from (their ids,
      links and start times, from GitHub's own record). A run without results
      (Receipts did not start on it, for example when only a label was added,
      or it was cancelled before keeping its files) never hides an earlier run
      of the same commit that has them.
    - `wait_for(repo, head_sha, workflow)`: waits until every run of a workflow
      for this commit has finished (the AI job waits for the checks without AI).
    - `code_fingerprint(...)`: one hash of everything that can change a result:
      every file except those no test reads, the record the choice used,
      Receipts' own version and the settings. Two pushes with the same
      fingerprint get the same results, so the second reuses the first's.

WHY it exists
    Page 02: steps 2 to 6 give the fast signal and the comment follows when the
    AI is done; and "results are reused when the code did not change". Keeping
    the AI job in its own workflow means the publisher posts twice (first the
    checks, then the full comment), and each time it must find both runs' files.

WHY this particular way
    - Runs are found from GitHub's own record for the exact commit, never from a
      number inside the files; whichever publisher runs last posts everything
      that exists, so the order in which they finish does not matter.
    - The fingerprint lists files with git (their content hashes), so it reads no
      file of the pull request and runs nothing.

EXAMPLE
    found = fetch("o/r", head_sha, Path("fetched"))
    found["pr"]["url"] -> "https://github.com/o/r/actions/runs/123"
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from receipts.changes import NO_TESTS, file_kind, folders_of_tests
from receipts.settings import Settings

WORKFLOWS = {"pr": "receipts-pr", "ai": "receipts-ai"}
ARTIFACTS = {"pr": "receipts-run", "ai": "receipts-think"}


def _gh(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["gh", *args], capture_output=True, text=True, errors="replace", check=False)


def runs_for(repo: str, head_sha: str) -> list[dict[str, Any]]:
    done = _gh("api", f"repos/{repo}/actions/runs?head_sha={head_sha}&per_page=100")
    return json.loads(done.stdout).get("workflow_runs", []) if done.returncode == 0 else []


def _newest_first(run: dict[str, Any]) -> tuple[int, int]:
    return (-int(run.get("run_number") or 0), -int(run.get("run_attempt") or 0))


def finished_runs(runs: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """The finished runs of each workflow, newest first (by GitHub's run number, then attempt)."""
    found: dict[str, list[dict[str, Any]]] = {}
    for key, name in WORKFLOWS.items():
        finished = [r for r in runs if r.get("name") == name and r.get("status") == "completed"]
        if finished:
            found[key] = sorted(finished, key=_newest_first)
    return found


def newest_runs(runs: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """The newest finished run of each workflow."""
    return {key: candidates[0] for key, candidates in finished_runs(runs).items()}


def has_results(key: str, folder: Path) -> bool:
    """Whether downloaded files hold a run's results: for the checks, that Receipts started on it (gate.json)."""
    if key != "pr":
        return True
    gate = folder / "gate.json"
    try:
        return not gate.exists() or json.loads(gate.read_text()).get("run") is not False
    except (OSError, ValueError):
        return (
            True  # an unreadable gate does not hide the run's other files; the publisher reads them as data
        )


def _download(repo: str, run: dict[str, Any], key: str, folder: Path) -> bool:
    shutil.rmtree(folder, ignore_errors=True)  # only this tool's own download folder, emptied before each try
    done = _gh("run", "download", str(run["id"]), "--repo", repo, "-n", ARTIFACTS[key], "-D", str(folder))
    return done.returncode == 0


def fetch(repo: str, head_sha: str, out: Path) -> dict[str, Any]:
    """Download, per workflow, the newest finished run's files that hold results; returns what was found."""
    result: dict[str, Any] = {}
    for key, candidates in finished_runs(runs_for(repo, head_sha)).items():
        folder = out / ARTIFACTS[key]
        chosen, files = None, False
        for run in candidates:
            if _download(repo, run, key, folder) and has_results(key, folder):
                chosen, files = run, True
                break
        if chosen is None:  # no run with results: the newest, as it is (e.g. Receipts did not start on it)
            chosen = candidates[0]
            files = _download(repo, chosen, key, folder)
        result[key] = {"id": chosen["id"], "url": chosen.get("html_url", ""), "started": chosen.get("run_started_at", ""),
                       "conclusion": chosen.get("conclusion"), "files": files}  # fmt: skip
    return result


def wait_for(
    repo: str, head_sha: str, workflow: str, *, minutes: int, every: int = 30, clock: Any = time.monotonic
) -> dict[str, Any] | None:
    """Wait until every run of the workflow for this commit has finished; the newest, or None past `minutes`.

    Every run, not just one: an older run of the same commit (one that did not start, say) may already have
    finished while the run of this very event is still going.
    """
    deadline = clock() + minutes * 60
    while True:
        runs = [r for r in runs_for(repo, head_sha) if r.get("name") == workflow]
        if runs and all(r.get("status") == "completed" for r in runs):
            return min(runs, key=_newest_first)
        if clock() >= deadline:
            return None
        time.sleep(every)


def code_fingerprint(root: Path, settings: Settings, test_map: dict[str, Any] | None, salt: str) -> str:
    """A hash of everything that can change a result; the files no test reads are left out."""
    done = subprocess.run(  # -z: names exactly as they are, never quoted
        ["git", "-C", str(root), "ls-files", "-s", "-z"],
        capture_output=True,
        text=True,
        errors="replace",
        check=True,
    )
    folders = folders_of_tests(test_map)
    digest = hashlib.sha256()
    for line in sorted(entry for entry in done.stdout.split("\0") if entry):
        meta, _, path = line.partition("\t")
        kind = file_kind(path, settings.package_prefix, run_everything=settings.run_everything,
                         no_tests_read=settings.no_tests_read, test_folders=folders)  # fmt: skip
        if kind != NO_TESTS:
            digest.update(f"{meta.split()[1]} {path}\n".encode())
    digest.update(f"record {(test_map or {}).get('commit', 'none')}\n".encode())
    digest.update(f"receipts {salt}\n".encode())
    return digest.hexdigest()

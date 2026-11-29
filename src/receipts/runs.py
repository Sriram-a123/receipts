"""Finding a pull request's Receipts runs on GitHub, and a fingerprint of its code (for reusing results).

WHAT this file does
    - `newest_runs(runs)`: from GitHub's list of runs for one commit, the newest
      finished run of each of Receipts' workflows ("receipts-pr", the checks
      without AI; "receipts-ai", the AI job).
    - `fetch(repo, head_sha, out)`: downloads those runs' files ("receipts-run",
      "receipts-think") into a folder, as data, and says which runs they came
      from (their ids, links and start times, from GitHub's own record).
    - `wait_for(repo, head_sha, workflow)`: waits until a workflow's run for this
      commit has finished (the AI job waits for the checks without AI).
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
import subprocess
import time
from pathlib import Path
from typing import Any

from receipts.changes import NO_TESTS, file_kind, folders_of_tests
from receipts.settings import Settings

WORKFLOWS = {"pr": "receipts-pr", "ai": "receipts-ai"}
ARTIFACTS = {"pr": "receipts-run", "ai": "receipts-think"}


def _gh(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["gh", *args], capture_output=True, text=True, check=False)


def runs_for(repo: str, head_sha: str) -> list[dict[str, Any]]:
    done = _gh("api", f"repos/{repo}/actions/runs?head_sha={head_sha}&per_page=100")
    return json.loads(done.stdout).get("workflow_runs", []) if done.returncode == 0 else []


def newest_runs(runs: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """The newest finished run of each workflow (by GitHub's run number)."""
    found: dict[str, dict[str, Any]] = {}
    for key, name in WORKFLOWS.items():
        finished = [r for r in runs if r.get("name") == name and r.get("status") == "completed"]
        if finished:
            found[key] = max(finished, key=lambda r: (r.get("run_number", 0), r.get("run_attempt", 0)))
    return found


def fetch(repo: str, head_sha: str, out: Path) -> dict[str, Any]:
    """Download the newest finished runs' files for this commit; returns what was found."""
    found = newest_runs(runs_for(repo, head_sha))
    result: dict[str, Any] = {}
    for key, run in found.items():
        folder = out / ARTIFACTS[key]
        done = _gh("run", "download", str(run["id"]), "--repo", repo, "-n", ARTIFACTS[key], "-D", str(folder))
        result[key] = {"id": run["id"], "url": run.get("html_url", ""), "started": run.get("run_started_at", ""),
                       "conclusion": run.get("conclusion"), "files": done.returncode == 0}  # fmt: skip
    return result


def wait_for(
    repo: str, head_sha: str, workflow: str, *, minutes: int, every: int = 30, clock: Any = time.monotonic
) -> dict[str, Any] | None:
    """The workflow's newest finished run for this commit, waiting up to `minutes`; None if it never finished."""
    deadline = clock() + minutes * 60
    while True:
        key = next(k for k, name in WORKFLOWS.items() if name == workflow)
        run = newest_runs(runs_for(repo, head_sha)).get(key)
        if run is not None:
            return run
        if clock() >= deadline:
            return None
        time.sleep(every)


def code_fingerprint(root: Path, settings: Settings, test_map: dict[str, Any] | None, salt: str) -> str:
    """A hash of everything that can change a result; the files no test reads are left out."""
    done = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-s"], capture_output=True, text=True, check=True
    )
    folders = folders_of_tests(test_map)
    digest = hashlib.sha256()
    for line in sorted(done.stdout.splitlines()):
        meta, _, path = line.partition("\t")
        kind = file_kind(path, settings.package_prefix, run_everything=settings.run_everything,
                         no_tests_read=settings.no_tests_read, test_folders=folders)  # fmt: skip
        if kind != NO_TESTS:
            digest.update(f"{meta.split()[1]} {path}\n".encode())
    digest.update(f"record {(test_map or {}).get('commit', 'none')}\n".encode())
    digest.update(f"receipts {salt}\n".encode())
    return digest.hexdigest()

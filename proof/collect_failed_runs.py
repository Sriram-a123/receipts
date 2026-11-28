"""Copy aiohttp's recent CI runs on its main branch, with the logs of failed jobs.

WHAT this script does
    1. Lists every run of aiohttp's "CI" workflow (ci-cd.yml) on the master
       branch that GitHub still keeps, and writes one line per run to
       runs.jsonl: run id, number of attempts, conclusion, event, commit, date.
    2. For every run that failed, or was re-run (see receipts.ci_copy), saves:
         <run id>/attempt-<n>.json           the attempt's record
         <run id>/attempt-<n>-jobs.json      the jobs of that attempt
         <run id>/attempt-<n>-job-<id>.log   the log of each failed job
         <run id>/summary.json               "intermittent", "failed" or "passed"

WHY it exists
    The proof checks Receipts' failure verdicts against real failures whose
    cause is already known (a failure that passed when GitHub re-ran the same
    commit is a real flaky case). The same logs are the only input of the
    plain-AI comparison for failure explanations. GitHub deletes logs after at
    most 90 days, so this runs first, before anything else in the build.

WHY this particular way
    - Read-only: every request is a GET through receipts.gh (the `gh` command),
      on public data. Nothing is posted to aiohttp or anywhere else.
    - Resumable: a run whose summary.json already exists is skipped, so the
      script can be stopped and started again without fetching twice.
    - The output folder is outside the git repository (the logs are large and
      are aiohttp's data); the proof later publishes only what it needs.

EXAMPLE
    uv run python proof/collect_failed_runs.py --out ~/code/receipts-data/aiohttp-ci
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from receipts.ci_copy import classify_attempts, failed_jobs, needs_copy
from receipts.gh import GitHubReadError, gh_get, gh_get_text

REPO = "aio-libs/aiohttp"
WORKFLOW = "ci-cd.yml"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, required=True, help="folder for the copied runs")
    args = parser.parse_args()
    out: Path = args.out.expanduser()
    out.mkdir(parents=True, exist_ok=True)

    runs = gh_get(
        f"repos/{REPO}/actions/workflows/{WORKFLOW}/runs?branch=master&per_page=100",
        paginate=True,
        items_key="workflow_runs",
    )
    with (out / "runs.jsonl").open("w") as index:
        for run in runs:
            index.write(
                json.dumps(
                    {
                        "id": run["id"],
                        "run_attempt": run["run_attempt"],
                        "conclusion": run["conclusion"],
                        "event": run["event"],
                        "head_sha": run["head_sha"],
                        "created_at": run["created_at"],
                    }
                )
                + "\n"
            )
    to_copy = [run for run in runs if needs_copy(run)]
    print(f"{len(runs)} CI runs on master kept by GitHub; {len(to_copy)} failed or re-run", flush=True)

    for count, run in enumerate(to_copy, start=1):
        folder = out / str(run["id"])
        if (folder / "summary.json").exists():
            continue
        folder.mkdir(exist_ok=True)
        conclusions: list[str | None] = []
        logs_saved = 0
        for attempt in range(1, run["run_attempt"] + 1):
            base = f"repos/{REPO}/actions/runs/{run['id']}/attempts/{attempt}"
            try:
                record = gh_get(base)
                jobs = gh_get(f"{base}/jobs?per_page=100", paginate=True, items_key="jobs")
            except GitHubReadError as error:
                print(f"  run {run['id']} attempt {attempt}: {error}", flush=True)
                conclusions.append(None)
                continue
            conclusions.append(record.get("conclusion"))
            (folder / f"attempt-{attempt}.json").write_text(json.dumps(record, indent=1))
            (folder / f"attempt-{attempt}-jobs.json").write_text(json.dumps(jobs, indent=1))
            for job in failed_jobs(jobs):
                try:
                    log = gh_get_text(f"repos/{REPO}/actions/jobs/{job['id']}/logs")
                except GitHubReadError as error:
                    print(f"  job {job['id']}: log not available ({error})", flush=True)
                    continue
                (folder / f"attempt-{attempt}-job-{job['id']}.log").write_text(log)
                logs_saved += 1
        summary = {
            "run_id": run["id"],
            "head_sha": run["head_sha"],
            "event": run["event"],
            "created_at": run["created_at"],
            "attempt_conclusions": conclusions,
            "kind": classify_attempts(conclusions),
            "failed_job_logs": logs_saved,
        }
        (folder / "summary.json").write_text(json.dumps(summary, indent=1))
        print(
            f"[{count}/{len(to_copy)}] run {run['id']}: {summary['kind']}, {logs_saved} failed-job logs",
            flush=True,
        )
    print("done", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())

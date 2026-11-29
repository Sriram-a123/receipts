"""Step 9, "Post one comment": turn a run's files into one comment and post it.

WHAT this file does
    - `load_run(folder)` reads the files the run job kept (choice.json,
      investigation.json, the JUnit reports, timings.txt) as DATA, checking their
      shape and size first.
    - The comment itself is laid out by receipts.comment.
    - `run_facts(...)`, `author_can_write(...)`: what GitHub's own record says
      about the run (a link to each step's log, when the checks ended) and about
      the author.
    - `find_pull_request(...)` finds the pull request the run belongs to.
    - `post_or_update(...)` posts the comment, or edits Receipts' earlier comment
      on the same pull request, so there is only ever one.

WHY it exists
    Only now does anything become visible. Everything before this runs silently;
    a developer sees one comment, and a reviewer can click through to the runs.

WHY this particular way (page 02, step 9; the design's security section)
    - This code runs in the publisher job, which holds the ONLY token that can
      write to the pull request, and never checks out or runs the pull request's
      code. The run's files were produced by code the pull request controls, so
      they are treated as untrusted data: size-capped, shape-checked, and every
      piece of their text is escaped before it enters the comment.
    - The pull request is found from GitHub's own record of the finished run
      (its commit, branch and repository), never from a number written in the
      run's files: on a stranger's pull request those files could name somebody
      else's pull request. Exactly one open pull request must match, or nothing
      is posted.
    - Mentions ("@name") are defused and links are not taken from the files, so
      a comment can never notify people or point elsewhere because of what a
      pull request wrote into a test name or an error message.
    - One comment per pull request, found by an invisible marker, edited in place
      on every new push.

EXAMPLE
    run = load_run(Path("receipts-run"))
    body = receipts.comment.render(run, Context(run_url="https://github.com/o/r/actions/runs/1", head_sha="3f9c2ab"))
"""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from receipts.comment import MARKER
from receipts.record import node_id

# A run's files are refused above this size. Basis: the largest file read here, the JUnit report of aiohttp's
# full run, was 4.5 MB for 5,620 passing tests (29 Nov 2026); 20 MB leaves room for long error texts and still
# refuses a file grown on purpose to slow the publisher down.
MAX_FILE_BYTES = 20_000_000


class RunFilesError(ValueError):
    """A run's files are missing, too large or of the wrong shape: nothing is posted."""


@dataclass
class TestCounts:
    __test__ = False  # not a pytest test class, despite its name

    total: int = 0
    passed: int = 0
    failed: int = 0
    skipped: int = 0
    failed_tests: list[str] = field(default_factory=list)
    all_tests: list[str] = field(default_factory=list)


@dataclass
class RunResults:
    choice: dict[str, Any]
    chosen: TestCounts
    full: TestCounts | None
    investigation: list[dict[str, Any]]
    timings: dict[str, int]
    misses: list[dict[str, Any]] = field(default_factory=list)
    think: dict[str, Any] | None = None  # the AI job's result (think.json), when that job ran
    measure: dict[str, Any] | None = None  # step 6's result (measure.json), when it ran
    investigation_switched_off: bool = False  # [parts] failures = false


def _read_json(path: Path) -> Any:
    if not path.exists():
        raise RunFilesError(f"{path.name} is missing")
    if path.stat().st_size > MAX_FILE_BYTES:
        raise RunFilesError(f"{path.name} is larger than allowed")
    return json.loads(path.read_text())


def _count(report: Path) -> TestCounts:
    if path_too_large(report):
        raise RunFilesError(f"{report.name} is larger than allowed")
    counts = TestCounts()
    for testcase in ElementTree.parse(report).iter("testcase"):
        counts.total += 1
        counts.all_tests.append(node_id(testcase))
        tags = {child.tag for child in testcase}
        if tags & {"failure", "error"}:
            counts.failed += 1
            counts.failed_tests.append(node_id(testcase))
        elif "skipped" in tags:
            counts.skipped += 1
        else:
            counts.passed += 1
    return counts


def path_too_large(path: Path) -> bool:
    return path.stat().st_size > MAX_FILE_BYTES


def load_think(folder: Path | None) -> dict[str, Any] | None:
    """The AI job's think.json, as data; None when the AI job did not run (switched off, or no file)."""
    if folder is None or not (folder / "think.json").exists():
        return None
    think = _read_json(folder / "think.json")
    if not isinstance(think, dict):
        raise RunFilesError("think.json has the wrong shape")
    return think


def load_run(folder: Path, think_folder: Path | None = None) -> RunResults:
    """Read and check the run job's files; raise RunFilesError if anything is wrong."""
    choice = _read_json(folder / "choice.json")
    if not isinstance(choice, dict) or not isinstance(choice.get("targets"), dict):
        raise RunFilesError("choice.json has the wrong shape")
    chosen_report = folder / "chosen.xml"
    if not chosen_report.exists():
        raise RunFilesError("chosen.xml is missing")
    full_report = folder / "full.xml"
    investigation_file = folder / "investigation.json"
    investigation_data = _read_json(investigation_file) if investigation_file.exists() else {}
    if not isinstance(investigation_data, dict) or not isinstance(
        investigation_data.get("failures", []), list
    ):
        raise RunFilesError("investigation.json has the wrong shape")
    investigation = investigation_data.get("failures", [])
    timings: dict[str, int] = {}
    timings_file = folder / "timings.txt"
    if timings_file.exists() and not path_too_large(timings_file):
        for line in timings_file.read_text().splitlines():
            key, _, value = line.partition("=")
            if re.fullmatch(r"[a-z_]+", key) and value.strip().lstrip("-").isdigit():
                timings[key] = int(value)
    misses_file = folder / "misses.json"
    misses = _read_json(misses_file).get("misses", []) if misses_file.exists() else []
    if not isinstance(misses, list):
        raise RunFilesError("misses.json has the wrong shape")
    measure = _read_json(folder / "measure.json") if (folder / "measure.json").exists() else None
    if measure is not None and not isinstance(measure, dict):
        raise RunFilesError("measure.json has the wrong shape")
    return RunResults(
        measure=measure,
        think=load_think(think_folder),
        misses=misses,
        choice=choice,
        chosen=_count(chosen_report),
        full=_count(full_report) if full_report.exists() else None,
        investigation=investigation,
        timings=timings,
        investigation_switched_off=bool(investigation_data.get("switched_off")),
    )


def _gh(args: list[str], payload: dict[str, Any] | None = None) -> Any:
    completed = subprocess.run(
        ["gh", "api", *args, *(["--input", "-"] if payload is not None else [])],
        input=json.dumps(payload) if payload is not None else None,
        capture_output=True, text=True, errors="replace", check=False,
    )  # fmt: skip
    if completed.returncode != 0:
        raise RuntimeError(f"gh api {' '.join(args)} failed: {completed.stderr.strip()}")
    return json.loads(completed.stdout) if completed.stdout.strip() else None


def run_facts(repo: str, run_id: str, run_url: str) -> dict[str, Any]:
    """From GitHub's own record of the run: a link to each step's log, and when the checks without AI ended.

    Steps are found by the step numbers our workflows write into their names
    ("... (step 4, ...)"), so each number in the comment can link to its log.
    """
    jobs = _gh([f"repos/{repo}/actions/runs/{run_id}/jobs?per_page=100"]) or {}
    keys = {"steps 2 and 3": "choose", "(step 4": "run", "(step 5": "investigate", "(step 6": "measure",
            "Trial period": "trial", "The AI steps": "think"}  # fmt: skip
    links: dict[str, str] = {}
    checks_ended = None
    for job in jobs.get("jobs", []):
        for step in job.get("steps", []):
            for marker, key in keys.items():
                if marker in str(step.get("name", "")) and key not in links:
                    links[key] = f"{run_url}/job/{job['id']}#step:{step.get('number')}:1"
        if job.get("name") == "run":
            checks_ended = job.get("completed_at")
    return {"links": links, "checks_ended": checks_ended}


def author_can_write(repo: str, pull_number: int) -> bool | None:
    """GitHub's own record of whether the pull request's author can write to the repository."""
    from receipts.start import can_write

    try:
        return can_write(_gh([f"repos/{repo}/pulls/{pull_number}"]) or {})
    except RuntimeError:
        return None


def _all_comments(repo: str, pull_number: int) -> list[dict[str, Any]]:
    """Every comment on the pull request, page after page (a busy one has more than one page of 100)."""
    from receipts.gh import join_pages

    completed = subprocess.run(["gh", "api", "--paginate", f"repos/{repo}/issues/{pull_number}/comments?per_page=100"],
                               capture_output=True, text=True, errors="replace", check=False)  # fmt: skip
    if completed.returncode != 0:
        raise RuntimeError(
            f"reading the comments of pull request {pull_number} failed: {completed.stderr.strip()}"
        )
    return [c for c in join_pages(completed.stdout) if isinstance(c, dict)]


def existing_comment(repo: str, pull_number: int) -> dict[str, Any] | None:
    """Receipts' own earlier comment: the one a bot wrote that carries Receipts' marker."""
    mine = [c for c in _all_comments(repo, pull_number)
            if MARKER in str(c.get("body", "")) and (c.get("user") or {}).get("type") == "Bot"]  # fmt: skip
    return mine[0] if mine else None


def find_pull_request(repo: str, *, head_sha: str, head_branch: str, head_owner: str) -> int | None:
    """The one open pull request whose head is that branch, in that repository, at exactly that commit."""
    pulls = _gh([f"repos/{repo}/pulls?state=open&head={head_owner}:{head_branch}&per_page=100"])
    matching = [p["number"] for p in pulls if p["head"]["sha"] == head_sha]
    return matching[0] if len(matching) == 1 else None


def mark_for(run: RunResults) -> tuple[str, str]:
    """Step 9.6: Receipts' own mark. Red only for a failure caused by the change, or undetermined."""
    red = [f for f in run.investigation if f.get("turns_mark_red")]
    if red:
        return "failure", f"{len(red)} failed test(s) caused by this change, or undetermined"
    return "success", "no failed test is caused by this change"


def set_mark(repo: str, head_sha: str, conclusion: str, title: str) -> None:
    """Set Receipts' mark on the pull request's commit (a check run: it can also be "neutral").

    "neutral" is used when Receipts itself had a problem: an error inside
    Receipts never turns a pull request red (page 02, "If Receipts itself breaks").
    """
    _gh(
        ["-X", "POST", f"repos/{repo}/check-runs"],
        {
            "name": "Receipts",
            "head_sha": head_sha,
            "status": "completed",
            "conclusion": conclusion,
            "output": {"title": title[:200], "summary": title[:1000]},
        },
    )


def post_or_update(repo: str, pull_number: int, body: str) -> str:
    """Edit Receipts' earlier comment on the pull request, or post a new one."""
    mine = existing_comment(repo, pull_number)
    if mine:
        _gh(["-X", "PATCH", f"repos/{repo}/issues/comments/{mine['id']}"], {"body": body})
        return "updated"
    _gh(["-X", "POST", f"repos/{repo}/issues/{pull_number}/comments"], {"body": body})
    return "posted"

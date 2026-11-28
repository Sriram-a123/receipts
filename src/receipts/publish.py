"""Step 9, "Post one comment": turn a run's files into one comment and post it.

WHAT this file does
    - `load_run(folder)` reads the files the run job kept (choice.json,
      investigation.json, the JUnit reports, timings.txt) as DATA, checking their
      shape and size first.
    - `render(run, ...)` builds the comment: a first line that sums up, then the
      parts known so far ("Existing tests", "Failures"; the parts for written
      tests and the release note are added by later steps), then a footer with
      a link to the run, where every line can be checked.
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
    body = render(run, run_url="https://github.com/o/r/actions/runs/1", head_sha="3f9c2ab...")
"""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

from receipts.misses import was_chosen
from receipts.record import node_id
from receipts.verdicts import failure_signature

MARKER = "<!-- receipts:comment -->"
MAX_FILE_BYTES = 20_000_000  # a run's files are refused above this size
MAX_TEXT = 600  # characters of a failure's text shown in the comment
MAX_FAILURES_SHOWN = 20


class RunFilesError(ValueError):
    """A run's files are missing, too large or of the wrong shape: nothing is posted."""


@dataclass
class TestCounts:
    total: int = 0
    passed: int = 0
    failed: int = 0
    skipped: int = 0
    failed_tests: list[str] = field(default_factory=list)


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
    investigation = _read_json(investigation_file).get("failures", []) if investigation_file.exists() else []
    if not isinstance(investigation, list):
        raise RunFilesError("investigation.json has the wrong shape")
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
    )


def safe(text: str, limit: int = 200) -> str:
    """Text from a run's files, made harmless for the comment: no mentions, no markup, capped."""
    text = text.replace("\r", " ").replace("`", "'")
    text = re.sub(r"@(?=\w)", "@\u200b", text)  # a zero-width space stops GitHub from notifying anyone
    text = text.replace("<", "&lt;").replace(">", "&gt;")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def fenced(text: str, language: str = "", limit: int = 3000) -> str:
    """Text the AI wrote, shown only inside a code box: nothing in it can render, link or mention anyone.

    The fence is longer than any run of backticks inside the text, so the text
    cannot close the box early and escape into the comment.
    """
    text = str(text).replace("\r", "")
    text = text if len(text) <= limit else text[: limit - 1] + "…"
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}{language}\n{text}\n{fence}"


def _duration(seconds: int | None) -> str:
    if seconds is None:
        return "an unknown time"
    minutes, rest = divmod(seconds, 60)
    return f"{minutes} min {rest} s" if minutes else f"{rest} s"


def _reason_groups(targets: dict[str, list[str]]) -> list[tuple[str, int]]:
    """'runs aiohttp/x.py::f' reasons are grouped by their kind for the comment."""
    groups: dict[str, int] = {}
    for reasons in targets.values():
        first = reasons[0] if reasons else "chosen"
        groups[first] = groups.get(first, 0) + 1
    return sorted(groups.items(), key=lambda item: -item[1])


VERDICT_WORDS = {
    "caused": "Caused by this change",
    "caused: cannot start": "Caused by this change: the tests cannot start",
    "caused: test order": "Caused by this change (test order)",
    "already failing": "Already failing before this change",
    "environment": "Environment, not the code",
    "flaky, known": "Flaky, and known before this change",
    "flaky, not linked": "Flaky, not linked to the changed lines",
    "flaky, may be new": "Flaky, and may be new: worth a look",
    "undetermined": "Undetermined: the evidence is shown as it is",
}


def render(run: RunResults, *, run_url: str, head_sha: str, seen: dict[str, int] | None = None) -> str:
    choice = run.choice
    total = run.full.total if run.full else None
    chosen = run.chosen
    caused = [f for f in run.investigation if str(f.get("verdict", "")).startswith("caused")]
    worth_a_look = [f for f in run.investigation if f.get("verdict") in ("flaky, may be new", "undetermined")]

    # The first line: what a reviewer needs most.
    if choice.get("everything"):
        ran = f"All {chosen.total:,} tests ran"
    else:
        ran = f"{chosen.total:,} of {total:,} tests ran" if total else f"{chosen.total:,} chosen tests ran"
    if chosen.failed == 0:
        summary = f"{ran}: all passed."
    else:
        summary = f"{ran}: {chosen.passed:,} passed, {chosen.failed:,} failed"
        if caused:
            summary += f", {len(caused)} caused by this change."
        elif worth_a_look:
            summary += f"; {len(worth_a_look)} worth a look."
        else:
            summary += ", none caused by this change."

    lines = [MARKER, f"### Receipts for `{safe(head_sha[:7])}`", "", f"**In short:** {summary}", ""]

    # Existing tests: steps 3 and 4.
    lines += ["#### Existing tests", ""]
    if choice.get("everything"):
        reasons = (
            "; ".join(safe(r) for r in choice.get("reasons_for_everything", []))
            or "a change that can affect anything"
        )
        lines.append(f"Every test ran, because: {reasons}.")
    else:
        took = _duration(run.timings.get("chosen_seconds"))
        full_took = run.timings.get("full_seconds")
        line = f"Ran {chosen.total:,} chosen tests in {took}"
        line += f" (all {total:,} take {_duration(full_took)})." if total and full_took else "."
        lines.append(line)
        for reason, count in _reason_groups(choice.get("targets", {}))[:6]:
            lines.append(f"- {count:,}: {safe(reason, 160)}")
    if run.full is not None and not choice.get("everything"):
        not_chosen_failed = [t for t in run.full.failed_tests if not was_chosen(t, choice)]
        confirmed = [m for m in run.misses if m.get("miss")]
        if not not_chosen_failed:
            lines.append(
                f"- Trial period: every test also ran ({run.full.total:,}). No test that was left out failed."
            )
        elif not confirmed:
            lines.append(
                f"- Trial period: every test also ran. {len(not_chosen_failed)} left-out test(s) failed, but none"
                " is a miss: each passed when run again, or fails on the old code too."
            )
        else:
            names = ", ".join(f"`{safe(str(m.get('test', '')), 120)}`" for m in confirmed[:5])
            lines.append(
                f"- **Trial period: {len(confirmed)} miss(es).** Left out by the choice, yet broken by this change"
                f" (fails again on the new code, passes on the old): {names}. The choice widens by itself after a miss."
            )
    lines.append("")

    # Failures: step 5. Failures with the same verdict and the same error are one entry, showing the
    # error once and a few of the tests as examples: pull request 2 on the copy of aiohttp broke 155
    # tests with one error, and listing them one by one buried the one thing a developer needs.
    lines += ["#### Failures", ""]
    if not run.investigation and chosen.failed == 0:
        lines.append("None.")
    for verdict_name, error, members in _failure_groups(run.investigation)[:MAX_FAILURES_SHOWN]:
        verdict = VERDICT_WORDS.get(verdict_name, "Undetermined")
        if len(members) == 1:
            lines.append(f"- `{safe(str(members[0].get('test', '')), 180)}`: **{verdict}**")
        else:
            examples = ", ".join(f"`{safe(str(m.get('test', '')), 120)}`" for m in members[:3])
            lines.append(f"- **{verdict}**: {len(members):,} tests with one error, for example {examples}")
        if error:
            lines.append(f"  - error: `{safe(error, 240)}`")
        investigated = next(
            (m for m in members if m.get("evidence", {}).get("new_reruns_passed")), members[0]
        )
        details = _evidence_line(investigated.get("evidence", {}))
        if details:
            lines.append(f"  - {details}")
        lines += [f"  - {extra}" for extra in _failure_extras(investigated, run.think, seen or {})]
    if run.measure is not None or (run.think or {}).get("writing"):
        lines += ["", *_tests_part(run)]
    if run.think is not None:
        lines += ["", *_note_part(run.think)]
    footer = (
        f"<sub>Every line above comes from a run: [see the run]({run_url}). "
        "Receipts is in its trial period: it changes nothing for this project."
    )
    if run.think is not None and run.think.get("real_calls"):
        footer += f" AI cost for this pull request: ${float(run.think.get('cost_usd', 0)):.2f}."
    lines += ["", "---", footer + "</sub>"]
    return "\n".join(lines) + "\n"


MAX_GAPS_SHOWN = 5


def _tests_part(run: RunResults) -> list[str]:
    """Steps 6 and 7 in the comment: the grade of the tests, the gaps, and the written tests."""
    lines = ["#### Tests for this change", ""]
    measure = run.measure or {}
    if measure:
        lines.append(f"**Grade:** {safe(str(measure.get('grade', '')), 400)}.")
        gaps = measure.get("gaps", [])
        not_caught = [
            g for g in gaps if g.get("kind") == "planted bug not caught" and g.get("outcome") == "not caught"
        ]
        for gap in not_caught[:MAX_GAPS_SHOWN]:
            lines.append(
                f"- Not caught: line {int(gap.get('line', 0))} of `{safe(str(gap.get('path', '')), 120)}`"
                f" changed from `{safe(str(gap.get('before', '')), 160)}`"
                f" to `{safe(str(gap.get('after', '')), 160)}`, and no test noticed."
            )
        if len(not_caught) > MAX_GAPS_SHOWN:
            lines.append(f"- … and {len(not_caught) - MAX_GAPS_SHOWN} more planted bugs no test caught.")
        unrun: dict[str, list[int]] = {}
        for gap in gaps:
            if gap.get("kind") == "no test runs this line":
                unrun.setdefault(str(gap.get("path", "")), []).append(int(gap.get("line", 0)))
        for path, numbers in sorted(unrun.items()):
            shown = ", ".join(str(n) for n in numbers[:12]) + (" …" if len(numbers) > 12 else "")
            lines.append(f"- No test runs these changed lines of `{safe(path, 120)}`: {shown}.")
        if measure.get("sampled"):
            lines.append("- The planted bugs were sampled: a limit on their number or time was reached.")
    writing = (run.think or {}).get("writing") or {}
    if run.think is not None:
        lines += ["", *_writing_lines(writing)]
    return lines


def _writing_lines(writing: dict[str, Any]) -> list[str]:
    """Step 7: what was written and kept, the "before and after" table, questions, and the patch."""
    status = writing.get("status")
    if status != "ran":
        reason = writing.get("reason") or "the AI step did not run"
        return [f"**Written tests:** none. {safe(str(reason), 300).rstrip('.')}."]
    kept = writing.get("kept", [])
    dropped = writing.get("dropped", [])
    lines = [
        f"**Written tests:** {int(writing.get('written', 0))} written, {len(kept)} kept, {len(dropped)} dropped."
    ]
    planted = writing.get("planted") or {}
    if planted.get("total"):
        lines.append(
            f"- With the kept tests, the tests catch {int(planted.get('after', 0))} of {int(planted['total'])}"
            f" planted bugs (before: {int(planted.get('before', 0))})."
        )
    for test in kept[:8]:
        receipt = {"change": "fails on the old code, passes on the new", "guard": "catches a planted bug no other"
                   " test catches"}.get(str(test.get("receipt")), "")  # fmt: skip
        lines.append(f"- Kept `{safe(str(test.get('test', '')), 120)}`: {safe(str(test.get('pins_down', '')), 240)}"
                     f" ({receipt}).")  # fmt: skip
    reasons: dict[str, int] = {}
    for item in dropped:
        reason = safe(str(item.get("reason", "")), 160)
        reasons[reason] = reasons.get(reason, 0) + 1
    for reason, count in sorted(reasons.items(), key=lambda kv: -kv[1])[:5]:
        lines.append(f"- Dropped {count}: {reason}.")
    rows = writing.get("table", [])
    if rows:
        lines += ["", "| Proven by | Before | After | Said in the pull request |", "|---|---|---|---|"]
        for row in rows[:10]:
            said = f'yes: "{safe(str(row.get("sentence", "")), 160)}"' if row.get("said") else "**no**"
            lines.append(f"| `{safe(str(row.get('test', '')), 80)}` | {_cell(row.get('before'))} |"
                         f" {_cell(row.get('after'))} | {said} |")  # fmt: skip
    for question in writing.get("questions", [])[:3]:
        lines.append(f"- **Question:** {safe(str(question), 400)}")
    if writing.get("patch"):
        lines += ["", "<details><summary>The kept tests, as a patch to apply or ignore</summary>", "",
                  fenced(str(writing["patch"]), "diff", limit=12000), "", "</details>"]  # fmt: skip
    return lines


def _cell(value: Any) -> str:
    return safe(str(value or ""), 160).replace("|", "\\|")


def _note_part(think: dict[str, Any]) -> list[str]:
    """Step 8 in the comment: the suggested note in a code box, or why there is none. Never committed."""
    lines = ["#### Release note", ""]
    if think.get("status") == "not run":
        return [*lines, f"Not written: {safe(str(think.get('reason', '')), 300)}."]
    note = think.get("note") or {}
    status = note.get("status")
    if status == "drafted":
        file_name = safe(str(note.get("file", "")), 120)
        lines.append(
            f"Suggested note, to add as `{file_name}` (type **{safe(str(note.get('type', '')), 40)}**:"
            f" {safe(str(note.get('type_reason', '')), 200)}):"
        )
        lines += ["", fenced(str(note.get("text", "")), "rst", limit=1500), ""]
        sources = ", ".join(safe(str(x), 40) for x in note.get("sources", []))
        lines.append(f"Every sentence rests on: {sources}.")
        if note.get("cut"):
            lines.append(f"{len(note['cut'])} drafted sentence(s) were cut: the facts did not support them.")
    elif status == "checked existing":
        for check in note.get("checks", []):
            name = safe(str(check.get("file", "")), 120)
            if check.get("status") == "fine":
                lines.append(f"- `{name}`: its type and its code names match the change.")
            else:
                problems = "; ".join(safe(str(x), 200) for x in check.get("problems", []))
                lines.append(f"- `{name}`: {problems}")
    elif status == "not needed":
        lines.append(f"No note needed: {safe(str(note.get('reason', '')), 200)}.")
    elif status == "failed checks":
        problems = "; ".join(safe(str(x), 200) for x in note.get("problems", []))
        lines.append(f"A draft was written, but it failed the checks, so it is not shown: {problems}.")
    elif status in ("nothing supported", "refused"):
        reason = note.get("reason") or "the facts did not support any drafted sentence"
        lines.append(f"No note suggested: {safe(str(reason), 200)}.")
    else:
        lines.append(f"Not written: {safe(str(note.get('reason', 'the AI step did not run')), 300)}.")
    return lines


_ORDER = ["caused: cannot start", "caused: test order", "caused", "undetermined", "flaky, may be new"]


def _first_line(text: str) -> str:
    return next((line.strip() for line in str(text).splitlines() if line.strip()), "")


def _failure_groups(investigation: list[dict[str, Any]]) -> list[tuple[str, str, list[dict[str, Any]]]]:
    """Failures grouped by (verdict, error's first line), most urgent verdicts first."""
    groups: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for failure in investigation:
        key = (str(failure.get("verdict", "undetermined")), _first_line(failure.get("failure", "")))
        groups.setdefault(key, []).append(failure)
    ordered = sorted(
        groups.items(),
        key=lambda item: (_ORDER.index(item[0][0]) if item[0][0] in _ORDER else len(_ORDER), -len(item[1])),
    )
    return [(verdict, error, members) for (verdict, error), members in ordered]


EXPLANATION_LABELS = {
    "supported": "supported by a probe",
    "not supported": "not supported: its two calls did not come out as predicted",
    "no probe possible": "no probe possible",
    "cautious": "a cautious reading, not a cause",
}


def _failure_extras(failure: dict[str, Any], think: dict[str, Any] | None, seen: dict[str, int]) -> list[str]:
    """Step 5's second half for one failure: the order check, the exact edit, moved packages, the memory, why."""
    extras = []
    check = failure.get("evidence", {}).get("order_check")
    if check and check.get("status") == "not checked":
        extras.append(f"order check: not checked ({safe(str(check.get('reason', '')), 160)})")
    elif check and check.get("order_dependent"):
        extras.append("passes alone, but fails after the tests that ran before it in its lane (3 of 3), and that"
                      " order passes on the old code (3 of 3)")  # fmt: skip
    if failure.get("polluter"):
        extras.append(
            f"the earlier test that leaves something behind: `{safe(str(failure['polluter']), 160)}`"
        )
    edit = failure.get("exact_edit") or {}
    if edit.get("edits"):
        places = ", ".join(_place(e) for e in edit["edits"][:3])
        commit = f" in commit `{safe(str(edit['commit'])[:7], 10)}`" if edit.get("commit") else ""
        if edit.get("only_edit"):
            extras.append(f"the exact edit: {places}, the only edit of this pull request")
        else:
            extras.append(f"the exact edit{commit}: {places} (found in {int(edit.get('runs', 0))} runs)")
    elif edit.get("status") == "the whole pull request":
        extras.append(
            "the exact edit: not narrowed down; more than 24 runs were needed, so it is the whole change"
        )
    if failure.get("packages_moved"):
        extras.append(safe(str(failure["packages_moved"]), 400))
    count = seen.get(failure_signature(str(failure.get("failure", ""))), 0)
    if count:
        extras.append(f"the same error was seen on {count} other pull request(s) this week")
    explanation = next(
        (e for e in (think or {}).get("explanations", []) if e.get("test") == failure.get("test")), None
    )
    if explanation and explanation.get("status") in EXPLANATION_LABELS:
        suspect = (
            f" Suspect: `{safe(str(explanation.get('suspect', '')), 120)}`."
            if explanation.get("suspect")
            else ""
        )
        extras.append(f"why ({EXPLANATION_LABELS[explanation['status']]}): {safe(str(explanation.get('cause', '')), 400)}"
                      f"{suspect}")  # fmt: skip
    return extras


def _place(edit: dict[str, Any]) -> str:
    """Where an edit is: its new lines, or, for lines that were only removed, the old lines it removed."""
    path = safe(str(edit.get("path", "")), 100)
    new, old = edit.get("new_lines") or [0, 0], edit.get("old_lines") or [0, 0]
    if int(new[1]) < int(new[0]):  # nothing on the new side: a removal
        return f"`{path}` lines {int(old[0])}-{int(old[1])} of the old code, removed"
    if int(new[0]) == int(new[1]):
        return f"`{path}` line {int(new[0])}"
    return f"`{path}` lines {int(new[0])}-{int(new[1])}"


def _evidence_line(evidence: dict[str, Any]) -> str:
    parts = []
    new = evidence.get("new_reruns_passed")
    old = evidence.get("old_runs_passed")
    if new:
        parts.append(f"passed {sum(1 for x in new if x)} of {len(new)} reruns on the new code")
    if old:
        parts.append(f"{sum(1 for x in old if x)} of {len(old)} on the old code")
    if "ran_changed_line" in evidence:
        parts.append(
            "runs the changed code" if evidence["ran_changed_line"] else "runs none of the changed code"
        )
    if evidence.get("failed_on_main_runs"):
        parts.append(f"failed on the main code in {evidence['failed_on_main_runs']} recent full runs")
    if evidence.get("environment"):
        parts.append(f"environment: {safe(str(evidence['environment']))}")
    if evidence.get("grouped_with"):
        parts.append("same error as the investigated tests of its group")
    return "; ".join(parts)


def _gh(args: list[str], payload: dict[str, Any] | None = None) -> Any:
    completed = subprocess.run(
        ["gh", "api", *args, *(["--input", "-"] if payload is not None else [])],
        input=json.dumps(payload) if payload is not None else None,
        capture_output=True, text=True, check=False,
    )  # fmt: skip
    if completed.returncode != 0:
        raise RuntimeError(f"gh api {' '.join(args)} failed: {completed.stderr.strip()}")
    return json.loads(completed.stdout) if completed.stdout.strip() else None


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
    comments = _gh([f"repos/{repo}/issues/{pull_number}/comments?per_page=100"])
    mine = [c for c in comments if MARKER in c.get("body", "") and c["user"]["type"] == "Bot"]
    if mine:
        _gh(["-X", "PATCH", f"repos/{repo}/issues/comments/{mine[0]['id']}"], {"body": body})
        return "updated"
    _gh(["-X", "POST", f"repos/{repo}/issues/{pull_number}/comments"], {"body": body})
    return "posted"
